"""Sabotaż obiektów infrastruktury przez agenta wywiadu (3 Dec 2026, ZEUS-GAME-0004 / WYM0036).

Agent poziomu 1–7 sabotuje elektrownię, fabrykę, kopalnię, linię kolejową albo bazę wojskową obcego państwa.
Szansa powodzenia, maksymalne uszkodzenia, koszt i czas trwania zależą od poziomu agenta (LEVELS); kontrwywiad
ofiary obniża szansę tak samo jak przy szpiegostwie i ustala sprawcę (schwytanie agenta albo poziom ochrony 6–7).
Uszkodzenie: losowo 1..X% bieżącego życia obiektu (co najmniej 1 pkt). Linia kolejowa nie ma własnego życia —
sabotaż obniża stan infrastruktury kolejowej regionu, przez który przebiega linia (koniec linii w regionie).
"""
from secrets import randbelow
from sqlalchemy import select, or_
from sqlalchemy.orm import lazyload
from game.governance import controller_id
from game.finance_service import FinanceError

KIND = 'sabotage'
LABEL = 'Sabotaż obiektu'
# poziom agenta: (szansa %, maks. uszkodzenie %, koszt ROI, dni Entendy)
LEVELS = {1: (10, 10, 500_000_000, 5), 2: (15, 15, 500_000_000, 5), 3: (25, 25, 700_000_000, 8), 4: (35, 30, 900_000_000, 11),
          5: (45, 35, 1_300_000_000, 14), 6: (60, 45, 1_700_000_000, 18), 7: (70, 60, 2_100_000_000, 21)}
TARGETS = {'power': 'Elektrownia', 'factory': 'Fabryka', 'mine': 'Kopalnia', 'rail': 'Linia kolejowa', 'base': 'Baza wojskowa'}


def chance(level):
    return LEVELS[level][0]


def max_damage(level):
    return LEVELS[level][1]


def cost(level):
    return LEVELS[level][2]


def days(level):
    return LEVELS[level][3]


def _known(session, country_id, kind):
    from game.intelligence_service import known_ids
    return known_ids(session, country_id, kind)


def _city_names(session, ids):
    from models import Miasto
    return dict(session.execute(select(Miasto.miasto_id, Miasto.miasto_nazwa).where(Miasto.miasto_id.in_(ids))).all()) if ids else {}


def _rail_lines(session, region_id, now):
    """Ukończone linie kolejowe z końcem w regionie."""
    from models import Miasto
    from game.rail_models import RailLine
    cities = list(session.scalars(select(Miasto.miasto_id).where(Miasto.region_id == region_id)))
    if not cities:
        return []
    return list(session.scalars(select(RailLine).where(RailLine.status == 'ACTIVE', RailLine.ready_at.is_not(None), RailLine.ready_at <= now,
                                                         or_(RailLine.city_a_id.in_(cities), RailLine.city_b_id.in_(cities))).order_by(RailLine.id)))


def _rail_name(session, line):
    names = _city_names(session, [line.city_a_id, line.city_b_id])
    return f'Linia kolejowa {names.get(line.city_a_id, line.city_a_id)} — {names.get(line.city_b_id, line.city_b_id)}'


def _object(session, kind, object_id, lock=False):
    """(obiekt, właściciel, region, nazwa, życie 0–100) albo None, gdy obiektu nie ma lub jest zniszczony."""
    def one(model, *where):
        query = select(model).where(model.id == object_id, *where)
        return session.scalar(query.with_for_update() if lock else query)
    if kind == 'power':
        from game.industry_models import PowerPlant
        plant = one(PowerPlant, PowerPlant.removed_at.is_(None))
        if plant is None or plant.health <= 0:
            return None
        return plant, plant.panstwo_id, plant.region_id, f'Elektrownia #{plant.id}', round(plant.health * 100 / 3)
    if kind == 'factory':
        from game.research_models import AmmunitionFactory
        from game.industry_catalog import FACTORIES
        factory = one(AmmunitionFactory, AmmunitionFactory.removed_at.is_(None))
        if factory is None or factory.health <= 0 or factory.destroyed_at is not None:
            return None
        return factory, factory.panstwo_id, factory.region_id, f'{FACTORIES[factory.kind]["label"]} #{factory.id}', factory.health
    if kind == 'mine':
        from game.commerce_models import Mine
        mine = one(Mine, Mine.removed_at.is_(None))
        if mine is None or mine.health <= 0:
            return None
        return mine, mine.panstwo_id, mine.region_id, f'Kopalnia #{mine.id}', mine.health
    if kind == 'base':
        from game.military_models import MilitaryBase
        base = one(MilitaryBase)
        if base is None or base.health <= 0:
            return None
        return base, base.panstwo_id, base.region_id, base.name or f'Baza wojskowa #{base.id}', base.health
    return None


def targets(session, country_id, region_id, now):
    """Obiekty obcego państwa w regionie, które agent może sabotować (te, które gracz widzi na mapie wojskowej)."""
    from models import Region
    region = session.scalar(select(Region).options(lazyload('*')).where(Region.region_id == region_id))
    if region is None:
        return []
    owner = controller_id(session, region.panstwo_id)
    result = []
    from game.industry_models import PowerPlant
    from game.research_models import AmmunitionFactory
    from game.commerce_models import Mine
    from game.military_models import MilitaryBase
    known = {'power': _known(session, country_id, 'power'), 'mine': _known(session, country_id, 'mines'), 'base': _known(session, country_id, 'bases')}
    rows = [('power', id) for id in session.scalars(select(PowerPlant.id).where(PowerPlant.region_id == region_id, PowerPlant.removed_at.is_(None)).order_by(PowerPlant.id)) if id in known['power']]
    rows += [('factory', id) for id in session.scalars(select(AmmunitionFactory.id).where(AmmunitionFactory.region_id == region_id, AmmunitionFactory.removed_at.is_(None)).order_by(AmmunitionFactory.id))]
    rows += [('mine', id) for id in session.scalars(select(Mine.id).where(Mine.region_id == region_id, Mine.removed_at.is_(None)).order_by(Mine.id)) if id in known['mine']]
    rows += [('base', id) for id in session.scalars(select(MilitaryBase.id).where(MilitaryBase.region_id == region_id).order_by(MilitaryBase.id)) if id in known['base']]
    for kind, object_id in rows:
        found = _object(session, kind, object_id)
        if found is None:
            continue
        _, obj_owner, _, name, health = found
        target = controller_id(session, obj_owner)
        if target in (None, country_id) or controller_id(session, target) == country_id:
            continue
        result.append({'kind': kind, 'id': object_id, 'name': name, 'label': TARGETS[kind], 'health': health, 'countryId': target})
    if owner not in (None, country_id) and region.region_stan_infra_kolejowej is not None:
        for line in _rail_lines(session, region_id, now):
            result.append({'kind': 'rail', 'id': line.id, 'name': _rail_name(session, line), 'label': TARGETS['rail'],
                           'health': region.region_stan_infra_kolejowej, 'countryId': owner})
    return result


def resolve(session, country_id, data, now):
    """Walidacja celu zlecenia: (rodzaj, id, region, państwo celu, nazwa)."""
    from game.military_service import natural
    from models import Region
    kind = data.get('target_kind')
    if kind not in TARGETS:
        raise FinanceError('Wybierz obiekt do sabotażu.')
    object_id = natural(data.get('target_id'), 'Obiekt', 1)
    region_id = natural(data.get('region_id'), 'Region', 1)
    match = next((item for item in targets(session, country_id, region_id, now) if item['kind'] == kind and item['id'] == object_id), None)
    if match is None:
        raise FinanceError('Obiekt nie jest dostępny do sabotażu (nieznany, zniszczony, własny albo w innym regionie).')
    region_name = session.scalar(select(Region.region_nazwa).where(Region.region_id == region_id))
    return kind, object_id, region_id, match['countryId'], f'{match["name"]} ({region_name})'


def _loss(health, percent):
    return max(1, health * percent // 100)


def apply(session, mission, success, now):
    """Skutek misji sabotażowej w chwili jej zakończenia. Zwraca raport (wpisy, uszkodzenia, invalid_target)."""
    from models import Region, RegionStateHistory
    from game.models import utc_now
    target = (mission.report or {}).get('target') or {}
    kind, object_id = target.get('kind'), target.get('id')
    level = target.get('level') or 1
    base_report = {'target': target}
    invalid = {**base_report, 'invalid_target': True, 'entries': [{'label': 'Wynik', 'value': 'Obiekt zniknął albo zmienił właściciela. Sabotaż anulowany, agent wraca.'}]}
    if kind == 'rail':
        from game.rail_models import RailLine
        line = session.get(RailLine, object_id)
        region = session.scalar(select(Region).options(lazyload('*')).where(Region.region_id == mission.region_id).with_for_update())
        if line is None or line.status != 'ACTIVE' or region is None or controller_id(session, region.panstwo_id) != mission.target_country_id or region.region_stan_infra_kolejowej is None:
            return invalid
        if not success:
            return {**base_report, 'entries': [{'label': 'Wynik', 'value': 'Sabotaż nie powiódł się. Linia kolejowa bez zmian.'}]}
        percent = 1 + randbelow(max_damage(level))
        old = region.region_stan_infra_kolejowej
        new = max(0, old - _loss(old, percent))
        region.region_stan_infra_kolejowej = new
        session.add(RegionStateHistory(region_id=region.region_id, data_entenda=mission.ends_at, data_rzeczywista=utc_now(), source='HYBRID', old_kolej=old, new_kolej=new))
        return {**base_report, 'damage': {'kind': 'rail', 'percent': percent, 'before': old, 'after': new, 'loss': old - new},
                'entries': [{'label': target.get('name') or 'Linia kolejowa', 'value': f'Infrastruktura kolejowa regionu: {old} → {new} (uszkodzenie {percent}%).'}]}
    found = _object(session, kind, object_id, lock=True)
    if found is None or controller_id(session, found[1]) != mission.target_country_id:
        return invalid
    obj, owner, _, name, _ = found
    if not success:
        return {**base_report, 'entries': [{'label': 'Wynik', 'value': f'Sabotaż nie powiódł się. {name} bez uszkodzeń.'}]}
    percent = 1 + randbelow(max_damage(level))
    destroyed = False
    if kind == 'power':
        from game.industry_service import settle_industry, notify
        settle_industry(session, obj.panstwo_id, now)
        exact = obj.health * percent   # w setnych punktu życia 0–3; zaokrąglenie losowe proporcjonalne do ułamka
        loss = min(obj.health, exact // 100 + (1 if randbelow(100) < exact % 100 else 0))
        before = round(obj.health * 100 / 3)
        if loss:
            obj.health -= loss
            obj.running = False
            if obj.ever_worked:
                notify(session, obj.panstwo_id, f'Elektrownia #{obj.id}: produkcja energii wstrzymana po sabotażu.')
        after = round(obj.health * 100 / 3)
        destroyed = obj.health == 0
    else:
        if kind == 'factory':
            from game.research_service import settle_production
            settle_production(session, obj.panstwo_id, now, resolve_attacks=False)
        before = obj.health
        obj.health = max(0, obj.health - _loss(obj.health, percent))
        after = obj.health
        destroyed = obj.health == 0
        if destroyed:
            if kind == 'factory':
                from game.military_flights import destroy_factory
                destroy_factory(session, obj, now)
            elif kind == 'mine':
                from game.military_flights import destroy_mine
                destroy_mine(session, obj)
            elif kind == 'base':
                from game.military_destruction import destroy_base
                destroy_base(session, obj, now)
    effect = f'Życie obiektu: {before}% → {after}% (uszkodzenie {percent}%).' + (' Obiekt zniszczony.' if destroyed else '')
    return {**base_report, 'damage': {'kind': kind, 'percent': percent, 'before': before, 'after': after, 'loss': before - after, 'destroyed': destroyed},
            'entries': [{'label': name, 'value': effect}]}


def country_targets(session, country_id, target_country, now, limit=5):
    """Obiekty państwa `target_country` dostępne do sabotażu (dla PAGA2): najpierw bazy, elektrownie, fabryki, kopalnie."""
    from game.industry_models import PowerPlant
    from game.research_models import AmmunitionFactory
    from game.commerce_models import Mine
    from game.military_models import MilitaryBase
    from game.governance import controlled_ids
    owners = list(controlled_ids(session, target_country)) or [target_country]
    known = {'power': _known(session, country_id, 'power'), 'mine': _known(session, country_id, 'mines'), 'base': _known(session, country_id, 'bases')}
    result = []
    for kind, model, extra in (('base', MilitaryBase, ()), ('power', PowerPlant, (PowerPlant.removed_at.is_(None),)),
                               ('factory', AmmunitionFactory, (AmmunitionFactory.removed_at.is_(None),)), ('mine', Mine, (Mine.removed_at.is_(None),))):
        for object_id in session.scalars(select(model.id).where(model.panstwo_id.in_(owners), *extra).order_by(model.id)):
            if kind in known and object_id not in known[kind]:
                continue
            found = _object(session, kind, object_id)
            if found is None:
                continue
            result.append({'kind': kind, 'id': object_id, 'region_id': found[2], 'name': found[3], 'health': found[4]})
            if len(result) >= limit:
                return result
    return result
