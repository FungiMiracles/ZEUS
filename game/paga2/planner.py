"""Planowanie wieloetapowe PAGA2.

Cel (np. „fabryka czołgów”) jest rozkładany na ścieżkę etapów wynikającą z reguł gry:
technologie (zakup punktów rozwoju → inwestycja, od korzenia drzewa) → surowce do produkcji (kopalnia, gdy jest złoże;
w przeciwnym razie zakup w handlu) → energia (elektrownia, gdy brakuje mocy) → budowa obiektu.
Ścieżka jest przeliczana przy każdym przebiegu z bieżącego stanu państwa, więc każdy etap jest ponownie sprawdzany
(czy nadal potrzebny, czy możliwy). Cel, którego nie da się osiągnąć (brak złoża, brak wybrzeża, technologia niedostępna),
jest rozpoznawany i zamykany z podanym powodem.
"""
import math
from uuid import uuid5,NAMESPACE_URL
from sqlalchemy import select
from sqlalchemy.orm import Session
from extensions import db
from game.industry_catalog import TECHNOLOGIES,FACTORIES,POWER_PLANTS,MINE_RULES,GOODS
from game.paga2.engine import Adapter,register
from game.paga2.scoring import Option
from game.paga2.models import Paga2Plan,utc_now

from game.research_service import POINT_PRICE   # cena punktu rozwoju — jedno źródło prawdy (13 Nov 2026: 150 mln ROI)
MINE_COSTS={code:values[2][0]*1000000000 for code,values in MINE_RULES.items()}
# 29 Nov 2026: plan bez postępu jest porzucany po ABANDON_AFTER_DAYS dniach gry (wcześniej po stałych 720 przebiegach, co przy
# cyklu co 2 h gry dawało ok. 60 dni). Liczba przebiegów wynika z interwału administratora: cykl trwa interval × 12 minut gry
# niezależnie od tempa zegara (engine.paga2_scheduler.cycle_minutes). Czekanie na trwający rozwój technologii jest postępem
# (licznik się zeruje) — wcześniej cele z badaniami trwającymi 124–182 dni (okręt, okręt podwodny, lotniskowiec) nie miały szans.
ABANDON_AFTER_DAYS=180
ABANDON_AFTER=720              # wartość zapasowa (brak konfiguracji PAGA2)


def abandon_after(interval_minutes=None):
    """Liczba przebiegów bez postępu odpowiadająca ABANDON_AFTER_DAYS dniom gry przy danym interwale administratora."""
    from engine.paga2_scheduler import BASE_SPEED
    if not interval_minutes or interval_minutes<=0:return ABANDON_AFTER
    return max(1,math.ceil(ABANDON_AFTER_DAYS*24*60/(float(interval_minutes)*BASE_SPEED)))


def researching(evaluation):
    """Etap „technologia w trakcie rozwoju” — punkty zainwestowane, gra liczy czas rozwoju."""
    return any(s['kind']=='research' and s['status']=='blocked' for s in evaluation.steps)
RESOURCE_LABELS={'wegiel_kamienny':'węgiel kamienny','ropa_naftowa':'ropa naftowa','zloto':'złoto','srebro':'srebro','kamien':'kamień','natsyt':'natsyt',
                 'kerbit':'kerbit','cemium':'cemium','zelazo':'żelazo','uran':'uran'}

# Cele służące priorytetom strategicznym (kolejność = preferencja w obrębie priorytetu).
PRIORITY_GOALS={
    # 29 Nov 2026: fabryki poziomu 2–3 (inny produkt na każdym poziomie) i stocznia (okręty → desant, okręty podwodne)
    # 29 Nov 2026: fabryka wyrzutni rakiet (salwa bazy lądowej = 10 rakiet na wyrzutnię; wcześniej wyrzutnie tylko z danych początkowych)
    'offensive_army':['factory:tanks','factory:missiles','factory:launchers','factory:armored','factory:drones','factory:fighters','factory:shipyard','factory:missiles:2',
                      'factory:nuclear_missiles','factory:satellites','tech:naval_landing','factory:shipyard:2','factory:missiles:3','factory:shipyard:3'],
    # 26 Nov 2026: satelity szpiegowskie (technologia → fabryka satelitów; zamówienia, start i misje — game.paga2.satellites)
    'intelligence':['factory:satellites','tech:radar'],
    'conquest':['factory:tanks','factory:armored','factory:missiles','factory:launchers','factory:shipyard','tech:naval_landing','factory:missiles:2'],   # 28 Nov 2026: desant z okrętów
    'defensive_army':['factory:interceptor_ammo','tech:radar','factory:missiles','factory:launchers','factory:shipyard','factory:missiles:2','factory:shipyard:2'],
    'production':['factory:chips','mine:zelazo','mine:ropa_naftowa','factory:interceptor_ammo','factory:chips:2','factory:chips:3'],
    'research':['tech:it_industry','tech:chip_simple','tech:energy_industry','tech:environment_tech','tech:mining_industry'],
    'infrastructure':['tech:rail_transport','tech:air_transport','power:wind','power:solar','mine:kamien','mine:wegiel_kamienny'],   # 19 Nov 2026: kolej; 20 Nov 2026: lotnictwo
    'environment':['tech:air_filters','tech:waste_filters','power:solar','power:wind'],
    # 22 Nov 2026: kolej i lotnictwo na początku — od zmiany handlu (magazyny, drogi dostawy) są warunkiem handlu lądowego i lotniczego
    'trade':['tech:rail_transport','tech:air_transport','mine:zloto','mine:srebro','mine:kerbit','mine:natsyt','mine:ropa_naftowa'],
}
TRANSPORT_GOALS=('tech:rail_transport','tech:air_transport')
ISOLATION_BONUS=.6   # 4 Dec 2026: państwo bez drogi dostawy (game.paga2.trade.isolated) — kolej i lotnictwo na czele kolejki celów
TRANSPORT_TRADE_BONUS=.15   # premia w wyborze nowych celów: ×(skłonność do handlu − 50)/50 (skłonność 100 → +0,15 ≈ waga 1. priorytetu)
# Powinowactwo cech do rodzajów celów (skala -1..1).
MILITARY_FACTORIES={'tanks','missiles','armored','drones','fighters','shipyard','interceptor_ammo','launchers'}
PRODUCT_LABELS={'warships':'okręty wojenne','submarines':'okręty podwodne','carriers':'lotniskowce'}
REBUILD_BONUS=.3   # 29 Nov 2026: premia w wyborze celów za odbudowę fabryki zniszczonej (albo zlikwidowanej po zniszczeniu)


def factory_goal(code):
    """'missiles:2' → ('missiles', 2); 'missiles' → ('missiles', 1). Cel z poziomem = fabryka budowana od razu na tym poziomie
    (gra buduje fabrykę na wybranym poziomie; każdy poziom wytwarza inny produkt, np. rakiety krótkiego / średniego / dalekiego zasięgu)."""
    kind,_,level=code.partition(':')
    try:return kind,max(1,int(level)) if level else 1
    except ValueError:return kind,1


def factory_goal_key(kind,level):return f'factory:{kind}' if level<=1 else f'factory:{kind}:{level}'


def goal_label(goal):
    kind,_,code=goal.partition(':')
    if kind=='tech':return 'Technologia: '+TECHNOLOGIES.get(code,{}).get('label',code)
    if kind=='factory':
        code,level=factory_goal(code)
        label=FACTORIES.get(code,{}).get('label',code)
        if level>1 and code in FACTORIES and level<=len(FACTORIES[code]['levels']):
            product=FACTORIES[code]['levels'][level-1]['product']
            label+=f' (poziom {level}: {PRODUCT_LABELS.get(product) or GOODS.get(product,(product,))[0]})'
        return label
    if kind=='mine':return MINE_RULES.get(code,(code,))[0]
    if kind=='power':return POWER_PLANTS.get(code,{}).get('label',code)
    if kind=='energy':return f'Rozbudowa energetyki (+{code} jedn. energii na dzień)'
    if kind in ('recapture','conquer'):
        target,_,id=code.partition(':')
        return ('Odbicie ' if kind=='recapture' else 'Zdobycie ')+('miasta' if target=='city' else 'bazy')+f' #{id}'
    return goal


PLANNER_KINDS=('tech','factory','mine','power','energy')   # 30 Nov 2026: energy — rozbudowa energetyki przed koleją / lotniskiem   # plany wojskowe (recapture/conquer) prowadzi moduł wojny


def goal_traits(goal):
    kind,_,code=goal.partition(':')
    if kind=='factory':code=factory_goal(code)[0]
    if kind=='factory' and code=='satellites':return {'espionage':.8,'secrecy':.3,'ambition':.3,'militarism':.2}
    if kind=='factory':return {'industrialism':.7,'militarism':.6 if code in MILITARY_FACTORIES else 0,'ecology':-.3}
    if kind=='mine':return {'industrialism':.6,'ecology':-.4,'trade_propensity':.3 if code in ('zloto','srebro','kerbit','natsyt') else 0}
    if kind=='power':return {'industrialism':.4,'ecology':.6 if code in ('wind','solar') else -.6}
    if kind=='energy':return {'industrialism':.4}
    if code in ('air_filters','waste_filters','environment_tech'):return {'ecology':.8}
    if code=='radar':return {'militarism':.4,'secrecy':.3}
    if goal in TRANSPORT_GOALS:return {'trade_propensity':.8,'industrialism':.3,'isolationism':-.3,'ambition':.2}   # 22 Nov 2026
    return {'ambition':.3}


def goal_categories(goal):
    kind,_,code=goal.partition(':')
    if kind=='factory':code=factory_goal(code)[0]
    if kind=='factory' and code in MILITARY_FACTORIES:return {'imperialist':.6,'hegemonic':.4,'isolationist':.2}
    if kind in ('factory','mine'):return {'economic':.6}
    if kind in ('power','energy'):return {'economic':.3,'welfare':.2}
    return {'economic':.2}


# ---------------- rozkład celu na etapy ----------------

def step(key,kind,label,status,params=None,reason=None,cost=0,sector=None):
    return {'key':key,'kind':kind,'label':label,'status':status,'params':params or {},'reason':reason,'cost':cost,'sector':sector}


class Plan:
    """Wynik rozkładu: lista etapów (statusy: done / ready / blocked / building / external) albo powód niemożliwości."""
    def __init__(self):self.steps=[];self.impossible=None;self._seen=set()
    def add(self,item):
        if item['key'] not in self._seen:self._seen.add(item['key']);self.steps.append(item)
    def blocked(self):return any(s['status'] in ('ready','blocked') for s in self.steps)
    def next(self):
        for s in self.steps:
            if s['status']=='ready':return s
            if s['status']=='blocked':return None
        return None
    def done(self):return self.impossible is None and all(s['status'] in ('done','building','external') for s in self.steps)


def research(plan,node,h,points):
    """Ścieżka technologii od korzenia. points: punkty rozwoju jeszcze nieprzydzielone w tym planie (słownik z kluczem 'left')."""
    rule=TECHNOLOGIES.get(node)
    if rule is None:plan.impossible=f'Technologia {node} jest niedostępna w grze.';return False
    if h.developed(node):plan.add(step(f'tech:{node}','research',f'Technologia: {rule["label"]}','done'));return True
    if getattr(h,'researching',None) and h.researching(node):
        # 13 Nov 2026: punkty zainwestowane, trwa czas rozwoju — czekamy (bez ponownej inwestycji)
        plan.add(step(f'tech:{node}','research',f'Technologia: {rule["label"]} — w trakcie rozwoju','blocked',reason='Trwa rozwój technologii.'));return False
    # Cała ścieżka od korzenia drzewa: technologie nadrzędne najpierw, potomne jako kolejne etapy.
    # 13 Nov 2026: technologia może wymagać kilku wcześniejszych (rakieta z głowicą nuklearną: rakiety dalekiego zasięgu, uran, chip cemium I)
    required=rule.get('requires') or ([rule['parent']] if rule['parent'] else [])
    parent_ready=all([research(plan,code,h,points) for code in required]) if required else True
    if plan.impossible:return False
    need=h.missing_points(node);use=min(points['left'],need);short=need-use;points['left']-=use
    if short>0:
        plan.add(step(f'buy:{node}','buy_points',f'Zakup {short} pkt rozwoju na „{rule["label"]}”','ready',{'node':node,'count':short},cost=short*getattr(h,'point_price',POINT_PRICE),sector='research'))
    status='ready' if parent_ready and short==0 else 'blocked'
    reason=None if status=='ready' else ('Najpierw technologia nadrzędna.' if not parent_ready else 'Brakuje punktów rozwoju.')
    plan.add(step(f'invest:{node}','invest',f'Inwestycja {need} pkt w „{rule["label"]}”','ready' if status=='ready' else 'blocked',{'node':node,'count':need},reason))
    return False


def mine(plan,resource,h,*,required=True):
    rule=MINE_RULES.get(resource)
    if rule is None:plan.impossible=f'Nie ma kopalni surowca {resource}.';return False
    if h.has_mine(resource):
        plan.add(step(f'mine:{resource}','build_mine',rule[0],'done' if h.mine_ready(resource) else 'building'));return True
    if not h.deposit_regions(resource):
        if required:plan.impossible=f'Brak złóż surowca „{RESOURCE_LABELS.get(resource,resource)}” we własnych, nieokupowanych regionach.'
        return False
    tech_ready=research(plan,rule[1],h,plan.points)
    plan.add(step(f'mine:{resource}','build_mine',rule[0],'ready' if tech_ready else 'blocked',{'resource':resource,'regions':h.deposit_regions(resource)},
                  None if tech_ready else 'Wymagana technologia wydobycia.',cost=MINE_COSTS[resource],sector='infrastructure'))
    return False


def supply(plan,resource,h):
    """Surowiec/towar do produkcji: zapas, kopalnia (jeśli jest złoże), fabryka chipów albo zakup w handlu (etap nieblokujący)."""
    if h.stock.get(resource,0)>0 or h.mine_ready(resource):return
    if resource in MINE_RULES:
        if h.deposit_regions(resource):mine(plan,resource,h);return
        plan.add(step(f'buy:{resource}','acquire',f'Zakup surowca „{RESOURCE_LABELS.get(resource,resource)}” w handlu (brak własnych złóż)','external',{'resource':resource}))
        return
    if resource.startswith('chip_'):
        # 29 Nov 2026: chip danego rodzaju wytwarza tylko fabryka chipów na odpowiednim poziomie (prosty — poziom 1)
        level=next((i+1 for i,l in enumerate(FACTORIES['chips']['levels']) if l['product']==resource),1)
        if h.has_factory('chips',level):return
        if level>1:
            plan.add(step(f'buy:{resource}','acquire',f'Zakup towaru „{GOODS.get(resource,(resource,))[0]}” w handlu','external',{'resource':resource}));return
        factory(plan,'chips',h,top=False)
        return


def fuel_balance(h,code):
    """Dzienne zużycie paliwa przez sprawne elektrownie na to paliwo oraz wydobycie własnych kopalń (gotowe, w budowie)."""
    need=sum(POWER_PLANTS[p['kind']]['amounts'][p.get('level',1)-1] for p in h.plants
             if p['kind'] in POWER_PLANTS and POWER_PLANTS[p['kind']]['fuel']==code and p['health']>=3)
    ready=sum(MINE_RULES[code][3][m.get('level',1)-1] for m in h.mines if m['resource']==code and m['ready'])
    building=sum(MINE_RULES[code][3][m.get('level',1)-1] for m in h.mines if m['resource']==code and not m['ready'])
    return need,ready,building


def fuel(plan,h,key):
    """Paliwo dla elektrowni stojących z jego braku: dodatkowa kopalnia (albo jej technologia) i zakup w handlu;
    bez złóż i z technologią OZE — elektrownia wiatrowa/słoneczna, która paliwa nie potrzebuje."""
    idle_fuels={POWER_PLANTS[p['kind']]['fuel'] for p in h.plants
                if p['kind'] in POWER_PLANTS and POWER_PLANTS[p['kind']]['fuel'] and p['health']>=3 and p.get('ready',True) and not p.get('running',True)}
    idle=h.idle_capacity() if hasattr(h,'idle_capacity') else 0
    renewable=False
    for code in sorted(idle_fuels):
        label=RESOURCE_LABELS.get(code,code)
        need,ready,building=fuel_balance(h,code)
        gap=need-ready-building
        if gap>0 and h.deposit_regions(code):
            rule=MINE_RULES[code]
            tech_ready=research(plan,rule[1],h,plan.points)
            if plan.impossible:return
            per_mine=rule[3][0]
            plan.add(step(f'fuelmine:{code}:{key}','build_mine',f'{rule[0]} — paliwo dla elektrowni (zużycie {need}/dzień, wydobycie {ready}, w budowie {building}; potrzeba ok. {math.ceil(gap/per_mine)} kopalń)',
                          'ready' if tech_ready else 'blocked',{'resource':code,'regions':h.deposit_regions(code)},None if tech_ready else 'Wymagana technologia wydobycia.',
                          cost=MINE_COSTS[code],sector='infrastructure'))
        elif gap>0:
            renewable=True
        elif building>0:
            plan.add(step(f'fuelmine:{code}:{key}','build_mine',f'{MINE_RULES[code][0]} w budowie — paliwo dla elektrowni','building'))
        # zakup w handlu do czasu, aż wydobycie pokryje zużycie (etap nieblokujący — realizuje go handel PAGA2)
        if gap>0 or h.stock.get(code,0)<need:
            plan.add(step(f'buy:{code}','acquire',f'Zakup surowca „{label}” w handlu — paliwo dla elektrowni','external',{'resource':code}))
    if renewable:
        for kind in ('solar','wind'):
            rule=POWER_PLANTS[kind]
            if h.developed(rule['technology']):
                plan.add(step(f'power:{kind}:{key}','build_power',f'{rule["label"]} — energia bez paliwa (brak złóż paliwa dla stojących elektrowni)','ready',
                              {'kind':kind},cost=rule['costs'][0],sector='infrastructure'))
                break
    plan.add(step(f'fuel:{key}','acquire','Paliwo dla nieczynnych elektrowni (zakup w handlu lub wydobycie)','blocked',{'resource':sorted(idle_fuels)[0] if idle_fuels else 'wegiel_kamienny'},
                  f'{idle:.0f} jedn. mocy stoi bez paliwa.'))


FUEL_YEARS=1.0   # 29 Nov 2026: w koszcie elektrowni paliwowej liczony jest koszt paliwa na rok pracy (wartość jednostki wg game.paga2.pricing)


def tech_cost(node,h,_seen=None):
    """Koszt brakujących punktów rozwoju technologii wraz z niezbadanymi technologiami nadrzędnymi (ROI)."""
    _seen=set() if _seen is None else _seen
    rule=TECHNOLOGIES.get(node)
    if rule is None or node in _seen or h.developed(node):return 0.0
    _seen.add(node)
    if getattr(h,'researching',None) and h.researching(node):return 0.0
    required=rule.get('requires') or ([rule['parent']] if rule['parent'] else [])
    return h.missing_points(node)*float(getattr(h,'point_price',POINT_PRICE))+sum(tech_cost(code,h,_seen) for code in required)


def plant_costs(deficit,h):
    """{rodzaj: (koszt pokrycia braku energii, liczba elektrowni)} dla elektrowni możliwych do zbudowania: budowa potrzebnej liczby
    elektrowni + brakujące technologie + paliwo na FUEL_YEARS lat. Elektrownia paliwowa tylko przy własnym złożu albo zapasie paliwa."""
    from game.paga2.pricing import unit_value
    costs={}
    for kind,rule in POWER_PLANTS.items():
        fuel=rule['fuel']
        if fuel and not (h.deposit_regions(fuel) or h.stock.get(fuel,0)>0):continue
        count=max(1,math.ceil(deficit/rule['production'][0]))
        total=count*rule['costs'][0]+tech_cost(rule['technology'],h)
        if fuel:total+=count*rule['amounts'][0]*365*FUEL_YEARS*unit_value(fuel)
        costs[kind]=(total,count)
    return costs


def cheapest_plant(deficit,h):
    """29 Nov 2026: elektrownia o najniższym koszcie pokrycia braku energii (wcześniej: węglowa przy braku > 24 jedn. i złożu węgla,
    w przeciwnym razie słoneczna albo wiatrowa — także gdy kosztowały kilka razy więcej za jednostkę mocy)."""
    costs=plant_costs(deficit,h)
    if not costs:return 'solar' if h.developed('power_solar') else 'wind'
    return min(costs,key=lambda kind:(costs[kind][0],list(POWER_PLANTS).index(kind)))


def energy(plan,needed,h,key):
    """Wystarczająca moc dla nowego odbiorcy; elektrownia bez paliwa (wiatr/słońce), węglowa przy dużym zapotrzebowaniu i złożu węgla."""
    if h.energy_surplus()>=needed:return True
    deficit=needed-h.energy_surplus()
    # 29 Nov 2026: elektrownie w budowie (czas budowy 1 dzień na 1 mld ROI) pokryją część braku — bez budowy kolejnych w tym celu
    pending=sum(POWER_PLANTS[p['kind']]['production'][p['level']-1] for p in getattr(h,'plants',[]) if p['kind'] in POWER_PLANTS and not p.get('ready',True) and p['health']>=3)
    if pending>=deficit:
        plan.add(step(f'power:pending:{key}','build_power',f'Elektrownie w budowie ({pending:.0f} jedn. energii)','building'));return False
    deficit-=pending
    idle=h.idle_capacity() if hasattr(h,'idle_capacity') else 0
    if idle>0:
        # 12 Nov 2026: elektrownie stoją z braku paliwa — kolejne by nie pomogły (pętla budowy). Najpierw paliwo (wydobycie lub zakup).
        # 26 Nov 2026: bilans paliwa zamiast samego „jest kopalnia” — wcześniej jedna kopalnia (np. 5 szt./dzień) przy zużyciu 15 szt./dzień
        # kończyła planowanie, a uran był planowany także bez elektrowni atomowych (zbędna kopalnia / zakupy).
        fuel(plan,h,key)
        return False
    kind=cheapest_plant(deficit,h)
    rule=POWER_PLANTS[kind]
    tech_ready=research(plan,rule['technology'],h,plan.points)
    if kind=='coal':supply(plan,'wegiel_kamienny',h)
    count=math.ceil(deficit/rule['production'][0])
    if kind=='nuclear':supply(plan,'uran',h)
    plan.add(step(f'power:{kind}:{key}','build_power',f'{rule["label"]} (brakuje {deficit:.0f} jedn. energii; potrzeba ok. {count}; najniższy koszt pokrycia)','ready' if tech_ready else 'blocked',
                  {'kind':kind},None if tech_ready else 'Wymagana technologia energetyczna.',cost=rule['costs'][0],sector='infrastructure'))
    return False


def factory(plan,kind,h,*,top=True,level_no=1):
    rule=FACTORIES.get(kind)
    if rule is None:plan.impossible=f'Nie ma fabryki {kind}.';return False
    if not 1<=level_no<=len(rule['levels']):plan.impossible=f'{rule["label"]} nie ma poziomu {level_no}.';return False
    key=factory_goal_key(kind,level_no);label=goal_label(key)
    if h.has_factory(kind,level_no):plan.add(step(key,'build_factory',label,'done'));return True
    if kind=='shipyard' and not h.coastal_regions():plan.impossible='Stocznia wymaga własnego, nieokupowanego regionu nadmorskiego.';return False
    level=rule['levels'][level_no-1]
    techs=all([research(plan,t,h,plan.points) for t in level['technologies']])
    if plan.impossible:return False
    for resource in level['inputs']:supply(plan,resource,h)
    if plan.impossible:return False
    powered=energy(plan,level['energy'],h,key.partition(':')[2])
    ready=techs and powered
    plan.add(step(key,'build_factory',label,'ready' if ready else 'blocked',{'kind':kind,'level':level_no,'coastal':kind=='shipyard'},
                  None if ready else 'Najpierw technologie i energia.',cost=level['cost'],sector=rule.get('budget_sector','infrastructure')))
    return ready


AIRPORT_GOAL='tech:air_transport'


def material_label(code):return RESOURCE_LABELS.get(code) or GOODS.get(code,(code,))[0]


def airport_materials(plan,h):
    """4 Dec 2026: plan „Transport lotniczy” nie kończy się na technologii — dopóki państwo nie ma portu lotniczego (także w budowie),
    obejmuje materiały budowy (game.airports.MATERIALS): kopalnię surowca przy własnym złożu, zakup brakującej ilości w handlu
    (etap nieblokujący, realizuje go handel PAGA2) i oczekiwanie na komplet. Z kompletem — budowa przez adapter lotnisk.
    Wcześniej plan był zamykany po opracowaniu technologii, a adapter lotnisk bez materiałów po cichu nic nie proponował
    (PREPROD 4 Dec 2026: 10 państw z technologią, 0 lotnisk; kamień i żelazo były sprzedawane jako nadwyżka)."""
    if getattr(h,'airports',None) is None or h.airports:return   # brak danych (testy) albo port lotniczy już jest
    from game.airports import MATERIALS
    short={}
    for code,need in MATERIALS.items():
        have=int(h.stock.get(code,0))
        if have>=need:continue
        short[code]=need-have
        if code in MINE_RULES and h.deposit_regions(code) and not h.has_mine(code):mine(plan,code,h,required=False)
        plan.add(step(f'buy:{code}:airport','acquire',f'Zakup surowca „{material_label(code)}” w handlu — materiał na port lotniczy (brakuje {need-have})',
                      'external',{'resource':code,'quantity':need-have,'purpose':'airport'}))
    if short:
        plan.add(step('airport:materials','materials','Materiały na port lotniczy — brakuje: '+', '.join(f'{q} {material_label(c)}' for c,q in short.items()),
                      'blocked',{'materials':short},'Gromadzenie materiałów (wydobycie i zakup w handlu).'))
    else:
        plan.add(step('airport:build','build_airport','Budowa portu lotniczego','blocked',{},
                      'Materiały zgromadzone — budowę zleca adapter lotnisk (energia, środki i opłacalność).'))


def gathering(evaluation,h):
    """4 Dec 2026: gromadzenie materiałów na port lotniczy postępuje, gdy brakujący surowiec wydobywa własna kopalnia (bez tego
    plan liczy przebiegi bez postępu i zostaje porzucony — sam zakup w handlu nie jest gwarantowany)."""
    for s in evaluation.steps:
        if s['kind']=='materials':
            return any(code in MINE_RULES and h.mine_ready(code) for code in s['params'].get('materials',{}))
    return False


PLAN_RESERVE_DAYS=60   # zapas surowców wejściowych fabryk i paliwa elektrowni budowanych w ramach aktywnych planów


def step_needs(item):
    """{surowiec: ilość} potrzebna do realizacji etapu planu (4 Dec 2026, ogólna zasada: nie sprzedaje się surowców potrzebnych planom)."""
    params=item.get('params') or {};kind=item.get('kind')
    if kind=='build_factory' and params.get('kind') in FACTORIES:
        levels=FACTORIES[params['kind']]['levels'];rule=levels[min(len(levels),max(1,int(params.get('level') or 1)))-1]
        cycles=PLAN_RESERVE_DAYS/(30.0 if rule['days']=='month' else float(rule['days']))
        return {code:int(math.ceil(amount*cycles)) for code,amount in rule['inputs'].items()}
    if kind=='build_power' and params.get('kind') in POWER_PLANTS and POWER_PLANTS[params['kind']]['fuel']:
        rule=POWER_PLANTS[params['kind']];return {rule['fuel']:int(rule['amounts'][0]*PLAN_RESERVE_DAYS)}
    if kind in ('materials','build_airport'):
        from game.airports import MATERIALS
        return dict(MATERIALS)
    if kind=='acquire' and params.get('resource') and params.get('purpose')!='airport':
        return {params['resource']:int(params.get('quantity') or 10)}
    return {}


def active_plan_steps(ctx):
    """Etapy aktywnych planów państwa (ostatnie wyliczenie planera) — czytane raz na przebieg."""
    if getattr(ctx,'_plan_steps',None) is None:
        steps=[]
        try:
            from game.paga2.models import table_ready
            with Session(db.engine) as session:
                if table_ready(session,Paga2Plan):
                    for row in session.scalars(select(Paga2Plan).where(Paga2Plan.country_id==ctx.country_id,Paga2Plan.status=='ACTIVE').order_by(Paga2Plan.id)):
                        steps.append((row.id,list(row.steps or [])))
        except Exception:
            steps=[]
        ctx._plan_steps=steps
    return ctx._plan_steps


def plan_reservations(ctx):
    """{surowiec: ilość}, której państwo nie sprzedaje, bo potrzebuje jej do realizacji aktywnych planów (etapy niezakończone):
    wejścia budowanych fabryk i paliwo elektrowni na PLAN_RESERVE_DAYS dni, surowce do zakupu oraz materiały portu lotniczego.
    W obrębie planu — największa potrzeba danego surowca; plany sumują się."""
    total={}
    for _,steps in active_plan_steps(ctx):
        own={}
        for item in steps:
            if item.get('status')=='done':continue
            for code,amount in step_needs(item).items():own[code]=max(own.get(code,0),amount)
        for code,amount in own.items():total[code]=total.get(code,0)+amount
    return total


def planned_quantities(ctx):
    """{surowiec: ilość do kupienia} z etapów „zakup w handlu” aktywnych planów (bez podanej ilości — 10 jednostek)."""
    result={}
    for _,steps in active_plan_steps(ctx):
        for item in steps:
            if item.get('kind')=='acquire' and (item.get('params') or {}).get('resource'):
                code=item['params']['resource'];result[code]=max(result.get(code,0),int(item['params'].get('quantity') or 10))
    return result


def decompose(goal,h):
    plan=Plan();plan.points={'left':h.points}
    kind,_,code=goal.partition(':')
    if kind=='tech':
        research(plan,code,h,plan.points)
        if goal==AIRPORT_GOAL and not plan.impossible:airport_materials(plan,h)
    elif kind=='factory':
        code,level=factory_goal(code)
        factory(plan,code,h,level_no=level)
    elif kind=='mine':mine(plan,code,h)
    elif kind=='power':
        rule=POWER_PLANTS.get(code)
        if rule is None:plan.impossible=f'Nie ma elektrowni {code}.'
        elif h.has_plant(code):plan.add(step(f'power:{code}','build_power',rule['label'],'done'))
        else:
            ready=research(plan,rule['technology'],h,plan.points)
            if rule['fuel']:
                if not h.deposit_regions(rule['fuel']) and not h.stock.get(rule['fuel'],0):plan.impossible=f'Brak paliwa dla elektrowni: {RESOURCE_LABELS.get(rule["fuel"])}.'
                else:supply(plan,rule['fuel'],h)
            plan.add(step(f'power:{code}','build_power',rule['label'],'ready' if ready else 'blocked',{'kind':code},cost=rule['costs'][0],sector='infrastructure'))
    elif kind=='energy':
        # 30 Nov 2026 (ZEUS-GAME-0001 / WYM0008): nadwyżka energii co najmniej `code` jednostek dziennie (nowy odbiorca: kolej, lotnisko)
        if energy(plan,float(code),h,'grid'):plan.add(step('energy:grid','energy','Wystarczająca produkcja energii','done'))
    else:plan.impossible=f'Nieznany rodzaj celu: {goal}.'
    return plan


def energy_first(ctx,needed,label):
    """30 Nov 2026 (ZEUS-GAME-0001 / WYM0008): przed budową odbiorcy energii (linia kolejowa, lotnisko) PAGA2 sprawdza nadwyżkę
    energii (produkcja − zapotrzebowanie, w tym kolej i lotniska). Przy braku zwraca (False, [opcja rozpoczęcia planu rozbudowy
    energetyki]) — budowa czeka, a elektrownie powstają w pierwszej kolejności. Gdy plan energetyki już trwa — (False, [])."""
    h=_holdings(ctx)
    if h.energy_surplus()>=needed:return True,[]
    with Session(db.engine) as session:
        if session.scalar(select(Paga2Plan.id).where(Paga2Plan.country_id==ctx.country_id,Paga2Plan.status=='ACTIVE',Paga2Plan.goal.like('energy:%')).limit(1)) is not None:
            return False,[]
    goal=f'energy:{max(1,math.ceil(needed))}'
    evaluation=decompose(goal,h)
    if evaluation.impossible or evaluation.done():return False,[]
    cost=sum(s['cost'] for s in evaluation.steps if s['status'] in ('ready','blocked'))
    return False,[Option(key=f'plan:new:{goal}',domain='planning',action='PLAN_START',label='Nowy plan: '+goal_label(goal),
                         effects={'infrastructure':1.0},traits=goal_traits(goal),categories=goal_categories(goal),base=4.0,
                         notes=[f'Najpierw energia: {label} zwiększy dzienne zużycie o {needed:.1f} jedn., a nadwyżka wynosi {h.energy_surplus():.1f}.',
                                f'Szacowany koszt etapów: {cost/1e9:.1f} MLD ROI.']+[s['label'] for s in evaluation.steps][:6],
                         payload={'goal':goal,'priority':None,'steps':evaluation.steps,'group':'plan:new'})]


# ---------------- adapter silnika ----------------

def _holdings(ctx):
    if getattr(ctx,'_holdings',None) is None:
        from game.paga2.holdings import Holdings
        with Session(db.engine) as session:ctx._holdings=Holdings(session,ctx.country_id,ctx.now)
    return ctx._holdings


def _km(ctx):
    if getattr(ctx,'_km',None) is None:
        from game.military_models import MapCalibration
        with Session(db.engine) as session:
            scale=session.get(MapCalibration,1);ctx._km=scale.km_per_unit if scale else None
    return ctx._km


def point_price(ctx):
    """29 Nov 2026: cena punktu rozwoju państwa z ekranu badań (PKB na początek kwartału; game.research_pricing),
    bez odczytu — cena referencyjna POINT_PRICE."""
    if getattr(ctx,'_point_price',None) is None:
        try:data=(ctx.screen('research') or {}).get('data') or {}
        except Exception:data={}
        try:ctx._point_price=int(data.get('pointPrice') or POINT_PRICE)
        except (TypeError,ValueError):ctx._point_price=POINT_PRICE
    return ctx._point_price


def max_plans(ctx):return 1+int(ctx.traits.get('ambition',50)//50)


def step_option(ctx,plan_row,item,weight_key):
    params=item['params'];kind=item['kind']
    option=Option(key=f'plan:{plan_row.id}:{item["key"]}',domain='planning' if kind in ('buy_points','invest') else 'economy',action=kind.upper(),
                  label=f'{goal_label(plan_row.goal)} — {item["label"]}',effects={weight_key:1.0} if weight_key else {},traits=goal_traits(plan_row.goal),
                  categories=goal_categories(plan_row.goal),cost=float(item['cost'] or 0),sector=item['sector'],base=6.0,
                  notes=[f'Etap planu #{plan_row.id}: {goal_label(plan_row.goal)}.'],payload={'plan_id':plan_row.id,'step':item,'group':f'plan:{plan_row.id}'})
    if kind=='buy_points':
        price=point_price(ctx);option.payload['point_price']=price
        # Zakup w granicach rozwagi finansowej: tylu punktów, ile pozwala limit jednej akcji w sektorze badań.
        affordable=int(.6*ctx.limits['per_action']*ctx.sector_start('research')//price)
        # 13 Nov 2026: co najmniej 1 punkt, jeśli sektor badań ma na niego środki — mały budżet nie blokuje rozwoju na zawsze
        if affordable<1 and ctx.sector_start('research')>=price:affordable=1
        count=min(params['count'],affordable)
        if count<1:option.cost=float(price);option.notes.append('Budżet badań nie wystarcza nawet na 1 punkt w granicach rozwagi.')
        else:
            option.cost=float(count*price);option.payload['count']=count
            if count==1 and int(.6*ctx.limits['per_action']*ctx.sector_start('research')//price)<1:option.payload['minimal_purchase']=True
        if count<params['count']:option.notes.append(f'Zakup częściowy: {count} z {params["count"]} pkt (limit wydatku jednej akcji).')
    return option


def propose(ctx):
    h=_holdings(ctx);options=[]
    try:h.point_price=point_price(ctx)   # koszt etapów „zakup punktów” po cenie państwa
    except AttributeError:pass
    from game.paga2.catalog import priority_weights
    weights=priority_weights(ctx.priorities)
    # 4 Dec 2026: brak drogi dostawy liczony przed otwarciem sesji planów (osobna sesja odczytu — game.paga2.trade.isolated)
    from game.paga2.trade import isolated
    no_trade_route=bool(isolated(ctx))
    with Session(db.engine) as session,session.begin():
        plans=[row for row in session.scalars(select(Paga2Plan).where(Paga2Plan.country_id==ctx.country_id,Paga2Plan.status=='ACTIVE').order_by(Paga2Plan.id).with_for_update())
               if row.goal.partition(':')[0] in PLANNER_KINDS]
        now=utc_now()
        from game.paga2.models import Paga2Control
        control=session.get(Paga2Control,1)
        limit=abandon_after(control.interval_minutes if control is not None else None)
        for row in plans:
            if row.priority and row.priority not in ctx.priorities:
                row.status='ABANDONED';row.reason='Priorytet, któremu służył plan, nie należy już do priorytetów państwa.';row.finished_at=now;continue
            evaluation=decompose(row.goal,h)
            row.steps=evaluation.steps;row.updated_at=now
            if evaluation.impossible:row.status='IMPOSSIBLE';row.reason=evaluation.impossible;row.finished_at=now;continue
            if evaluation.done():row.status='DONE';row.reason='Cel osiągnięty.';row.finished_at=now;continue
            item=evaluation.next()
            if researching(evaluation) or gathering(evaluation,h):row.idle_cycles=0   # 29 Nov 2026: trwa rozwój technologii — plan postępuje; 4 Dec 2026: wydobycie materiałów
            else:row.idle_cycles+=1  # zerowane po wykonaniu etapu (execute)
            if item is None:
                row.reason='Oczekiwanie: '+'; '.join(s['reason'] or s['label'] for s in evaluation.steps if s['status']=='blocked')[:500]
            else:options.append(step_option(ctx,row,item,row.priority))
            if row.idle_cycles>limit:row.status='ABANDONED';row.reason=f'Brak postępu przez {row.idle_cycles - 1} przebiegów (ok. {ABANDON_AFTER_DAYS} dni gry).';row.finished_at=now
        active=[row for row in plans if row.status=='ACTIVE']
        goals={row.goal for row in active}
        if len(active)<max_plans(ctx):
            # 29 Nov 2026: cel zamknięty (DONE / IMPOSSIBLE) nie jest wykluczany na zawsze — każdy kandydat jest oceniany z bieżącego
            # stanu państwa. Fabryka zniszczona w wojnie wraca do kolejki celów (nie jest już „osiągnięta”), a cel niemożliwy z powodu
            # chwilowej okupacji złóż lub wybrzeża wraca po ich odzyskaniu. Cele nadal osiągnięte lub niemożliwe są pomijane przed
            # wyborem sześciu najlepszych, więc nie zajmują miejsc w kolejce.
            candidates={}
            for priority,weight in weights.items():
                for rank,goal in enumerate(PRIORITY_GOALS.get(priority,[])):
                    if goal in goals:continue
                    candidates.setdefault(goal,{'effects':{},'priority':priority})
                    candidates[goal]['effects'][priority]=max(candidates[goal]['effects'].get(priority,0),1.0-.15*rank)
            # 29 Nov 2026: odbudowa fabryk — zniszczonych (zdrowie 0) albo osiągniętych wcześniej celów, których fabryki już nie ma
            # (likwidacja po zniszczeniu). Cel dostaje priorytet zakończonego planu (gdy nadal jest priorytetem państwa) i premię w kolejce.
            rebuild={factory_goal_key(kind,level):None for kind,level in (h.destroyed_factories() if hasattr(h,'destroyed_factories') else ())}
            for goal,priority in session.execute(select(Paga2Plan.goal,Paga2Plan.priority).where(Paga2Plan.country_id==ctx.country_id,Paga2Plan.status=='DONE',
                                                                                                 Paga2Plan.goal.like('factory:%')).order_by(Paga2Plan.id)):
                rebuild[goal]=priority if priority in weights else rebuild.get(goal)
            for goal,priority in rebuild.items():
                kind,level=factory_goal(goal.partition(':')[2])
                if goal in goals or kind not in FACTORIES or h.has_factory(kind,level):continue
                priority=priority or (candidates.get(goal) or {}).get('priority') or next(iter(weights),None)
                if priority is None:continue
                entry=candidates.setdefault(goal,{'effects':{},'priority':priority})
                entry['effects'][priority]=max(entry['effects'].get(priority,0),1.0);entry['rebuild']=True
            # 4 Dec 2026: państwo bez żadnej drogi dostawy (brak kolei do sąsiada, portu, lotniska) nie może handlować — technologie
            # transportu są kandydatami niezależnie od priorytetów i dostają premię ISOLATION_BONUS
            cut_off=no_trade_route and bool(weights)
            if cut_off:
                for goal in TRANSPORT_GOALS:
                    if goal in goals:continue
                    entry=candidates.setdefault(goal,{'effects':{},'priority':next(iter(weights))})
                    entry['effects'][entry['priority']]=max(entry['effects'].get(entry['priority'],0),1.0);entry['isolated']=True
            # 22 Nov 2026: skłonność do handlu podnosi technologie transportu (kolej, lotnictwo) w kolejce celów
            trade_bonus=TRANSPORT_TRADE_BONUS*(ctx.traits.get('trade_propensity',50)-50)/50+(ISOLATION_BONUS if cut_off else 0)
            rank=lambda item:(sum(weights[p]*v for p,v in item[1]['effects'].items())+(trade_bonus if item[0] in TRANSPORT_GOALS else 0)
                              +(REBUILD_BONUS if item[1].get('rebuild') else 0))
            evaluated=[]
            for goal,info in sorted(candidates.items(),key=lambda item:-rank(item)):
                evaluation=decompose(goal,h)
                if evaluation.impossible or evaluation.done():continue
                evaluated.append((goal,info,evaluation))
                if len(evaluated)==6:break
            for goal,info,evaluation in evaluated:
                cost=sum(s['cost'] for s in evaluation.steps if s['status'] in ('ready','blocked'))
                options.append(Option(key=f'plan:new:{goal}',domain='planning',action='PLAN_START',label=('Odbudowa: ' if info.get('rebuild') else 'Nowy plan: ')+goal_label(goal),
                                      effects=info['effects'],traits=goal_traits(goal),categories=goal_categories(goal),
                                      base=-2.0-min(6.0,cost/3e10),  # rozpoczęcie zobowiązuje do kosztów kolejnych etapów
                                      notes=[f'Etapy: {len(evaluation.steps)}; szacowany koszt pozostałych etapów: {cost/1e9:.1f} MLD ROI.']+[s['label'] for s in evaluation.steps][:8],
                                      payload={'goal':goal,'priority':info['priority'],'steps':evaluation.steps,'group':'plan:new'}))
    # 13 Nov 2026: plan rozwoju zawsze aktywny — bez aktywnego planu rozpoczęcie najlepszego jest decyzją wymaganą,
    # a jeden etap najstarszego aktywnego planu na przebieg wykonuje się poza limitem działań (rozwój nie przegrywa z obroną).
    starts=[o for o in options if o.action=='PLAN_START']
    if starts and not active:
        for option in starts:option.payload['required']=True
    steps=[o for o in options if o.action!='PLAN_START']
    if steps:steps[0].payload['required']=True
    return options


def check(ctx,option):
    if option.action=='PLAN_START':return None
    item=option.payload['step']
    if item['kind'] in ('build_factory','build_mine','build_power'):
        h=_holdings(ctx);km=_km(ctx)
        regions=item['params'].get('regions')
        from game.paga2.location import site,MIN_DISTANCE_KM
        region,point=site(h,km,seed=option.key,regions=regions,coastal=bool(item['params'].get('coastal')))
        if region is None:return point
        option.payload['site']={'region_id':region,'x':point[0],'y':point[1]}
        option.notes.append(f'Lokalizacja: region {region} (zwykle min. {MIN_DISTANCE_KM:.0f} km od innych własnych obiektów).')
    if item['kind']=='buy_points' and 'count' not in option.payload:return 'Za mało środków w budżecie badań na zakup punktów w granicach rozwagi.'
    return None


def execute(ctx,option):
    if option.action=='PLAN_START':
        with Session(db.engine) as session,session.begin():
            row=Paga2Plan(country_id=ctx.country_id,goal=option.payload['goal'],priority=option.payload['priority'],status='ACTIVE',
                          steps=option.payload['steps'],reason='Rozpoczęty.',game_created_at=ctx.now)
            session.add(row);session.flush();plan_id=row.id
        return {'status':200,'plan_id':plan_id}
    item=option.payload['step'];params=item['params'];kind=item['kind']
    request_id=str(uuid5(NAMESPACE_URL,f'paga2:{ctx.request_key}:{option.key}'))
    if kind=='buy_points':
        status,data=ctx.call('/game/badania/zmien',json={'action':'buy','count':option.payload['count'],'expected_point_price':option.payload.get('point_price',POINT_PRICE),'request_id':request_id})
    elif kind=='invest':
        status,data=ctx.call('/game/badania/zmien',json={'action':'invest','node':params['node'],'count':params['count'],'request_id':request_id})
    elif kind=='build_mine':
        site=option.payload['site']
        status,data=ctx.call('/game/handel/wydobycie/buduj',json={'resource':params['resource'],'level':1,'request_id':request_id,**site})
    elif kind in ('build_factory','build_power'):
        site=option.payload['site']
        status,data=ctx.call('/game/infrastruktura/obiekty/zmien',json={'action':'build','category':'factory' if kind=='build_factory' else 'power','kind':params['kind'],'level':int(params.get('level') or 1) if kind=='build_factory' else 1,'request_id':request_id,**site})
    else:return {'status':400,'error':'Nieobsługiwany etap planu.'}
    data=data if isinstance(data,dict) else {}
    if status<400:
        ctx._holdings=None  # stan się zmienił
        with Session(db.engine) as session,session.begin():
            row=session.get(Paga2Plan,option.payload['plan_id'],with_for_update=True)
            if row is not None:row.idle_cycles=0;row.updated_at=utc_now();row.reason=f'Wykonano etap: {item["label"]}.'
    return {'status':status,'error':data.get('error'),'site':option.payload.get('site')}


ADAPTER=register(Adapter(name='planner',modes=('CYCLIC',),propose=propose,execute=execute,check=check))
