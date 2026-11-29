"""Desant wojsk z okrętu wojennego (administrator, 28 Nov 2026).

- technologia „Desant wojsk” (naval_landing, 300 pkt, 30 dni Entendy — do 29 Nov 2026: 7 dni; od bąbla „Okręt”) — gracze i PAGA2;
- okręty wojenne mają poziomy 1–3 (prędkość, ładowność, czas na morzu); ulepszenie z budżetu sił zbrojnych
  (poziom 2: 5 mld ROI, poziom 3: 15 mld ROI), tylko okręt stojący w bazie;
- desant: wybrany okręt z bazy morskiej zabiera żołnierzy z tej bazy oraz czołgi i wozy opancerzone z wolnych zasobów
  państwa (nie z innych baz) i płynie do wybrzeża najbliższego celowi; wojska schodzą na ląd i — gdy cel nie leży na
  wybrzeżu — idą dalej drogą lądową (game.land_routes) jak zwykła armia (bitwa, okupacja: game.land_war);
- cel: miasto albo baza w państwie, z którym trwa wojna, lub obiekt sojusznika okupowany przez przeciwnika (wyzwolenie);
  baza przeciwnika musi być znana z wywiadu; bez wymogu wspólnej granicy;
- żołnierze na pokładzie przechodzą z wojsk morskich do lądowych (armia LandArmy w stanie EMBARKED do zejścia na ląd);
  zatopienie okrętu z desantem oznacza utratę ładunku;
- okręt wojenny może przebywać na morzu 1/2/3 miesiące Entendy (wg poziomu); potem sam wraca do bazy macierzystej (bez
  możliwości zmiany kursu), a gdy w niej nie ma miejsca — do najbliższej bazy z wolnym miejscem; bez takiej bazy tonie.
"""
from calendar import monthrange
from decimal import Decimal
from math import hypot
from datetime import timedelta
from sqlalchemy import select, func
from sqlalchemy.orm import lazyload
from game.finance_service import FinanceError
from game.military_models import MilitaryBase, MilitaryVessel, MilitaryExpense
from game.land_war_models import LandArmy

TECHNOLOGY = 'naval_landing'
LEVELS = {
    1: {'speed': 100, 'soldiers': 1000, 'tanks': 2, 'armored': 2, 'months': 1, 'cost': Decimal(0)},
    2: {'speed': 150, 'soldiers': 3000, 'tanks': 5, 'armored': 5, 'months': 2, 'cost': Decimal(5_000_000_000)},
    3: {'speed': 200, 'soldiers': 5000, 'tanks': 10, 'armored': 10, 'months': 3, 'cost': Decimal(15_000_000_000)},
}
CARGO = ('soldiers', 'tanks', 'armored')
CARGO_LABELS = {'soldiers': 'żołnierzy', 'tanks': 'czołgów', 'armored': 'wozów opancerzonych'}
LANDING_CANDIDATES = 12      # punktów wybrzeża sprawdzanych pod kątem drogi lądowej do celu
LANDING_SPACING_KM = 8       # kandydaci bliżej siebie są traktowani jak jeden punkt
NO_LANDING = ('Brak miejsca desantu: żaden pobliski odcinek wybrzeża nie ma drogi lądowej do celu przez terytoria stron wojny. '
              'Wybierz cel bliżej morza.')


def level_of(vessel):
    return int(vessel.level or 1) if vessel.kind == 'warships' else 1


def rule(vessel):
    return LEVELS[max(1, min(3, level_of(vessel)))]


def vessel_speed(vessel):
    from game.military_navy import VESSEL_SPEED
    return rule(vessel)['speed'] if vessel.kind == 'warships' else VESSEL_SPEED


def add_months(moment, months):
    index = moment.month - 1 + months
    year, month = moment.year + index // 12, index % 12 + 1
    return moment.replace(year=year, month=month, day=min(moment.day, monthrange(year, month)[1]))


def sea_deadline(vessel, moment):
    return add_months(moment, rule(vessel)['months'])


def has_technology(session, country_id):
    from game.industry_service import researched
    return researched(session, country_id, TECHNOLOGY)


def require_technology(session, country_id):
    if not has_technology(session, country_id):
        raise FinanceError('Najpierw opracuj technologię „Desant wojsk” (Badania i rozwój).')


def notify(session, country_id, text):
    from game.land_war import notify as land_notify
    land_notify(session, country_id, text)


def vessel_name(vessel):
    return vessel.name or f'Okręt wojenny #{vessel.id}'


# ---------------- flota bazy ----------------

def ensure_fleet(session, base):
    """Okręty wojenne bazy jako osobne rekordy (poziom, nazwa). Garnizon liczy okręty w porcie i na morzu; rekordy
    zadokowane są dopasowywane do liczby okrętów w porcie (brakujące tworzone, nadmiarowe — najniższego poziomu — pomijane)."""
    from game.military_navy import busy_vessels
    if base.kind != 'naval':
        return []
    need = max(0, int((base.garrison or {}).get('warships') or 0) - busy_vessels(session, base.id, 'warships'))
    docked = list(session.scalars(select(MilitaryVessel).where(MilitaryVessel.base_id == base.id, MilitaryVessel.kind == 'warships',
                                                                MilitaryVessel.status == 'docked', MilitaryVessel.health > 0)
                                  .order_by(MilitaryVessel.level.desc(), MilitaryVessel.id).with_for_update()))
    docked = docked[:need]   # nadmiarowe rekordy (np. po wycofaniu okrętów z garnizonu) zostają pominięte, nie usuwane
    from game.finance_service import game_now
    point = [base.map_x or 0.0, base.map_y or 0.0]
    moment = game_now()
    while len(docked) < need:
        vessel = MilitaryVessel(panstwo_id=base.panstwo_id, base_id=base.id, kind='warships', status='docked', level=1, health=100,
                                source_x=point[0], source_y=point[1], target_x=point[0], target_y=point[1], region_id=base.region_id,
                                starts_at=moment, arrives_at=moment)
        session.add(vessel)
        docked.append(vessel)
    session.flush()
    return docked


def vessel_info(vessel, cargo=None):
    r = rule(vessel)
    return {'id': vessel.id, 'name': vessel_name(vessel), 'level': level_of(vessel), 'speed': r['speed'], 'health': vessel.health,
            'capacity': {unit: r[unit] for unit in CARGO}, 'cargo': cargo or {unit: 0 for unit in CARGO}, 'seaMonths': r['months'],
            'upgradeCost': str(LEVELS[level_of(vessel) + 1]['cost']) if level_of(vessel) < 3 else None}


def free_equipment(session, country_id):
    """Czołgi i wozy opancerzone z wolnych zasobów państwa (poza garnizonami baz i armiami)."""
    from game.governance import army_for_country
    from game.military_service import active_counts, owned, RESOURCES
    bases = list(session.scalars(select(MilitaryBase).where(MilitaryBase.panstwo_id == country_id)))
    active = active_counts(bases, session, country_id)
    army = army_for_country(session, country_id)
    return {unit: max(0, owned(session, army, country_id, RESOURCES[unit][1]) - active.get(RESOURCES[unit][1], 0)) for unit in ('tanks', 'armored')}


# ---------------- cele i miejsce lądowania ----------------

def landing_targets(session, own):
    """Miasta i bazy, które mogą być celem desantu: każdego obcego państwa (28 Nov 2026 — atak bez wojny wypowiada ją
    automatycznie; `atWar` mówi, czy wojna już trwa), baza — znana z wywiadu, chyba że to wyzwolenie lub odbicie."""
    from models import Miasto, Panstwo
    from game.governance import controllers
    from game.land_war_models import Occupation
    from game.military_service import enemies, BASES
    from game.trade_diplomacy import allied_country_ids
    from game.military_geography import city_point
    from game.intelligence_service import known_ids
    from game.governance import controlled_ids
    hostile = set(enemies(session, own))
    ours = set(controlled_ids(session, own)) | {own}
    friends = set(allied_country_ids(session, own)) | {own}
    mapping = controllers(session)
    names = dict(session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa)).all())
    occupied = {(kind, base or city): occupier for kind, base, city, occupier in session.execute(
        select(Occupation.kind, Occupation.base_id, Occupation.city_id, Occupation.occupier_id).where(
            Occupation.status == 'ACTIVE', Occupation.kind.in_(['base', 'city'])))}
    result = []
    for city_id, name, country in session.execute(select(Miasto.miasto_id, Miasto.miasto_nazwa, Miasto.panstwo_id).where(Miasto.czy_na_mapie == 'TAK')):
        owner = mapping.get(country)
        holder = occupied.get(('city', city_id), owner)
        if holder is None or holder in ours:
            continue
        point = city_point(city_id)
        if not point:
            continue
        result.append({'kind': 'city', 'id': city_id, 'name': name, 'countryId': holder, 'country': names.get(holder, ''),
                       'ownerId': owner, 'atWar': holder in hostile, 'point': [float(point[0]), float(point[1])]})
    known = known_ids(session, own, 'bases')
    for base in session.scalars(select(MilitaryBase).where(MilitaryBase.kind.in_(['land', 'naval', 'air']), MilitaryBase.health > 0,
                                                           MilitaryBase.map_x.is_not(None))):
        owner = mapping.get(base.panstwo_id)
        holder = occupied.get(('base', base.id), owner)
        if holder is None or holder in ours:
            continue
        liberation = holder != owner and owner in friends
        if not liberation and base.id not in known:
            continue
        result.append({'kind': 'base', 'id': base.id, 'name': base.name or f'{BASES[base.kind][0]} #{base.id}', 'countryId': holder,
                       'country': names.get(holder, ''), 'ownerId': owner, 'atWar': holder in hostile, 'point': [base.map_x, base.map_y]})
    return sorted(result, key=lambda item: (not item['atWar'], item['country'], item['kind'], item['name']))   # najpierw państwa, z którymi trwa wojna


def landing_site(session, own, holder, owner, target_point):
    """(punkt wybrzeża, punkt na morzu przy wybrzeżu, droga lądowa do celu) — najbliższe celowi wybrzeże terytorium
    strony wojny (albo ziemi niczyjej), z którego armia dojdzie do celu."""
    from game.land_routes import participants, holders, route
    from game.military_geography import MAP_PATH, _coastlines
    from game.military_flights import calibration
    from game.sea_routes import _navy_router
    km = calibration(session).km_per_unit
    sides = participants(session, own, holder, owner)
    held = holders(session)
    points = []
    for region, segments in _coastlines(MAP_PATH.stat().st_mtime_ns).items():
        keeper = held.get(region)
        if keeper is not None and keeper not in sides:
            continue
        for a, b in segments:
            middle = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]
            points.append((hypot(middle[0] - target_point[0], middle[1] - target_point[1]), middle))
    points.sort(key=lambda item: item[0])
    chosen = []
    for _, point in points:
        if all(hypot(point[0] - p[0], point[1] - p[1]) * km >= LANDING_SPACING_KM for p in chosen):
            chosen.append(point)
        if len(chosen) >= LANDING_CANDIDATES:
            break
    router = _navy_router(MAP_PATH.stat().st_mtime_ns, km)
    for point in chosen:
        path = route(session, point, target_point, sides, km)
        if path is not None:
            return point, router.offshore(point), [[float(p[0]), float(p[1])] for p in path]
    raise FinanceError(NO_LANDING)


# ---------------- desant ----------------

def _units(data):
    from game.land_war import natural
    units = {unit: natural(data.get(unit, 0), CARGO_LABELS[unit]) for unit in CARGO}
    if not any(units.values()):
        raise FinanceError('Załaduj na okręt żołnierzy lub sprzęt.')
    return units


def launch(session, own, user_id, data, now):
    """Desant: okręt z bazy morskiej z wojskami płynie do wybrzeża przy celu. Zwraca id armii (status EMBARKED)."""
    from game.land_war import (request_key, natural, target_state, active_occupation, lock_countries, invasion_cost,
                               require_usable_base, march_route, route_km, speed)
    from game.military_service import enemies, military_budget, reconcile_maintenance
    from game.trade_diplomacy import allied_country_ids
    from game.governance import army_for_country
    from game.military_navy import navigation_route
    from game.sea_routes import path_length
    from game.military_flights import calibration
    key = request_key(data.get('request_id'))
    existing = session.scalar(select(LandArmy).where(LandArmy.panstwo_id == own, LandArmy.request_id == key))
    if existing is not None:
        return existing.id
    require_technology(session, own)
    kind = data.get('target_kind')
    if kind not in ('base', 'city'):
        raise FinanceError('Celem desantu może być miasto albo baza wojskowa.')
    units = _units(data)
    target, holder, owner, region_id, name, point = target_state(session, kind, natural(data.get('target_id'), 'Cel', 1))
    if holder == own:
        raise FinanceError('Ten obiekt jest już pod kontrolą naszego państwa.')
    liberation = owner != holder and (owner == own or owner in set(allied_country_ids(session, own)))
    if holder not in enemies(session, own):
        # 28 Nov 2026: desant bez wojny automatycznie wypowiada wojnę państwu, które trzyma cel (zgoda gracza: declare_war)
        from game.diplomacy_service import war_for_attack
        war_for_attack(session, own, holder, data, enemies(session, own), now, user_id)
    if kind == 'base' and not liberation:
        from game.intelligence_service import known_ids
        if target.id not in known_ids(session, own, 'bases'):
            raise FinanceError('Lokalizacja tej bazy nie jest znana — najpierw zdobądź ją wywiadem.')
    lock_countries(session, own, holder, owner)
    base = session.scalar(select(MilitaryBase).where(MilitaryBase.id == natural(data.get('base_id'), 'Baza morska', 1),
                                                     MilitaryBase.panstwo_id == own).with_for_update())
    if base is None or base.kind != 'naval' or base.health <= 0 or base.map_x is None:
        raise FinanceError('Wybierz własną, sprawną bazę morską umieszczoną na mapie.')
    require_usable_base(session, base.id)
    fleet = ensure_fleet(session, base)
    vessel = next((v for v in fleet if v.id == natural(data.get('vessel_id'), 'Okręt', 1)), None)
    if vessel is None:
        raise FinanceError('Wybrany okręt nie stoi w tej bazie.')
    capacity = rule(vessel)
    for unit in CARGO:
        if units[unit] > capacity[unit]:
            raise FinanceError(f'Okręt poziomu {level_of(vessel)} zabierze najwyżej {capacity[unit]} {CARGO_LABELS[unit]}.')
    if units['soldiers'] > int((base.garrison or {}).get('soldiers') or 0):
        raise FinanceError(f'W bazie brakuje żołnierzy: dostępne {int((base.garrison or {}).get("soldiers") or 0)}.')
    free = free_equipment(session, own)
    for unit in ('tanks', 'armored'):
        if units[unit] > free[unit]:
            raise FinanceError(f'Za mało wolnych {CARGO_LABELS[unit]} w zasobach państwa: dostępne {free[unit]}.')
    coast, sea, _ = landing_site(session, own, holder, owner, point)
    path = march_route(session, own, holder, owner, coast, point) or [coast, list(point)]
    cost = invasion_cost(session, own, units)
    budget, _, available = military_budget(session, own)
    if budget is None:
        raise FinanceError('Brak zatwierdzonego budżetu na bieżący okres budżetowy.')
    if available < cost:
        raise FinanceError('Za mało środków w budżecie sił zbrojnych na koszt desantu.')
    sea_route = navigation_route(session, [base.map_x, base.map_y], sea)
    km = calibration(session).km_per_unit
    arrival = now + timedelta(seconds=max(1, path_length(sea_route) * km / vessel_speed(vessel) * 3600))
    # Żołnierze schodzą z garnizonu bazy morskiej i przechodzą do wojsk lądowych (armia desantu).
    base.garrison = {**(base.garrison or {}), 'soldiers': int(base.garrison.get('soldiers') or 0) - units['soldiers']}
    army_row = army_for_country(session, own, lock=True)
    if army_row is not None and units['soldiers']:
        army_row.wojska_morskie_ilosc = max(0, int(army_row.wojska_morskie_ilosc or 0) - units['soldiers'])
        army_row.wojska_ladowe_ilosc = int(army_row.wojska_ladowe_ilosc or 0) + units['soldiers']
    vessel.status = 'sailing'
    vessel.source_x, vessel.source_y = sea_route[0]
    vessel.target_x, vessel.target_y = sea_route[-1]
    vessel.starts_at, vessel.arrives_at = now, arrival
    vessel.region_id, vessel.return_base_id, vessel.forced_return = base.region_id, None, False
    vessel.sea_until = sea_deadline(vessel, now)
    vessel.landing_x, vessel.landing_y = coast
    hours = route_km(session, path) / speed(units)
    army = LandArmy(panstwo_id=own, user_id=user_id, request_id=key, role='invasion', status='EMBARKED', source_base_id=None, **units,
                    target_kind=kind, target_base_id=target.id if kind == 'base' else None, target_city_id=target.miasto_id if kind == 'city' else None,
                    target_country_id=holder, target_region_id=region_id, target_name=name[:255], source_x=coast[0], source_y=coast[1],
                    target_x=point[0], target_y=point[1], route=path, distance_km=route_km(session, path), speed_kmh=speed(units),
                    starts_at=arrival, border_at=None, arrives_at=arrival + timedelta(hours=hours), cost=cost, budget_id=budget.id, vessel_id=vessel.id)
    session.add(army)
    session.flush()
    reconcile_maintenance(session, own)
    return army.id


def disembark(session, vessel, moment):
    """Okręt z desantem dotarł do wybrzeża: wojska schodzą na ląd i idą drogą lądową do celu (bitwa jak przy inwazji)."""
    from game.land_war import target_state, march_route, route_km, speed, border_fraction, army_units, units_text
    army = session.scalar(select(LandArmy).where(LandArmy.vessel_id == vessel.id, LandArmy.status == 'EMBARKED').with_for_update())
    vessel.landing_x = vessel.landing_y = None
    if army is None:
        return None
    coast = [army.source_x, army.source_y]
    try:
        target, holder, owner, *_rest, point = target_state(session, army.target_kind, army.target_base_id if army.target_kind == 'base' else army.target_city_id)
    except FinanceError:
        holder = None
    path = march_route(session, army.panstwo_id, holder, owner, coast, point) if holder not in (None, army.panstwo_id) else None
    if path is None:
        army.status, army.resolved_at = 'WITHDRAWN', moment
        army.battle = {'result': 'TARGET_GONE', 'reason': 'Po zejściu na ląd cel był nieosiągalny albo już pod naszą kontrolą.'}
        for unit in CARGO:
            setattr(army, unit, 0)
        notify(session, army.panstwo_id, f'Desant ({army.target_name}): po zejściu na ląd cel był nieosiągalny albo już pod naszą kontrolą. '
                                         'Wojska wróciły do wolnych zasobów państwa.')
        return army
    path = [[float(p[0]), float(p[1])] for p in path]
    units = army_units(army)
    hours = route_km(session, path) / speed(units)
    arrives = moment + timedelta(hours=hours)
    army.status, army.route, army.target_country_id = 'MARCHING', path, holder
    army.distance_km, army.speed_kmh, army.starts_at, army.arrives_at = route_km(session, path), speed(units), moment, arrives
    army.border_at = moment + (arrives - moment) * border_fraction(session, holder, path)
    army.border_notified = False
    notify(session, army.panstwo_id, f'Desant: {vessel_name(vessel)} dotarł do wybrzeża. Wojska ({units_text(units)}) zeszły na ląd i idą do celu: {army.target_name}.')
    return army


def sink_cargo(session, vessel, moment):
    """Okręt z desantem zatonął: zaokrętowane wojska i sprzęt przepadają."""
    from game.land_war import change_totals, army_units, units_text
    army = session.scalar(select(LandArmy).where(LandArmy.vessel_id == vessel.id, LandArmy.status == 'EMBARKED').with_for_update())
    if army is None:
        return None
    lost = army_units(army)
    change_totals(session, army.panstwo_id, lost)
    for unit in CARGO:
        setattr(army, unit, 0)
    army.status, army.resolved_at, army.battle = 'DESTROYED', moment, {'result': 'SUNK', 'lost': lost}
    notify(session, army.panstwo_id, f'{vessel_name(vessel)} zatonął z desantem na pokładzie. Utracono: {units_text(lost)}.')
    return army


def unload(session, vessel, base, moment):
    """28 Nov 2026: okręt odwołany z desantem na pokładzie zawinął do bazy — żołnierze wracają do garnizonu tej bazy (znów jako
    wojska morskie, do pojemności bazy; nadmiar — do wolnych zasobów), czołgi i wozy opancerzone do wolnych zasobów państwa."""
    from game.land_war import army_units, units_text
    from game.military_service import capacities
    from game.governance import army_for_country
    army = session.scalar(select(LandArmy).where(LandArmy.vessel_id == vessel.id, LandArmy.status == 'EMBARKED').with_for_update())
    if army is None:
        return None
    units = army_units(army)
    back = 0
    if base is not None and base.kind == 'naval' and base.panstwo_id == army.panstwo_id:
        room = max(0, capacities(base).get('soldiers', 0) - int((base.garrison or {}).get('soldiers') or 0))
        back = min(units['soldiers'], room)
        if back:
            base.garrison = {**(base.garrison or {}), 'soldiers': int(base.garrison.get('soldiers') or 0) + back}
            row = army_for_country(session, army.panstwo_id, lock=True)
            if row is not None:
                row.wojska_ladowe_ilosc = max(0, int(row.wojska_ladowe_ilosc or 0) - back)
                row.wojska_morskie_ilosc = int(row.wojska_morskie_ilosc or 0) + back
    for unit in CARGO:
        setattr(army, unit, 0)
    army.status, army.resolved_at = 'WITHDRAWN', moment
    army.battle = {'result': 'RECALLED', 'units': units, 'toGarrison': back}
    rest = units['soldiers'] - back
    notify(session, army.panstwo_id, f'{vessel_name(vessel)} wrócił z odwołanym desantem ({units_text(units)}). '
                                     + (f'Żołnierze ({back}) wrócili do garnizonu bazy {base.name or "#" + str(base.id)}' if back else 'Żołnierze wrócili do wolnych zasobów')
                                     + (f', pozostali ({rest}) — do wolnych zasobów' if back and rest else '') + '; sprzęt — do wolnych zasobów państwa.')
    return army


def embarked(session, vessel_id):
    return session.scalar(select(LandArmy.id).where(LandArmy.vessel_id == vessel_id, LandArmy.status == 'EMBARKED')) is not None


def cargo_of(session, vessel_id):
    """Ładunek desantu na pokładzie (także w drodze powrotnej po odwołaniu) albo None."""
    army = session.scalar(select(LandArmy).where(LandArmy.vessel_id == vessel_id, LandArmy.status == 'EMBARKED'))
    return {unit: int(getattr(army, unit) or 0) for unit in CARGO} if army is not None else None


# ---------------- ulepszenie ----------------

def upgrade(session, own, data, now):
    from game.land_war import natural
    from game.military_service import military_budget
    require_technology(session, own)
    vessel = session.scalar(select(MilitaryVessel).where(MilitaryVessel.id == natural(data.get('vessel_id'), 'Okręt', 1),
                                                         MilitaryVessel.panstwo_id == own).with_for_update())
    if vessel is None or vessel.kind != 'warships' or vessel.status != 'docked' or vessel.health <= 0 or vessel.base_id is None:
        raise FinanceError('Ulepszyć można tylko własny okręt wojenny stojący w bazie.')
    level = level_of(vessel)
    if level >= 3:
        raise FinanceError('Okręt ma już najwyższy poziom.')
    cost = LEVELS[level + 1]['cost']
    budget, _, available = military_budget(session, own, now)
    if budget is None:
        raise FinanceError('Brak zatwierdzonego budżetu na bieżący okres budżetowy.')
    if available < cost:
        raise FinanceError('Za mało środków w budżecie sił zbrojnych na ulepszenie okrętu.')
    session.add(MilitaryExpense(panstwo_id=own, budget_id=budget.id, base_id=None, level=level + 1, amount=cost))
    vessel.level = level + 1
    session.flush()
    return vessel.level


# ---------------- czas na morzu ----------------

def _usable_home(session, base, vessel):
    from game.land_war import active_occupation
    return (base is not None and base.panstwo_id == vessel.panstwo_id and base.kind == 'naval' and base.health > 0
            and base.map_x is not None and active_occupation(session, 'base', base.id) is None)


def _free_base(session, vessel, position):
    from game.military_service import capacities
    from game.military_navy import returning_reservations
    from game.land_war import active_occupation
    candidates = []
    for base in session.scalars(select(MilitaryBase).where(MilitaryBase.panstwo_id == vessel.panstwo_id, MilitaryBase.kind == 'naval',
                                                           MilitaryBase.health > 0, MilitaryBase.map_x.is_not(None)).with_for_update()):
        if base.id == vessel.base_id or active_occupation(session, 'base', base.id) is not None:
            continue
        used = int((base.garrison or {}).get('warships') or 0) + returning_reservations(session, base.id, 'warships')
        if used < capacities(base)['warships']:
            candidates.append((hypot(base.map_x - position[0], base.map_y - position[1]), base))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _sink(session, vessel, moment, reason):
    from game.governance import army_for_country
    sink_cargo(session, vessel, moment)
    base = session.get(MilitaryBase, vessel.base_id) if vessel.base_id else None
    if base is not None and base.panstwo_id == vessel.panstwo_id:
        base.garrison = {**base.garrison, 'warships': max(0, int(base.garrison.get('warships') or 0) - 1)}
    army = army_for_country(session, vessel.panstwo_id, lock=True)
    if army is not None:
        army.okrety_wojenne_ilosc = max(0, int(army.okrety_wojenne_ilosc or 0) - 1)
    vessel.status, vessel.health = 'sunk', 0
    notify(session, vessel.panstwo_id, f'{vessel_name(vessel)} zatonął: {reason}')


def begin_return(session, vessel, now):
    """Koniec czasu na morzu: przymusowy powrót do bazy macierzystej albo najbliższej z wolnym miejscem; bez bazy — zatonięcie."""
    from game.military_navy import vessel_position, navigation_route
    from game.sea_routes import _navy_router, MAP_PATH, path_length
    from game.military_flights import calibration
    position = vessel_position(vessel, now)
    home = session.get(MilitaryBase, vessel.base_id) if vessel.base_id else None
    destination = home if _usable_home(session, home, vessel) else _free_base(session, vessel, position)
    if destination is None:
        _sink(session, vessel, now, 'upłynął czas na morzu, a żadna baza morska nie ma wolnego miejsca.')
        return None
    # Desant, który nie zdążył zejść na ląd, wraca z okrętem i schodzi w porcie (unload).
    vessel.landing_x = vessel.landing_y = None
    km = calibration(session).km_per_unit
    target = _navy_router(MAP_PATH.stat().st_mtime_ns, km).offshore([destination.map_x, destination.map_y])
    route = navigation_route(session, position, target)
    vessel.source_x, vessel.source_y = route[0]
    vessel.target_x, vessel.target_y = route[-1]
    vessel.starts_at, vessel.arrives_at = now, now + timedelta(seconds=max(1, path_length(route) * km / vessel_speed(vessel) * 3600))
    vessel.return_base_id, vessel.status, vessel.forced_return = destination.id, 'returning', True
    return destination


def enforce_sea_time(session, now, country_id):
    """Okręty wojenne poza bazą: brakujący termin (rejsy sprzed zmiany) liczony od teraz; po terminie — przymusowy powrót."""
    vessels = list(session.scalars(select(MilitaryVessel).where(MilitaryVessel.panstwo_id == country_id, MilitaryVessel.kind == 'warships',
                                                                MilitaryVessel.status.in_(['sailing', 'stationed']), MilitaryVessel.health > 0,
                                                                MilitaryVessel.forced_return.is_(False)).with_for_update()))
    for vessel in vessels:
        if vessel.sea_until is None:
            vessel.sea_until = sea_deadline(vessel, now)
        elif vessel.sea_until <= now:
            if vessel.status == 'sailing' and vessel.arrives_at <= now:
                continue   # najpierw rozliczenie przybycia (zejście desantu), powrót w następnym przebiegu
            begin_return(session, vessel, vessel.sea_until if vessel.sea_until > vessel.starts_at else now)
    session.flush()


def due_countries(session, now):
    """Państwa z okrętami wojennymi poza bazą, których termin minął albo nie został jeszcze ustalony."""
    return set(session.scalars(select(MilitaryVessel.panstwo_id).where(
        MilitaryVessel.kind == 'warships', MilitaryVessel.status.in_(['sailing', 'stationed']), MilitaryVessel.health > 0,
        MilitaryVessel.forced_return.is_(False), (MilitaryVessel.sea_until.is_(None)) | (MilitaryVessel.sea_until <= now)).distinct()))


# ---------------- widok ----------------

def fleet_view(session, own, base_id):
    """Okno „Przeprowadź desant”: okręty w bazie, ładowność, zasoby, cele."""
    from game.land_war import natural, require_usable_base
    from game.military_service import military_budget
    base = session.scalar(select(MilitaryBase).where(MilitaryBase.id == natural(base_id, 'Baza', 1), MilitaryBase.panstwo_id == own).with_for_update())
    if base is None or base.kind != 'naval':
        raise FinanceError('Wybierz własną bazę morską.')
    fleet = ensure_fleet(session, base)
    _, _, available = military_budget(session, own)
    return {'baseId': base.id, 'technology': has_technology(session, own), 'vessels': [vessel_info(v) for v in fleet],
            'soldiers': int((base.garrison or {}).get('soldiers') or 0), 'equipment': free_equipment(session, own),
            'levels': {str(level): {k: (str(v) if isinstance(v, Decimal) else v) for k, v in values.items()} for level, values in LEVELS.items()},
            'budgetAvailable': str(available), 'targets': landing_targets(session, own)}
