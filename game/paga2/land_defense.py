"""PAGA2 — aktywna obrona lądowa (29 Nov 2026).

Te same możliwości co gracz na ekranie „Obrona państwa” i w panelu wojennym:
- przechwycenie wrogiej armii maszerującej po naszym terytorium (/obrona-panstwa/przechwycenie-armii): oddział z bazy
  lądowej wyrusza do punktu spotkania; bitwa jak przy najeździe, remis wygrywa obrońca,
- obrona miasta (/obrona-panstwa/obrona-miasta): oddział z bazy lądowej w regionie miasta — reakcja na armię idącą na
  miasto, a w czasie wojny także obsadzenie miast przygranicznych od strony wroga; po wojnie oddziały wracają do bazy,
- anulowanie przemarszu własnej armii (/panel-wojenny/armia-ladowa/anuluj): gdy wojna z państwem celu już nie trwa
  albo armia osłabiona w marszu (uderzenia rakietowe i lotnicze) nie ma szans z obroną celu.

Dane wyłącznie z ekranu gracza (armie widoczne na mapie: własne, wrogie po przekroczeniu naszej granicy, okupacyjne).
Wcześniej najazd na państwo PAGA2 trafiał tylko na garnizon bazy albo na miasto bez obrony.
Reakcja na armię, która zmierza do celu na naszym terytorium, jest decyzją wymaganą (jak odpowiedź na propozycję):
nie przegrywa w limicie działań z budową czy handlem.
"""
import math
from datetime import datetime,timedelta
from game.paga2.scoring import Option

INTERCEPT='/game/obrona-panstwa/przechwycenie-armii'
CITY_DEFENSE='/game/obrona-panstwa/obrona-miasta'
CANCEL='/game/panel-wojenny/armia-ladowa/anuluj'
UNITS=('soldiers','armored','tanks')
WEIGHTS={'soldiers':1,'armored':3,'tanks':5}
SPEED_FOOT,SPEED_ARMORED=50,80          # jak game.land_war.speed: wozy opancerzone w oddziale → 80 km/h
UNKNOWN_TRAINING=1.2                     # wyszkolenie wroga nieznane z naszych bitew → zapas ×1,2 (jak battle_estimate)
ROUTE_DETOUR=1.25                        # droga lądowa zwykle dłuższa od odcinka prostego (gra liczy dokładnie)
REACH_SAMPLES=24
FRONTLINE_SHARE=.25                      # część garnizonu bazy obsadzająca miasto przygraniczne w czasie wojny
FRONTLINE_MAX=2                          # miast przygranicznych ocenianych na przebieg
CANCEL_BELOW=1.0                         # anulowanie: siła armii poniżej szacowanej obrony celu × CANCEL_BELOW


def _time(value):
    if not value:return None
    try:return datetime.fromisoformat(str(value).rstrip('Z'))
    except ValueError:return None


def units_of(army):return {u:int((army.get('units') or {}).get(u,0) or 0) for u in UNITS}


def weighted(units):return sum(units.get(u,0)*WEIGHTS[u] for u in UNITS)


def speed(units):return SPEED_ARMORED if units.get('armored') else SPEED_FOOT


def position(army,moment):
    """Pozycja maszerującej armii (jak game.land_war.army_position: po drodze lądowej albo po odcinku prostym)."""
    start,end=_time(army.get('startsAt')),_time(army.get('arrivesAt'))
    if start is None or end is None:return None
    total=(end-start).total_seconds()
    f=1.0 if total<=0 else min(1.0,max(0.0,(moment-start).total_seconds()/total))
    route=army.get('route')
    if route and len(route)>=2:
        from game.sea_routes import path_position
        x,y=path_position(route,f);return [x,y]
    source,target=army.get('source'),army.get('target')
    if not source or not target:return None
    return [source[0]+(target[0]-source[0])*f,source[1]+(target[1]-source[1])*f]


def meeting(ctx,source,army,kmh):
    """Najwcześniejsze (w przybliżeniu) spotkanie oddziału z bazy `source` z armią przed jej dotarciem do celu:
    (godziny, punkt) albo None. Gra liczy dokładnie (drogą lądową) i może jeszcze odrzucić rozkaz."""
    from game.paga2.war import km
    end=_time(army.get('arrivesAt'))
    if end is None or end<=ctx.now:return None
    remaining=(end-ctx.now).total_seconds()
    for i in range(1,REACH_SAMPLES+1):
        seconds=remaining*i/REACH_SAMPLES
        point=position(army,ctx.now+timedelta(seconds=seconds))
        if point is None:return None
        distance=km(ctx,source,point)
        if distance is not None and distance*ROUTE_DETOUR<=kmh*seconds/3600:return seconds/3600,point
    return None


def pick(garrison,needed,order):
    """Najmniejszy oddział (kolejno rodzajami `order`) o sile ważonej co najmniej `needed`; None — garnizon za słaby."""
    units={u:0 for u in UNITS};left=needed
    for u in order:
        if left<=0:break
        take=min(garrison.get(u,0),math.ceil(left/WEIGHTS[u]))
        units[u]=take;left-=take*WEIGHTS[u]
    return units if left<=0 and any(units.values()) else None


def margin(ctx):
    """Wymagana przewaga nad armią wroga: losowy czynnik bitwy (0–50% po obu stronach) — ostrożne państwa chcą więcej."""
    return 1.25+.35*(100-ctx.traits.get('loss_tolerance',50))/100


def enemy_level(ctx,country):
    from game.paga2.war import battle_intel
    level=battle_intel(ctx)['training'].get(country)
    return level/100 if level else UNKNOWN_TRAINING


def land_bases(forces):
    return [b for b in forces.bases if b.kind=='land' and b.health>0 and getattr(b,'operational',True) and b.map_x is not None and b.map_y is not None]


def defense_options(ctx,forces,screen,config,enemies):
    """Przechwycenie wrogich armii i obrona miast, na które idą; obsadzenie miast przygranicznych; powrót oddziałów po wojnie."""
    own=ctx.country_id;training=(forces.army.get('wyszkolenie_ladowe') or 100)/100
    armies=(screen or {}).get('armies') or []
    cities=(config or {}).get('cities') or {}
    bases=land_bases(forces)
    free={b.id:{u:int((b.garrison or {}).get(u,0) or 0) for u in UNITS} for b in bases}   # garnizon po przydziałach w tym przebiegu
    defenders={}
    for a in armies:
        if a.get('countryId')==own and a.get('status')=='DEFENDING' and a.get('targetCityId'):
            defenders[a['targetCityId']]=defenders.get(a['targetCityId'],0)+weighted(units_of(a))*training
    chasing={a.get('targetArmyId') for a in armies if a.get('countryId')==own and a.get('role')=='intercept' and a.get('status')=='MARCHING'}
    need=margin(ctx);options=[]
    hostile=[a for a in armies if a.get('status')=='MARCHING' and a.get('role')=='invasion' and a.get('targetCountryId')==own
             and a.get('countryId')!=own and a.get('countryId') in enemies and (_time(a.get('arrivesAt')) or ctx.now)>ctx.now]
    for army in sorted(hostile,key=lambda a:a.get('arrivesAt') or ''):
        enemy=army['countryId'];theirs=weighted(units_of(army))*enemy_level(ctx,enemy)
        if theirs<=0:continue
        group=f'war:defend:{army["id"]}'
        # 1. Obrona miasta, na które idzie armia — oddział z bazy w regionie miasta (warunek gry).
        if army.get('targetKind')=='city' and army.get('targetCityId'):
            city_id=army['targetCityId'];city=cities.get(str(city_id)) or {}
            present=defenders.get(city_id,0.0)
            missing=theirs*need-present
            if missing>0:
                for b in sorted((b for b in bases if str(b.region_id)==str(city.get('regionId') or army.get('targetRegionId'))),key=lambda b:-weighted(free[b.id])):
                    units=pick(free[b.id],missing/training,('soldiers','armored','tanks'))
                    if units is None:continue
                    for u in UNITS:free[b.id][u]-=units[u]
                    defenders[city_id]=present+weighted(units)*training
                    options.append(Option(key=f'war:citydef:{city_id}:{army["id"]}',domain='war',action='CITY_DEFENSE',
                                          label=f'Obrona miasta {army.get("targetName") or city_id} przed armią państwa {enemy} (z bazy #{b.id})',
                                          target=enemy,effects={'defensive_army':1.0,'welfare':.3},
                                          traits={'loss_tolerance':-.2,'strategic_patience':.2},base=16.0,risk=.05,
                                          notes=[f'Armia wroga: siła ok. {theirs:,.0f}; obrona miasta po przydziale: {defenders[city_id]:,.0f} (przewaga ×{need:.2f}).'.replace(',',' ')],
                                          payload={'city_id':city_id,'base_id':b.id,**units,'group':f'war:citydef:{city_id}','required':True}))
                    break
        # 2. Przechwycenie w marszu — z każdej bazy, która zdąży; wybór najlepszej w grupie (najszybsze spotkanie).
        if army['id'] in chasing:continue
        for b in bases:
            if army.get('targetKind')=='base' and army.get('targetBaseId')==b.id:continue   # garnizon celu broni bazy na miejscu
            units=pick(free[b.id],theirs*need/training,('tanks','armored','soldiers'))
            if units is None:continue
            found=meeting(ctx,[b.map_x,b.map_y],army,speed(units))
            if found is None:continue
            hours,point=found
            options.append(Option(key=f'war:intercept:{army["id"]}:{b.id}',domain='war',action='INTERCEPT',
                                  label=f'Przechwycenie armii państwa {enemy} (cel: {army.get("targetName") or "?"}) oddziałem z bazy #{b.id} (spotkanie za ok. {hours:.0f} h)',
                                  target=enemy,effects={'defensive_army':1.0,'offensive_army':.2},
                                  traits={'militarism':.3,'loss_tolerance':.3,'strategic_patience':-.2},base=18.0-min(6.0,hours/12),risk=.15,
                                  notes=[f'Siła oddziału {weighted(units)*training:,.0f} wobec armii wroga ok. {theirs:,.0f} (przewaga ×{need:.2f}).'.replace(',',' ')],
                                  payload={'army_id':army['id'],'source_base_id':b.id,**units,'group':group,'required':True}))
    options+=frontline_options(ctx,forces,armies,cities,enemies,bases,free,defenders,training)
    return options


def frontline_options(ctx,forces,armies,cities,enemies,bases,free,defenders,training):
    """W czasie wojny: miasta w regionach graniczących z wrogiem, z własną bazą lądową w regionie i bez obrony —
    oddział z części garnizonu (wróg widoczny jest dopiero po przekroczeniu granicy, a miasto bez obrony pada od razu)."""
    if not enemies:return []
    world=ctx.world_summary() or {}
    enemy_regions={str(r['id']) for r in world.get('neighbor_regions',[]) if r.get('owner') in enemies}
    front={str(r['id']) for r in world.get('regions',[]) if enemy_regions&{str(n) for n in r.get('neighbors',[])}}
    if not front:return []
    options=[]
    for id,city in sorted(cities.items(),key=lambda item:int(item[0])):
        if len(options)>=FRONTLINE_MAX:break
        city_id=int(id)
        if city.get('countryId')!=ctx.country_id or str(city.get('regionId')) not in front or defenders.get(city_id):continue
        local=[b for b in bases if str(b.region_id)==str(city.get('regionId')) and weighted(free[b.id])>0]
        if not local:continue
        b=max(local,key=lambda b:weighted(free[b.id]))
        units={u:int(free[b.id][u]*FRONTLINE_SHARE) for u in UNITS}
        if weighted(units)<100:continue
        for u in UNITS:free[b.id][u]-=units[u]
        options.append(Option(key=f'war:frontline:{city_id}',domain='war',action='CITY_DEFENSE',
                              label=f'Obsadzenie miasta przygranicznego {city.get("name") or city_id} oddziałem z bazy #{b.id}',
                              effects={'defensive_army':.8,'welfare':.2},
                              traits={'strategic_patience':.4,'loss_tolerance':-.3,'militarism':.2},base=4.0,risk=.05,
                              notes=[f'Region graniczy z wrogiem; {int(FRONTLINE_SHARE*100)}% garnizonu bazy (siła {weighted(units)*training:,.0f}).'.replace(',',' ')],
                              payload={'city_id':city_id,'base_id':b.id,**units,'group':'war:frontline'}))
    return options


def withdraw_options(ctx,screen,enemies):
    """Po wojnie (bez wrogów i zagrożenia) oddziały broniące miast wracają do bazy macierzystej (bez niej — do rezerwy)."""
    if enemies or ctx.situation.get('level') in ('war','threat'):return []
    options=[]
    for a in (screen or {}).get('armies') or []:
        if a.get('countryId')!=ctx.country_id or a.get('status')!='DEFENDING':continue
        payload={'action':'withdraw','army_id':a['id'],'group':'war:citydef:withdraw'}
        if not a.get('sourceBaseId'):payload['to_reserve']=True
        options.append(Option(key=f'war:citydef:withdraw:{a["id"]}',domain='war',action='CITY_DEFENSE_WITHDRAW',
                              label=f'Powrót oddziału broniącego miasta {a.get("targetName") or a.get("targetCityId")} do '+('bazy' if a.get('sourceBaseId') else 'rezerwy'),
                              effects={'financial_stability':.3,'defensive_army':.2},traits={'strategic_patience':-.2},base=2.0,
                              notes=['Brak wojny i zagrożenia — jednostki wracają do garnizonu.'],payload=payload))
    return options


def cancel_options(ctx,screen,enemies):
    """Własna armia w marszu zawraca: wojna z państwem celu już nie trwa albo armia osłabiona w marszu nie ma szans."""
    from game.paga2.war import battle_estimate,battle_intel
    options=[];training=None
    for a in (screen or {}).get('armies') or []:
        if a.get('countryId')!=ctx.country_id or a.get('status')!='MARCHING' or a.get('role')!='invasion':continue
        if (_time(a.get('arrivesAt')) or ctx.now)<=ctx.now:continue
        owner=a.get('targetCountryId');kind=a.get('targetKind')
        reason=None
        if owner not in enemies:reason=f'Wojna z państwem {owner} już nie trwa.'
        elif kind in ('city','base'):
            if training is None:
                from game.paga2.defense import _forces
                training=(_forces(ctx).army.get('wyszkolenie_ladowe') or 100)/100
            target=a.get('targetCityId') if kind=='city' else a.get('targetBaseId')
            last=(battle_intel(ctx)['targets'].get((kind,target)) or {}).get('last')
            if last and last.get('strength'):   # tylko zmierzona obrona — szacunek bez bitwy nie uzasadnia odwrotu
                ours=weighted(units_of(a))*training;defense=battle_estimate(ctx,kind,None,target,screen,owner)
                if ours<defense*CANCEL_BELOW:reason=f'Siła armii {ours:,.0f} wobec obrony celu ok. {defense:,.0f} (z ostatniej bitwy).'.replace(',',' ')
        if reason is None:continue
        options.append(Option(key=f'war:cancel:{a["id"]}',domain='war',action='MARCH_CANCEL',
                              label=f'Anulowanie przemarszu armii na {a.get("targetName") or "cel"} — powrót do bazy',
                              target=owner,effects={'defensive_army':.5,'financial_stability':.2},
                              traits={'strategic_patience':.4,'loss_tolerance':-.4,'revenge':-.2},base=10.0 if owner not in enemies else 6.0,
                              notes=[reason,'Koszt najazdu nie jest zwracany.'],payload={'army_id':a['id'],'group':f'war:cancel:{a["id"]}'}))
    return options


def execute(ctx,option,request_id):
    p={k:v for k,v in option.payload.items() if k not in ('group','required')}
    if option.action=='INTERCEPT':status,data=ctx.call(INTERCEPT,json={**p,'request_id':request_id})
    elif option.action=='CITY_DEFENSE':status,data=ctx.call(CITY_DEFENSE,json={**p,'request_id':request_id})
    elif option.action=='CITY_DEFENSE_WITHDRAW':status,data=ctx.call(CITY_DEFENSE,json=p)
    elif option.action=='MARCH_CANCEL':status,data=ctx.call(CANCEL,json=p)
    else:return None
    if status<400:ctx._forces=None
    from game.paga2.finance import result
    return result(status,data)


ACTIONS=('INTERCEPT','CITY_DEFENSE','CITY_DEFENSE_WITHDRAW','MARCH_CANCEL')
