from game.paga_ai_actor import country_user_id
"""Transactional industry. Inputs and work are settled chronologically in Entenda days."""
from datetime import timedelta
from calendar import monthrange
from decimal import Decimal
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from extensions import db
from models import Panstwo,Region,Wojsko
from game.industry_catalog import build_days,TECHNOLOGIES,FACTORIES,POWER_PLANTS,MINE_RULES,ARMY_GOODS,COAL_POLLUTION,FILTER_TECHNOLOGY,FILTER_COSTS,FACTORY_DEGRADATION,WASTE_FILTER_TECHNOLOGY,WASTE_FILTER_COSTS,FILTER_SECTOR
from game.industry_models import PowerPlant,IndustryClock,IndustryMovement
from game.research_models import AmmunitionFactory,ResearchAccount
from game.commerce_models import Mine,ResourceStock
from game.finance_service import FinanceError,FinanceConflict,_country_for_user,game_now,period_key
from game.finance_models import StateBudget
from game.governance import economy,controlled_ids,army_for_country
from game.mining_service import stock,request_key

DAY=timedelta(days=1)
def month_after(moment):
    year=moment.year+(moment.month==12);month=moment.month%12+1
    return moment.replace(year=year,month=month,day=min(moment.day,monthrange(year,month)[1]))
def ready_at(moment,duration):return month_after(moment) if duration=='month' else moment+timedelta(days=duration)
def researched(session,country,key):
    row=session.get(ResearchAccount,country)
    if row is None or key not in TECHNOLOGIES:return False
    from game.research_timing import developed
    return developed(row.nodes,getattr(row,'timers',None),key,game_now())   # 13 Nov 2026: także po zakończeniu czasu rozwoju

def require_technologies(session,country,keys):
    missing=[TECHNOLOGIES[key]['label'] for key in keys if not researched(session,country,key)]
    if missing:raise FinanceError('Wymagane technologie: '+', '.join(missing)+'.')

def notify(session,country,text):
    from game.models import GamePlayerCountry,utc_now
    from game.forum_models import GameNotification
    owner=country_user_id(session,country)
    if owner is not None:session.add(GameNotification(user_id=owner,notification_type='SYSTEM',system_text=text,created_at=utc_now()))

def change_indicator(session,region_id,field,delta):
    """Environmental indicator of a region (0–100; missing data counts as 0) changed by plants or factories."""
    if not delta:return
    region=session.scalar(select(Region).where(Region.region_id==region_id).with_for_update())
    if region is not None:setattr(region,field,max(0,min(100,int(getattr(region,field) or 0)+delta)))

def change_pollution(session,region_id,delta):change_indicator(session,region_id,'region_zanieczyszczenie_powietrza',delta)
def change_degradation(session,region_id,delta):change_indicator(session,region_id,'region_degradacja_srodowiska',delta)

def available(session,country,code):
    row=session.get(ResourceStock,(country,code));return int(row.quantity) if row else 0

def has_inputs(session,country,inputs,count=1):return all(available(session,country,code)>=amount*count for code,amount in inputs.items())
def consume(session,country,inputs,count=1):
    for code,amount in inputs.items():stock(session,country,code).quantity-=amount*count

def add_output(session,country,code,count):
    if code=='interceptor_ammunition':
        from game.research_service import account_for
        row=account_for(session,country)
        if row.ammunition+count>9223372036854775807:raise FinanceError('Magazyn amunicji jest pełny.')
        row.ammunition+=count
    elif code in ARMY_GOODS:
        row=army_for_country(session,country,lock=True)
        if row is None:row=Wojsko(panstwo_id=country);session.add(row)
        field=ARMY_GOODS[code];value=(getattr(row,field) or 0)+count
        if value>2147483647:raise FinanceError('Przekroczony limit zasobów wojskowych.')
        setattr(row,field,value)
    else:stock(session,country,code).quantity+=count

def factory_can_work(session,f):
    if FACTORIES[f.kind].get('on_demand'):return False   # 13 Nov 2026: fabryka rakiet atomowych produkuje tylko na zamówienie (game.nuclear)
    return f.removed_at is None and f.health>0 and not f.paused and (FACTORIES[f.kind].get('on_demand') or (f.production_target or 0)>0) and (f.production_progress>0 or has_inputs(session,f.panstwo_id,FACTORIES[f.kind]['levels'][f.level-1]['inputs']))
def factory_energy(f):
    """Pobór energii fabryki w trakcie produkcji (e/dzień)."""
    return Decimal(str(FACTORIES[f.kind]['levels'][f.level-1]['energy']))
def idle_energy(f):
    """Pobór energii sprawnej fabryki, która nie produkuje (wstrzymana: brak zlecenia, brak surowców, wyłączona przy deficycie).
    22 Nov 2026: połowa poboru z czasu pracy dla fabryk wstrzymanych ręcznie / po zleceniu.
    30 Nov 2026 (ZEUS-GAME-0001 / WYM0001, WYM0002): połowa poboru, zaokrąglona w dół do pełnych jednostek, dla KAŻDEJ
    zbudowanej, sprawnej fabryki, która nie produkuje. Fabryki na zamówienie (rakiety nuklearne) — bez zmian (game.nuclear)."""
    if f.removed_at is not None or f.health<=0 or FACTORIES[f.kind].get('on_demand'):return Decimal(0)
    return Decimal(int(factory_energy(f)//2))
def finish_order(session,country,f,rule):
    f.paused=True;f.production_target=None;f.production_ordered=None;f.running=False
    notify(session,country,FACTORIES[f.kind]['label']+f' #{f.id}: zlecenie produkcji zrealizowane — fabryka przeszła w stan wstrzymania.')
def order_progress(f):
    """4 Dec 2026: postęp zlecenia produkcji fabryki — {'produced','ordered','percent'} albo None (brak zlecenia).
    Procent liczony z czasu pracy: pozostały czas = pozostałe sztuki × czas cyklu − dni bieżącego cyklu (fabryki z cyklem
    jednodniowym: pozostałe dni produkcji przy pełnej wydajności), odniesiony do czasu całego zlecenia."""
    if f.paused or not f.production_target or f.production_target<=0:return None
    import math
    rule=FACTORIES[f.kind]['levels'][f.level-1]
    remaining=int(f.production_target);ordered=max(remaining,int(f.production_ordered or remaining))
    if rule['days']==1:
        per_day=max(1,int(rule['quantity']));total=math.ceil(ordered/per_day);left=math.ceil(remaining/per_day)
    else:
        cycle=int(f.cycle_days) if f.production_progress>0 and f.cycle_days else (30 if rule['days']=='month' else int(rule['days']))
        total=ordered*cycle;left=max(0,remaining*cycle-int(f.production_progress or 0))
    percent=0 if total<=0 else max(0,min(100,int((total-left)*100//total)))
    return {'produced':ordered-remaining,'ordered':ordered,'percent':percent}
def power_ready(p,moment=None):
    """29 Nov 2026: elektrownia ukończona (ready_at NULL — sprzed wprowadzenia czasu budowy)."""
    return p.ready_at is None or p.ready_at<=(moment or game_now())

def complete_upgrade(obj,moment):
    """29 Nov 2026: koniec rozbudowy elektrowni/kopalni — od tej chwili obiekt pracuje na nowym poziomie."""
    if obj.upgrade_ready_at is not None and obj.upgrade_ready_at<=moment:
        obj.level=min(3,obj.level+1);obj.upgrade_ready_at=None;return True
    return False

def power_can_work(session,p,moment=None):
    rule=POWER_PLANTS[p.kind]
    return p.removed_at is None and p.health==3 and power_ready(p,moment) and (rule['fuel'] is None or available(session,p.panstwo_id,rule['fuel'])>=rule['amounts'][p.level-1])

def settle_industry(session,country,now=None):
    now=now or game_now()
    session.scalar(select(Panstwo.PANSTWO_ID).where(Panstwo.PANSTWO_ID==country).with_for_update())
    clock=session.get(IndustryClock,country)
    if clock is None:
        clock=IndustryClock(panstwo_id=country,settled_at=now);session.add(clock)
    plants=list(session.scalars(select(PowerPlant).where(PowerPlant.panstwo_id==country,PowerPlant.removed_at.is_(None)).order_by(PowerPlant.id).with_for_update()))
    factories=[f for f in session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None)).order_by(AmmunitionFactory.id).with_for_update())
               if not FACTORIES[f.kind].get('on_demand')]   # produkcja na zamówienie rozliczana w game.nuclear.settle_orders
    # Event times are anchored to each object's own commissioning time.
    from game.mining_service import extract_country
    fixed=resident_demand(session,country)+on_demand_energy(session,country)
    airports,rail=transport_items(session,country)
    while True:
        times=[f.produced_at+DAY for f in factories]+[p.checked_at+DAY for p in plants]
        moment=min(times) if times else now+DAY
        if moment>now:break
        extract_country(session,country,moment)
        for p in plants:
            complete_upgrade(p,moment)   # rozbudowa zakończona przed tą dobą — nowy poziom
            if p.checked_at+DAY>moment:continue
            active=power_can_work(session,p,moment)
            if not active and p.running and p.ever_worked:notify(session,country,POWER_PLANTS[p.kind]['label']+f' #{p.id}: produkcja energii została wstrzymana — brak paliwa lub uszkodzenie.')
            if active:
                rule=POWER_PLANTS[p.kind]
                if rule['fuel']:consume(session,country,{rule['fuel']:rule['amounts'][p.level-1]})
                p.ever_worked=True
            p.running=active;p.checked_at+=DAY
        powered=balance_grid(session,factories,sum(plant_output(session,p) for p in plants if p.running),fixed,airports,rail)[0]
        for f in factories:
            if f.produced_at+DAY>moment:continue
            workable=factory_can_work(session,f);active=workable and f.id in powered;rule=FACTORIES[f.kind]['levels'][f.level-1]
            if active:
                if rule['days']==1:
                    count=min([rule['quantity'],int(f.production_target or 0)]+[available(session,country,code)//amount for code,amount in rule['inputs'].items()])
                    consume(session,country,rule['inputs'],count);add_output(session,country,rule['product'],count)
                    f.production_target=int(f.production_target or 0)-count
                else:
                    if f.production_progress==0:
                        consume(session,country,rule['inputs'])
                        f.cycle_days=(month_after(f.produced_at)-f.produced_at).days if rule['days']=='month' else rule['days']
                    f.production_progress+=1
                    if f.production_progress>=f.cycle_days:
                        add_output(session,country,rule['product'],1);f.production_progress=0
                        f.production_target=int(f.production_target or 0)-1
                f.ever_worked=True
                if f.production_target<=0:finish_order(session,country,f,rule);f.produced_at+=DAY;continue
            elif f.running and f.ever_worked and not f.paused and (not workable or not shutdowns_ready(session)):
                # 30 Nov 2026: wyłączenie przy deficycie energii (i wznowienie) zgłasza sync_shutdowns
                notify(session,country,FACTORIES[f.kind]['label']+f' #{f.id}: produkcja została wstrzymana — '+('brak energii w sieci (deficyt energii).' if workable else 'brak surowców lub uszkodzenie.'))
            f.running=active;f.produced_at+=DAY
        session.flush()
    for p in plants:complete_upgrade(p,now)
    sync_shutdowns(session,country,now)   # 30 Nov 2026 (WYM0007): wyłączenia lotnisk / linii / fabryk przy deficycie energii
    extract_country(session,country,now)
    from game.nuclear import settle_orders
    settle_orders(session,country,now)
    clock.settled_at=max(clock.settled_at,now);session.flush()
    return session.get(ResearchAccount,country)

def plant_output(session,plant):
    """Daily output of a working plant scaled by the energy infrastructure of its region (rounded up; 0 below 10)."""
    from game.infrastructure_effects import power_output
    region=session.get(Region,plant.region_id)
    return power_output(POWER_PLANTS[plant.kind]['production'][plant.level-1],region.region_stan_infra_energetycznej if region else 0)

def resident_demand(session,country):
    population=economy(session,country)['population'] or 0
    return Decimal(population)/100000

def on_demand_energy(session,country):
    """18 Nov 2026: fabryki produkujące na zamówienie (rakiety nuklearne) pobierają energię tylko w trakcie realizacji
    zamówienia (zbudowana, sprawna fabryka z aktywnym zamówieniem). Pobór ma pierwszeństwo przed pozostałymi fabrykami."""
    from game.nuclear_models import NuclearOrder
    from game.nuclear import factory_ready_at
    now=game_now();total=Decimal(0)
    for f in session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None),AmmunitionFactory.health>0)):
        if not FACTORIES[f.kind].get('on_demand') or factory_ready_at(f)>now:continue
        if session.scalar(select(NuclearOrder.id).where(NuclearOrder.factory_id==f.id,NuclearOrder.status=='active').limit(1)) is not None:
            total+=Decimal(str(FACTORIES[f.kind]['levels'][f.level-1]['energy']))
    return total

def shutdowns_ready(session):
    from sqlalchemy import inspect
    from game.industry_models import EnergyShutdown
    key='energy_shutdowns_ready'
    if key not in session.info:session.info[key]=inspect(session.connection()).has_table(EnergyShutdown.__tablename__)
    return session.info[key]

def shutdown_rows(session,country=None):
    """Wiersze game_energy_shutdowns (tabela opcjonalna — bez niej: brak wyłączeń kolei i lotnisk)."""
    if not shutdowns_ready(session):return []
    from game.industry_models import EnergyShutdown
    query=select(EnergyShutdown)
    if country is not None:query=query.where(EnergyShutdown.panstwo_id==country)
    return list(session.scalars(query))

def shutdown_ids(session,kind,country=None,exclude_country=None):
    """Id obiektów rodzaju `kind` wyłączonych z powodu deficytu energii (opcjonalnie: przez państwo / z pominięciem państwa)."""
    if not shutdowns_ready(session):return set()
    from game.industry_models import EnergyShutdown
    query=select(EnergyShutdown.object_id).where(EnergyShutdown.kind==kind)
    if country is not None:query=query.where(EnergyShutdown.panstwo_id==country)
    if exclude_country is not None:query=query.where(EnergyShutdown.panstwo_id!=exclude_country)
    return set(session.scalars(query))

def transport_items(session,country):
    """30 Nov 2026 (ZEUS-GAME-0001 / WYM0008): odbiorcy energii w transporcie — lotniska (1 E / 10 000 mieszkańców miasta)
    i odcinki państwa na ukończonych liniach kolejowych (0,05 E/km). Linie wyłączone przez drugie państwo linii nie pobierają
    energii (stoją w całości) i nie są kandydatami do wyłączenia."""
    from game.rail import energy_items as rail_items
    from game.airports import energy_items as airport_items
    if not shutdowns_ready(session):return airport_items(session,country),rail_items(session,country)
    foreign=shutdown_ids(session,'rail',exclude_country=country)
    return airport_items(session,country),[(id,e) for id,e in rail_items(session,country) if id not in foreign]

def transport_demand(session,country):
    """Zużycie kolei i lotnisk przy wszystkich obiektach czynnych (zapotrzebowanie)."""
    airports,rail=transport_items(session,country)
    return sum((e for _,e in rail),Decimal(0)),sum((e for _,e in airports),Decimal(0))

def base_demand(session,country):
    """Zużycie mieszkańców, fabryk na zamówienie, kolei i lotnisk — odejmowane od produkcji przed rozdziałem energii na fabryki."""
    return resident_demand(session,country)+on_demand_energy(session,country)+sum(transport_demand(session,country),Decimal(0))

def balance_grid(session,factories,production,fixed,airports,rail):
    """30 Nov 2026 (ZEUS-GAME-0001 / WYM0007): bilansowanie sieci przy deficycie — w kolejności:
    1. wyłączenie produkcji w fabrykach (od najbardziej energochłonnych; wyłączona fabryka pobiera połowę mocy),
    2. wyłączenie lotnisk (od najbardziej energochłonnych), 3. wyłączenie linii kolejowych (od najdłuższych odcinków państwa).
    Wyłączane jest tylko tyle obiektów, ile trzeba; nadwyżka po wyłączeniu transportu wraca do fabryk.
    fixed — zużycie mieszkańców i fabryk na zamówienie. Zwraca (fabryki produkujące, wyłączone lotniska, wyłączone linie)."""
    idle=sum((idle_energy(f) for f in factories),Decimal(0))
    deficit=sum((e for _,e in airports),Decimal(0))+sum((e for _,e in rail),Decimal(0))-(Decimal(str(production))-fixed-idle)
    off_airports,off_rail=set(),set()
    for items,off in ((airports,off_airports),(rail,off_rail)):
        for id,energy in sorted(items,key=lambda item:(-item[1],-item[0])):
            if deficit<=0:break
            off.add(id);deficit-=energy
    # Wyłączenie dużego obiektu może dać nadwyżkę — najpierw wracają mniejsze wyłączone obiekty transportu (kolej przed lotniskami,
    # bo ma pierwszeństwo), dopiero reszta nadwyżki trafia do fabryk (WYM0007 b: wyłączane tylko tyle, ile trzeba).
    for items,off in ((rail,off_rail),(airports,off_airports)):
        for id,energy in sorted(((i,e) for i,e in items if i in off),key=lambda item:(item[1],item[0])):
            if energy<=-deficit:off.discard(id);deficit+=energy
    transport=sum((e for id,e in airports if id not in off_airports),Decimal(0))+sum((e for id,e in rail if id not in off_rail),Decimal(0))
    return powered_factories(session,factories,production,fixed+transport),off_airports,off_rail

def grid_state(session,country,factories=None,plants=None):
    """Bieżący stan sieci energetycznej państwa (produkcja sprawnych elektrowni)."""
    if factories is None:factories=list(session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None))))
    if plants is None:plants=list(session.scalars(select(PowerPlant).where(PowerPlant.panstwo_id==country,PowerPlant.removed_at.is_(None))))
    production=sum(plant_output(session,p) for p in plants if power_can_work(session,p))
    resident=resident_demand(session,country);special=on_demand_energy(session,country)
    airports,rail=transport_items(session,country)
    powered,off_airports,off_rail=balance_grid(session,factories,production,resident+special,airports,rail)
    return dict(production=production,resident=resident,special=special,airports=airports,rail=rail,factories=factories,
                powered=powered,offAirports=off_airports,offRail=off_rail)

def sync_shutdowns(session,country,now=None):
    """Zapisuje wyłączenia wynikające z bieżącego bilansu (fabryki, lotniska, linie) i powiadamia gracza o wyłączeniu
    oraz wznowieniu pracy (WYM0007 e, f). Bez tabeli game_energy_shutdowns — nic nie robi."""
    if not shutdowns_ready(session):return
    from game.industry_models import EnergyShutdown
    now=now or game_now();state=grid_state(session,country)
    factories={f.id:f for f in state['factories'] if not FACTORIES[f.kind].get('on_demand')}
    wanted={('factory',id) for id,f in factories.items() if factory_can_work(session,f) and id not in state['powered']}
    wanted|={('airport',id) for id in state['offAirports']}|{('rail',id) for id in state['offRail']}
    rows={(row.kind,row.object_id):row for row in shutdown_rows(session,country)}
    added=sorted(wanted-set(rows));removed=sorted(set(rows)-wanted)
    if not added and not removed:return
    for key in added:session.add(EnergyShutdown(panstwo_id=country,kind=key[0],object_id=key[1],since=now))
    for key in removed:session.delete(rows[key])
    session.flush();session.info.pop('energy_shutdowns_ready',None)
    names=_shutdown_names(session,factories,added+removed)
    def text(keys):
        parts=[]
        for kind,label in (('factory','produkcja w fabrykach'),('airport','lotniska'),('rail','linie kolejowe')):
            items=[names.get((k,i),f'#{i}') for k,i in keys if k==kind]
            # najwyżej 5 nazw na rodzaj (system_text ma 1000 znaków) — reszta jako liczba
            if items:parts.append(f'{label}: '+', '.join(items[:5])+(f' oraz {len(items)-5} innych' if len(items)>5 else ''))
        return '; '.join(parts)
    if added:notify(session,country,('Deficyt energii — wyłączono, aby zbilansować sieć: '+text(added)+'. Obiekty wznowią pracę same po zwiększeniu produkcji energii.')[:1000])
    # wznowienie tylko dla obiektów, które faktycznie znów pracują (nie: fabryka bez surowców, zniszczone lotnisko, usunięta linia)
    live={('airport',id) for id,_ in state['airports']}|{('rail',id) for id,_ in state['rail']}|{('factory',id) for id in state['powered']}
    resumed=[key for key in removed if key in live]
    if resumed:notify(session,country,('Produkcja energii wystarcza — wznowiono pracę: '+text(resumed)+'.')[:1000])

def _shutdown_names(session,factories,keys):
    names={}
    from game.airport_models import Airport
    from game.rail_models import RailLine
    from models import Miasto
    for kind,id in keys:
        if kind=='factory' and id in factories:names[(kind,id)]=FACTORIES[factories[id].kind]['label']+f' #{id}'
        elif kind=='airport':
            row=session.get(Airport,id)
            if row:names[(kind,id)]=row.name
        elif kind=='rail':
            row=session.get(RailLine,id)
            if row:
                city=lambda c:session.scalar(select(Miasto.miasto_nazwa).where(Miasto.miasto_id==c)) or f'#{c}'
                names[(kind,id)]=f'{city(row.city_a_id)} – {city(row.city_b_id)}'
    return names

def powered_factories(session,factories,production,base):
    """Energy deficit rule: factories able to work stop from the largest energy consumer until the grid balances.
    30 Nov 2026 (WYM0001/WYM0007): każda sprawna fabryka pobiera co najmniej połowę mocy (idle_energy), także wyłączona;
    wyłączenie produkcji oszczędza więc różnicę między poborem w pracy a poborem we wstrzymaniu."""
    candidates=[f for f in factories if factory_can_work(session,f)]
    idle=sum((idle_energy(f) for f in factories),Decimal(0))
    extra=lambda f:factory_energy(f)-idle_energy(f)
    available=Decimal(str(production))-base-idle;total=sum((extra(f) for f in candidates),Decimal(0))
    powered={f.id for f in candidates}
    for f in sorted(candidates,key=lambda f:(-factory_energy(f),-f.id)):
        if total<=available:break
        powered.discard(f.id);total-=extra(f)
    return powered

def factory_load(factories,working):
    """Pobór fabryk: pełny dla produkujących (`working`), połowa dla pozostałych sprawnych."""
    return sum((factory_energy(f) if f.id in working else idle_energy(f) for f in factories),Decimal(0))

def minimum_demand(session,country,factories=None):
    """Zużycie przy wyłączonej produkcji we wszystkich fabrykach — minimum potrzebne do utrzymania systemu energetycznego."""
    if factories is None:
        factories=list(session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None))))
    return base_demand(session,country)+sum((idle_energy(f) for f in factories),Decimal(0))

def energy_balance(session,country):
    population=economy(session,country)['population'] or 0
    resident=Decimal(population)/100000
    factories=list(session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None))))
    plants=list(session.scalars(select(PowerPlant).where(PowerPlant.panstwo_id==country,PowerPlant.removed_at.is_(None))))
    grid=grid_state(session,country,factories,plants)
    production=grid['production'];special=grid['special'];powered=grid['powered']
    rail_all=sum((e for _,e in grid['rail']),Decimal(0));airports_all=sum((e for _,e in grid['airports']),Decimal(0))
    rail=sum((e for id,e in grid['rail'] if id not in grid['offRail']),Decimal(0))
    airports=sum((e for id,e in grid['airports'] if id not in grid['offAirports']),Decimal(0))
    base=resident+special+rail_all+airports_all
    workable={f.id for f in factories if factory_can_work(session,f)}
    idle=sum((idle_energy(f) for f in factories if f.id not in powered),Decimal(0))
    factories_now=special+factory_load(factories,powered)
    demand=base+factory_load(factories,workable)
    consumption=resident+rail+airports+factories_now
    stopped=sum(1 for f in factories if factory_can_work(session,f) and f.id not in powered)
    sources={kind:dict(production=0,consumption=0,extraction=0) for kind in POWER_PLANTS}
    for plant in plants:
        if power_can_work(session,plant):
            rule=POWER_PLANTS[plant.kind];source=sources[plant.kind]
            source['production']+=plant_output(session,plant)
            source['consumption']+=rule['amounts'][plant.level-1]
    from game.mining_service import resource_ids
    from models import RegionZasob
    dictionary=resource_ids(session)
    for kind,code in [('coal','wegiel_kamienny'),('nuclear','uran')]:
        rates={}
        for mine in session.scalars(select(Mine).where(Mine.panstwo_id==country,Mine.resource==code,Mine.removed_at.is_(None),Mine.health>0,Mine.ready_at<=game_now())):
            rates[mine.region_id]=rates.get(mine.region_id,0)+MINE_RULES[code][3][mine.level-1]
        controlled=controlled_ids(session,country)
        for region,rate in rates.items():
            if session.scalar(select(Region.panstwo_id).where(Region.region_id==region)) not in controlled:continue
            deposit=session.scalar(select(RegionZasob.zloze_ilosc).where(RegionZasob.region_id==region,RegionZasob.zasob_id==dictionary.get(code))) or 0
            from game.infrastructure_effects import extraction_time_factor
            factor=extraction_time_factor(session.scalar(select(Region.region_stan_infra_kolejowej).where(Region.region_id==region)))
            effective=0 if factor is None else float((Decimal(rate)/factor).quantize(Decimal('0.01')))
            sources[kind]['extraction']+=min(effective,max(0,int(deposit)))
    # 30 Nov 2026 (WYM0009): rozbicie zużycia — mieszkańcy, fabryki (w tym na zamówienie), kolej, lotniska
    return dict(consumption=str(consumption),production=str(production),residents=str(resident),idleFactories=str(idle),sufficient=production>=demand,sources=sources,
                demand=str(demand),stoppedFactories=stopped,stoppedAirports=len(grid['offAirports']),stoppedRail=len(grid['offRail']),minimum=str(base+sum((idle_energy(f) for f in factories),Decimal(0))),
                breakdown=dict(residents=str(resident),factories=str(factories_now),rail=str(rail),airports=str(airports)))

def require_idle_power(session,country,energy):
    """30 Nov 2026 (ZEUS-GAME-0001 / WYM0006): nowa fabryka pobiera co najmniej połowę mocy także bez produkcji. Budowa jest
    niemożliwa, gdy bieżąca dzienna produkcja elektrowni nie pokryje zużycia, którego nie da się wyłączyć (mieszkańcy, kolej,
    lotniska, fabryki na zamówienie, wstrzymane fabryki) powiększonego o pobór nowej fabryki bez produkcji. Dotyczy gracza i PAGA2
    (PAGA2 buduje przez ten sam endpoint)."""
    plants=list(session.scalars(select(PowerPlant).where(PowerPlant.panstwo_id==country,PowerPlant.removed_at.is_(None))))
    production=sum((Decimal(str(plant_output(session,p))) for p in plants if power_can_work(session,p)),Decimal(0))
    needed=minimum_demand(session,country)+Decimal(int(Decimal(str(energy))//2))
    if production<needed:
        fmt=lambda v:f'{v:.2f}'.rstrip('0').rstrip('.').replace('.',',')
        raise FinanceError(f'Za mało energii: fabryka nawet bez produkcji pobiera {fmt(Decimal(int(Decimal(str(energy))//2)))} e/dzień, '
                           f'a dzienna produkcja elektrowni ({fmt(production)} e) nie pokryje minimalnego zużycia państwa ({fmt(needed)} e). '
                           'Najpierw rozbuduj energetykę.')

def current_budget(session,country,cost,environment=Decimal(0)):
    from game.budget_transfers import sector_balances
    year,half=period_key(game_now());budget=session.scalar(select(StateBudget).where(StateBudget.panstwo_id==country,StateBudget.game_year==year,StateBudget.period==half).with_for_update())
    if budget is None:raise FinanceError('Najpierw zatwierdź bieżący budżet.')
    if cost>0 or environment>0:
        balances=sector_balances(session,budget)
        if cost>0 and balances['infrastructure']['remaining']<cost:raise FinanceError('Za mało środków w budżecie infrastruktury.')
        if environment>0 and balances[FILTER_SECTOR]['remaining']<environment:raise FinanceError('Za mało środków w budżecie ochrony środowiska.')
    return budget

def change_industry(user_id,data):
    key=request_key(data.get('request_id'));action=data.get('action');category=data.get('category')
    if category not in ('factory','power','mine'):raise FinanceError('Wybierz rodzaj obiektu.')
    models={'factory':AmmunitionFactory,'power':PowerPlant,'mine':Mine}
    with Session(db.engine) as session,session.begin():
        country=_country_for_user(session,user_id,lock=True).PANSTWO_ID
        previous=session.scalar(select(IndustryMovement).where(IndustryMovement.panstwo_id==country,IndustryMovement.request_id==key))
        if previous:
            if previous.payload!=data:raise FinanceConflict('Identyfikator operacji został już użyty.')
            return previous.payload.get('object_id')
        from game.research_service import settle_production
        settle_production(session,country)
        now=game_now();cost=Decimal(0);environment=Decimal(0)
        if action=='build':
            if category=='mine':raise FinanceError('Kopalnię buduje się wyłącznie na poziomie 1 w panelu surowców.')
            kind=data.get('kind');level=data.get('level',1)
            if type(level) is not int:raise FinanceError('Nieprawidłowy poziom.')
            if category=='factory':
                if not isinstance(kind,str) or kind not in FACTORIES or not 1<=level<=len(FACTORIES[kind]['levels']):raise FinanceError('Wybierz fabrykę i prawidłowy poziom.')
                rule=FACTORIES[kind]['levels'][level-1];require_technologies(session,country,rule['technologies']);cost=Decimal(rule['cost'])
            else:
                if not isinstance(kind,str) or kind not in POWER_PLANTS or level!=1:raise FinanceError('Elektrownię można budować tylko na poziomie 1.')
                rule=POWER_PLANTS[kind];require_technologies(session,country,[rule['technology']]);cost=Decimal(rule['costs'][0])
            from game.roads import point
            from game.military_geography import region_contains
            x,y=point([data.get('x'),data.get('y')]);region=data.get('region_id')
            if type(region) is not int or session.scalar(select(Region.region_id).where(Region.region_id==region,Region.panstwo_id.in_(controlled_ids(session,country)))) is None or not region_contains(region,x,y):raise FinanceError('Wskaż punkt we własnym regionie.')
            from game.land_war import require_buildable
            require_buildable(session,region,country)
            from game.nuclear import require_clear
            require_clear(session,x,y)   # 13 Nov 2026: strefa skażenia po uderzeniu atomowym
            if category=='factory' and not FACTORIES[kind].get('on_demand'):
                require_idle_power(session,country,FACTORIES[kind]['levels'][level-1]['energy'])
            if category=='factory' and kind=='shipyard':
                from game.military_geography import naval_location_allowed
                from game.military_flights import calibration
                coastal=session.scalar(select(Region.region_polozenie_id).where(Region.region_id==region))
                if coastal in (None,1) or not naval_location_allowed(region,x,y,calibration(session).km_per_unit):
                    raise FinanceError('Stocznia musi leżeć we własnym regionie nadmorskim, w pasie do 3 km od wybrzeża, tak jak baza morska.')
            military_cost=None
            if category=='factory' and FACTORIES[kind].get('budget_sector')=='armed_forces':
                # 13 Nov 2026: fabryka rakiet z głowicą nuklearną — płatna z budżetu sił zbrojnych (wydatek wojskowy)
                from game.military_service import military_budget
                military,_,free=military_budget(session,country)
                if military is None or free<cost:raise FinanceError('Za mało środków w budżecie sił zbrojnych na bieżący okres budżetowy.')
                military_cost,cost=cost,Decimal(0)
            budget=current_budget(session,country,cost)
            if military_cost is not None:
                from game.military_models import MilitaryExpense
                session.add(MilitaryExpense(panstwo_id=country,budget_id=budget.id,base_id=None,level=1,amount=military_cost))
            if category=='factory':
                obj=AmmunitionFactory(panstwo_id=country,region_id=region,budget_id=budget.id,map_x=x,map_y=y,level=level,kind=kind,cost=0,created_game_at=now,produced_at=now,request_id=key,
                                      waste_filter=False,degradation_points=FACTORY_DEGRADATION,paused=not FACTORIES[kind].get('on_demand'))   # 22 Nov 2026: nowa fabryka czeka na zlecenie
                change_degradation(session,region,obj.degradation_points)
            else:
                # 29 Nov 2026: budowa trwa 1 dzień Entendy na każdy 1 mld ROI kosztu; produkcja od ukończenia
                ready=now+timedelta(days=build_days(cost))
                obj=PowerPlant(panstwo_id=country,region_id=region,map_x=x,map_y=y,level=1,kind=kind,investment=cost,created_game_at=now,checked_at=ready,ready_at=ready,
                               air_filter=False,pollution_points=COAL_POLLUTION if kind=='coal' else 0)
                change_pollution(session,region,obj.pollution_points)
            session.add(obj);session.flush()
        else:
            object_id=data.get('object_id')
            if type(object_id) is not int:raise FinanceError('Wybierz obiekt.')
            obj=session.scalar(select(models[category]).where(models[category].id==object_id).with_for_update())
            if obj is None or obj.removed_at is not None:raise FinanceError('Nie znaleziono własnego aktywnego obiektu.')
            host_removal=False
            if obj.panstwo_id!=country:
                from game.foreign_mining import host_may_remove
                if category!='mine' or action!='remove' or not host_may_remove(session,obj,country,now):raise FinanceError('Obcy obiekt można zlikwidować na własnym terytorium po 180 dniach od ukończenia budowy.')
                host_removal=True
            if action!='remove':
                # Upgrades, filters and repairs are construction too; liquidation stays possible.
                from game.land_war import require_buildable
                require_buildable(session,obj.region_id,country)
            on_demand=category=='factory' and FACTORIES[obj.kind].get('on_demand')
            if on_demand and action in ('order','cancel_order'):
                from game.nuclear import order_missiles,cancel_order
                if action=='order':order_missiles(session,country,obj,data.get('count'),key,now)
                else:cancel_order(session,country,obj,now)
                budget=current_budget(session,country,Decimal(0))
                session.add(IndustryMovement(panstwo_id=country,budget_id=budget.id,amount=0,request_id=key,payload=data,sector='armed_forces'))
                return obj.id
            if on_demand and action in ('pause','resume','upgrade'):raise FinanceError(FACTORIES[obj.kind]['label']+' produkuje wyłącznie na zamówienie.')
            if action=='remove':
                if on_demand and FACTORIES[obj.kind].get('budget_sector')=='armed_forces':value=0   # koszt budowy pokryty z budżetu sił zbrojnych — likwidacja bez zwrotu (fabryka satelitów: zwrot jak zwykła fabryka, 26 Nov 2026)
                elif category=='factory':value=FACTORIES[obj.kind]['levels'][obj.level-1]['cost']
                elif category=='power':value=min(Decimal(POWER_PLANTS[obj.kind]['costs'][obj.level-1]),Decimal(obj.investment))   # 21 Nov 2026: nie więcej niż faktyczny nakład (podwyżka cen elektrowni)
                else:value=MINE_RULES[obj.resource][2][obj.level-1]*1000000000
                cost=0 if host_removal else -Decimal(value)/4;obj.removed_at=now
                if category in ('factory','power'):obj.running=False
                # Liquidation removes the pollution the plant added; filter costs are not refunded.
                if category in ('power','mine') and obj.pollution_points:change_pollution(session,obj.region_id,-obj.pollution_points);obj.pollution_points=0
                if category=='factory' and obj.degradation_points:change_degradation(session,obj.region_id,-obj.degradation_points);obj.degradation_points=0
                from game.military_models import MissileDefense
                defense=session.scalar(select(MissileDefense).where(MissileDefense.target_kind==category,MissileDefense.target_id==obj.id))
                if defense:defense.health=0;defense.ammunition=0
            elif action=='upgrade' and category in ('mine','power'):
                if obj.upgrade_ready_at is not None:raise FinanceError('Trwa rozbudowa obiektu — kolejną można zlecić po jej zakończeniu.')
                if obj.level>=3:raise FinanceError('Maksymalny poziom wynosi 3.')
                if obj.health<=0:raise FinanceError('Zniszczonego obiektu nie można rozbudować.')
                if category=='power' and not power_ready(obj,now):raise FinanceError('Elektrownia jest jeszcze w budowie.')
                if category=='mine':
                    if obj.ready_at>now:raise FinanceError('Kopalnia jest jeszcze w budowie.')
                    rule=MINE_RULES[obj.resource];require_technologies(session,country,[rule[1]]);cost=Decimal(rule[2][obj.level]*1000000000)
                else:
                    if obj.health!=3:raise FinanceError('Najpierw napraw elektrownię.')
                    rule=POWER_PLANTS[obj.kind];require_technologies(session,country,[rule['technology']]);cost=Decimal(rule['costs'][obj.level])
                    # A filter follows the plant to the next level; the price difference of the filter is added.
                    if obj.air_filter:environment=Decimal(FILTER_COSTS[obj.level]-FILTER_COSTS[obj.level-1])
                # 29 Nov 2026: rozbudowa trwa 1 dzień Entendy na każdy 1 mld ROI kosztu; do jej końca obiekt pracuje na dotychczasowym poziomie
                obj.investment+=cost;obj.upgrade_ready_at=now+timedelta(days=build_days(cost))
            elif action=='filter' and category=='power':
                if obj.kind!='coal':raise FinanceError('Filtr zanieczyszczeń można zamontować tylko na elektrowni węglowej.')
                if obj.air_filter:raise FinanceError('Ta elektrownia ma już filtr zanieczyszczeń.')
                if obj.health<=0:raise FinanceError('Na zniszczonej elektrowni nie można zamontować filtra.')
                require_technologies(session,country,[FILTER_TECHNOLOGY])
                environment=Decimal(FILTER_COSTS[obj.level-1]);obj.air_filter=True
                if obj.pollution_points:change_pollution(session,obj.region_id,-obj.pollution_points);obj.pollution_points=0
            elif action=='waste_filter' and category=='factory':
                if obj.waste_filter:raise FinanceError('Ta fabryka ma już filtr odpadów fabrycznych.')
                if obj.health<=0:raise FinanceError('Na zniszczonej fabryce nie można zamontować filtra.')
                require_technologies(session,country,[WASTE_FILTER_TECHNOLOGY])
                environment=Decimal(WASTE_FILTER_COSTS[obj.level-1]);obj.waste_filter=True
                if obj.degradation_points:change_degradation(session,obj.region_id,-obj.degradation_points);obj.degradation_points=0
            elif action=='repair' and category=='power':
                if obj.health==3:raise FinanceError('Elektrownia jest sprawna.')
                cost=(obj.investment*Decimal(3-obj.health)/3).quantize(Decimal('.01'));obj.health=3
            elif action=='pause' and category=='factory':obj.paused=True;obj.production_target=None;obj.production_ordered=None;obj.running=False
            elif action=='resume' and category=='factory':
                # 22 Nov 2026: wznowienie = zlecenie produkcji określonej liczby sztuk (po realizacji fabryka sama się wstrzymuje)
                if FACTORIES[obj.kind].get('on_demand'):raise FinanceError('Ta fabryka produkuje na zamówienie.')
                if obj.health<=0:raise FinanceError('Zniszczona fabryka nie może produkować.')
                quantity=data.get('quantity')
                if type(quantity) is not int or not 1<=quantity<=1000000000:raise FinanceError('Podaj liczbę sztuk do wyprodukowania (co najmniej 1).')
                obj.paused=False;obj.production_target=quantity;obj.production_ordered=quantity;obj.running=False
            else:raise FinanceError('Nieprawidłowa operacja obiektu.')
            if host_removal:
                budget=session.scalar(select(StateBudget).where(StateBudget.panstwo_id==country).order_by(StateBudget.id.desc()).limit(1))
                if budget is None:return obj.id
            else:budget=current_budget(session,country,cost,environment)
        # Filters are charged to the environmental protection budget; an upgrade with a filter charges both sectors
        # (the second movement gets a request id derived from the operation, so a retry stays idempotent).
        if environment and not cost:
            session.add(IndustryMovement(panstwo_id=country,budget_id=budget.id,amount=environment,request_id=key,payload=data,sector=FILTER_SECTOR))
        else:
            session.add(IndustryMovement(panstwo_id=country,budget_id=budget.id,amount=cost,request_id=key,payload=data,sector='infrastructure'))
            if environment:
                from uuid import uuid5,NAMESPACE_URL
                session.add(IndustryMovement(panstwo_id=country,budget_id=budget.id,amount=environment,request_id=str(uuid5(NAMESPACE_URL,'industry-filter:'+key)),payload=data,sector=FILTER_SECTOR))
        return obj.id

def upgrade_progress(obj,category,now=None):
    """30 Nov 2026: postęp trwającej rozbudowy (%) — początek = koniec rozbudowy − czas wynikający z jej kosztu (1 dzień na 1 mld ROI)."""
    if obj.upgrade_ready_at is None or obj.level>=3:return None
    cost=MINE_RULES[obj.resource][2][obj.level]*1000000000 if category=='mine' else POWER_PLANTS[obj.kind]['costs'][obj.level]
    span=timedelta(days=build_days(cost)).total_seconds();left=(obj.upgrade_ready_at-(now or game_now())).total_seconds()
    return max(0,min(99,int((span-left)/span*100))) if span>0 else 99

def object_data(obj,category,powered=None):
    if category=='factory':
        rule=FACTORIES[obj.kind];spec=rule['levels'][obj.level-1];label=rule['label'];icon=rule['icon'];health=obj.health
        workable=factory_can_work(__import__('sqlalchemy.orm',fromlist=['object_session']).object_session(obj),obj)
        # 30 Nov 2026 (ZEUS-GAME-0001 / WYM0002): fabryka, która nie produkuje (brak zlecenia, brak surowców, wyłączenie przy
        # deficycie energii), jest automatycznie „wstrzymana” i pobiera połowę mocy; wraca do pracy sama, gdy ustąpi przyczyna
        # (surowce w magazynie, energia w sieci). Zlecenie produkcji nadal wznawia gracz / PAGA2.
        if obj.health<=0:status,reason='zniszczona',None
        elif obj.paused:status,reason='wstrzymana','brak zlecenia'
        elif not workable:status,reason='wstrzymana','brak surowców'
        elif powered is not None and obj.id not in powered:status,reason='wstrzymana','brak energii'
        else:status,reason='pracuje',None
        from sqlalchemy.orm import object_session
        session=object_session(obj)
        missing={code:amount-available(session,obj.panstwo_id,code) for code,amount in spec['inputs'].items() if available(session,obj.panstwo_id,code)<amount} if obj.production_progress==0 else {}
        extra=dict(wasteFilter=bool(obj.waste_filter),degradation=int(obj.degradation_points or 0),
                   wasteFilterCost=WASTE_FILTER_COSTS[obj.level-1] if not obj.waste_filter else None,paused=obj.paused,pauseReason=reason,target=obj.production_target,idleEnergy=float(idle_energy(obj)),currentEnergy=float(factory_energy(obj) if status=='pracuje' else idle_energy(obj)),energy=spec['energy'],product=spec['product'],quantity=spec['quantity'],days=spec['days'],missingInputs=missing,orderProgress=order_progress(obj),ready=True,progress=100,effectiveQuantity=spec['quantity'] if status=='pracuje' else 0)
    elif category=='power':
        rule=POWER_PLANTS[obj.kind];label=rule['label'];icon=rule['icon'];health=obj.health*100/3
        status='w budowie' if not power_ready(obj) else 'zniszczona' if obj.health==0 else 'uszkodzona' if obj.health<3 else 'pracuje' if power_can_work(__import__('sqlalchemy.orm',fromlist=['object_session']).object_session(obj),obj) else 'brak paliwa'
        from sqlalchemy.orm import object_session
        from game.infrastructure_effects import energy_factor
        region=object_session(obj).get(Region,obj.region_id)
        output=plant_output(object_session(obj),obj)
        if status=='pracuje' and output==0:status='brak infrastruktury'
        built=power_ready(obj);stamp=lambda value:value.isoformat()+'Z' if value else None
        span=max(1,(obj.ready_at-obj.created_game_at).total_seconds()) if obj.ready_at else 1
        extra=dict(ready=built,readyAt=stamp(obj.ready_at),progress=100 if built else max(0,min(99,int((game_now()-obj.created_game_at).total_seconds()/span*100))),
                   upgradeReadyAt=stamp(obj.upgrade_ready_at),upgradeLevel=obj.level+1 if obj.upgrade_ready_at else None,upgradeProgress=upgrade_progress(obj,'power'),
                   effectiveDailyProduction=output if status=='pracuje' else 0,dailyProduction=rule['production'][obj.level-1],
                   efficiencyPercent=int(energy_factor(region.region_stan_infra_energetycznej if region else 0)*100),repairCost=str((obj.investment*Decimal(3-obj.health)/3).quantize(Decimal('.01'))),
                   upgradeCost=rule['costs'][obj.level]+(FILTER_COSTS[obj.level]-FILTER_COSTS[obj.level-1] if obj.air_filter else 0) if obj.level<3 else None,
                   upgradeFilterCost=FILTER_COSTS[obj.level]-FILTER_COSTS[obj.level-1] if obj.air_filter and obj.level<3 else None,
                   airFilter=bool(obj.air_filter),pollution=int(obj.pollution_points or 0),
                   filterCost=FILTER_COSTS[obj.level-1] if obj.kind=='coal' and not obj.air_filter else None)
    else:
        from game.mining_service import mine_data
        return {**mine_data(obj,game_now()),'upgradeProgress':upgrade_progress(obj,'mine'),'upgradeReadyAt':obj.upgrade_ready_at.isoformat()+'Z' if obj.upgrade_ready_at else None,'upgradeLevel':obj.level+1 if obj.upgrade_ready_at else None,'category':'mine','kind':obj.resource,'icon':'KOPALNIA.svg','status':'w budowie' if obj.ready_at>game_now() else 'zniszczona' if obj.health<=0 else 'gotowa','refund':str(Decimal(MINE_RULES[obj.resource][2][obj.level-1]*1000000000)/4)}
    refund=Decimal(FACTORIES[obj.kind]['levels'][obj.level-1]['cost'] if category=='factory' else min(Decimal(POWER_PLANTS[obj.kind]['costs'][obj.level-1]),Decimal(obj.investment)))/4
    if category=='factory' and FACTORIES[obj.kind].get('on_demand'):
        # 13 Nov 2026: fabryka rakiet z głowicą nuklearną — budowa 31 dni, produkcja na zamówienie
        from sqlalchemy.orm import object_session
        from game.nuclear import factory_info
        info=factory_info(object_session(obj),obj,game_now());extra.update(info)
        if rule.get('budget_sector')=='armed_forces':refund=Decimal(0)
        status='zniszczona' if obj.health<=0 else 'w budowie' if not info['ready'] else 'produkuje' if info['order'] else 'czeka na zamówienie'
    return dict(refund=str(refund),id=obj.id,category=category,kind=obj.kind,countryId=obj.panstwo_id,regionId=str(obj.region_id),name=label+f' #{obj.id}',icon=icon,level=obj.level,position=[obj.map_x,obj.map_y],health=health,status=status,**extra)

def industry_state(session,country):
    from game.commerce import goods_catalog
    from flask import url_for
    from game.budget_transfers import sector_balances
    from game.industry_catalog import GOODS
    year,half=period_key(game_now());budget=session.scalar(select(StateBudget).where(StateBudget.panstwo_id==country,StateBudget.game_year==year,StateBudget.period==half))
    from game.mining_service import resource_ids
    from models import RegionZasob
    dictionary=resource_ids(session);codes={id:code for code,id in dictionary.items()}
    deposits={}
    for region,resource,amount in session.execute(select(RegionZasob.region_id,RegionZasob.zasob_id,RegionZasob.zloze_ilosc).join(Region,Region.region_id==RegionZasob.region_id).where(Region.panstwo_id.in_(controlled_ids(session,country)),RegionZasob.zasob_id.in_(codes))):
        deposits.setdefault(str(region),{})[codes[resource]]=int(amount or 0)
    plants=list(session.scalars(select(PowerPlant).where(PowerPlant.panstwo_id==country,PowerPlant.removed_at.is_(None))))
    factories=list(session.scalars(select(AmmunitionFactory).where(AmmunitionFactory.panstwo_id==country,AmmunitionFactory.removed_at.is_(None))))
    powered=grid_state(session,country,factories,plants)['powered']   # 30 Nov 2026: z bilansowaniem lotnisk i kolei (WYM0007)
    objects=[object_data(row,category,powered) for category,model in [('factory',AmmunitionFactory),('power',PowerPlant),('mine',Mine)] for row in session.scalars(select(model).where(model.panstwo_id==country,model.removed_at.is_(None)).order_by(model.id))]
    from game.foreign_mining import map_regions
    foreign=map_regions(session,country)
    known=set(foreign_id for foreign_id,r in foreign.items() if r['permit'])
    for rid,resource,amount in session.execute(select(RegionZasob.region_id,RegionZasob.zasob_id,RegionZasob.zloze_ilosc).where(RegionZasob.region_id.in_([int(r) for r in known] or [0]),RegionZasob.zasob_id.in_(codes))):
        deposits.setdefault(str(rid),{})[codes[resource]]=int(amount or 0)
    from game.foreign_mining import host_may_remove
    for mine in session.scalars(select(Mine).join(Region,Region.region_id==Mine.region_id).where(Region.panstwo_id.in_(controlled_ids(session,country)),Mine.panstwo_id!=country,Mine.removed_at.is_(None))):
        obj=object_data(mine,'mine',powered);obj['hostManaged']=True;obj['canHostRemove']=host_may_remove(session,mine,country,game_now());objects.append(obj)
    remaining={region:dict(values) for region,values in deposits.items()}
    from game.infrastructure_effects import extraction_time_factor
    from services.natural_resources import RESOURCES as _resources
    RESOURCE_LABELS=dict(_resources)
    rail={str(id):level for id,level in session.execute(select(Region.region_id,Region.region_stan_infra_kolejowej).where(Region.region_id.in_({int(obj['regionId']) for obj in objects if obj['category']=='mine'} or {0})))}
    for obj in objects:
        if obj['category']!='mine':continue
        region=remaining.get(obj['regionId'],{})
        deposit=max(0,region.get(obj['kind'],0))
        active=obj['ready'] and obj['health']>0
        factor=extraction_time_factor(rail.get(obj['regionId']))
        obj['extractionTimePercent']=int(factor*100) if factor is not None else None
        daily=0 if factor is None else float((Decimal(str(obj['dailyExtraction']))/factor).quantize(Decimal('0.01')))
        obj['effectiveDailyExtraction']=min(daily,deposit) if active else 0
        # 23 Nov 2026: status mówi, którego surowca brakuje (np. wyczerpana ropa w regionie z węglem — inny surowiec nie pomaga)
        if active:obj['status']=('pracuje' if deposit else f'złoże wyczerpane — w regionie nie ma już surowca: {RESOURCE_LABELS.get(obj["kind"],obj["kind"]).lower()}') if factor is not None else 'brak infrastruktury'
        region[obj['kind']]=deposit-obj['effectiveDailyExtraction']
    return dict(foreignRegions=foreign,deposits=deposits,energy=energy_balance(session,country),budget=str(sector_balances(session,budget)['infrastructure']['remaining']) if budget else '0',
        technologies={key:researched(session,country,key) for key in TECHNOLOGIES},technologyLabels={key:rule['label'] for key,rule in TECHNOLOGIES.items()},
        factories=FACTORIES,powerPlants=POWER_PLANTS,mines={key:dict(label=rule[0],technology=rule[1],costs=[cost*1000000000 for cost in rule[2]],extraction=rule[3],days=rule[4]) for key,rule in MINE_RULES.items()},goods=goods_catalog(),
        objects=objects)
