"""PAGA2 — status geopolityczny w decyzjach państw (3 Dec 2026, ZEUS-GAME-0004).

1. Przywileje statusu innego państwa (WYM0026 b – WYM0029 b) — privilege():
   - hegemon: chętniej pożyczki, zgody na bazy i kopalnie (wszystkie państwa PAGA2); rozwaga przy planowaniu wojny,
   - potęga kontynentalna: to samo, ale tylko państwa PAGA2 z tego samego kontynentu,
   - potęga regionalna: pożyczki i bazy — państwa graniczące lądowo; rozwaga przy planowaniu wojny,
   - państwo znaczące: chętniej poprawa stosunków i pożyczki (słabiej niż potęgi).
2. Dążenie do wyższego statusu (WYM0035) — ambition(): siła dążenia z cech „ambicja”, „dominacja regionalna”
   i charakteru „hegemonistyczne”; słabe wskaźniki = brak dążenia; wojna obronna osłabia dążenie (odstąpienie
   wg okoliczności). Premia trafia wyłącznie do opcji spełniających brakujące warunki następnego statusu i jest
   ograniczona (MAX_AMBITION pkt), żeby nie dominowała nad priorytetami strategicznymi.
3. Rywalizacja (WYM0026 c, WYM0027 d) — rivalry(): hegemon PAGA2 dąży do deklasacji innych hegemonów (szpiegostwo,
   sabotaż, ataki na bazy; wojna tylko przy złych stosunkach, wysokim militaryzmie i rewanżyzmie), potęga kontynentalna
   ogranicza wpływy obcych państw na swoim kontynencie (bazy i kopalnie obcych na kontynencie).
"""
from sqlalchemy.orm import Session
from extensions import db

ORDER = ('peripheral', 'significant', 'regional', 'continental', 'hegemon')
MAX_AMBITION = 8.0
MAX_RIVALRY = 8.0
HOSTILE_ACTIONS = ('HYBRID_', 'SABOTAGE_', 'STRIKE_', 'SCOUT_')
BAD_RELATIONS = ('zle', 'napiete', 'wrogie', 'egzystencjalniewrogie')

# Warunek statusu → akcje PAGA2, które go przybliżają (prefiksy nazw akcji).
CONDITION_ACTIONS = {
    'rail': ('RAIL_BUILD', 'RAIL_INTERNATIONAL', 'RAIL_ACCEPT'),
    'airports': ('AIRPORT_BUILD',), 'airport': ('AIRPORT_BUILD',),
    'training': ('TRAINING', 'PREPARE_TRAINING'),
    'army': ('RECRUIT', 'BASE_REINFORCE', 'PREPARE_REINFORCE'),
    'bases': ('BASE_DEPLOY_ABROAD', 'BASE_PERMIT'),
    'nuclear': ('NUCLEAR_ORDER',),
    'satellite': ('SATELLITE_ORDER', 'SATELLITE_LAUNCH'),
    'production': ('PLAN_START', 'FACTORY_'), 'all_weapons': ('PLAN_START', 'FACTORY_'), 'chips': ('PLAN_START', 'FACTORY_'),
    'missiles': ('PLAN_START', 'FACTORY_', 'BASE_REINFORCE'), 'equipment': ('PLAN_START', 'FACTORY_'),
    'arms_export': ('TRADE_OFFER',), 'resource_export': ('TRADE_OFFER', 'MINE_UPGRADE'),
    'loan': ('LOAN_ACCEPT',),
}

# Premia (pkt) dla wniosków państwa o danym statusie: {status: {rodzaj: punkty}} — WYM0026–WYM0029 b.
PRIVILEGES = {
    'hegemon': {'loan': 1.6, 'base': 6.0, 'mine': 6.0, 'war': -8.0, 'relation': 2.0},
    'continental': {'loan': 1.45, 'base': 5.0, 'mine': 5.0, 'war': -6.0, 'relation': 1.5},
    'regional': {'loan': 1.3, 'base': 4.0, 'war': -4.0, 'relation': 1.0},
    'significant': {'loan': 1.15, 'relation': 3.0},
}


def _session_data(ctx):
    """{'status': {państwo: kod}, 'continent': {państwo: kontynent}, 'details': własne warunki} — raz na przebieg."""
    cached = getattr(ctx, '_geostatus', None)
    if cached is not None:
        return cached
    data = {'status': {}, 'continent': {}, 'checks': {}, 'influence': set()}
    try:
        from game.geopolitics import all_statuses, ready, GeoStatus, _sovereign_countries
        with Session(db.engine) as session:
            if ready(session):
                data['status'] = all_statuses(session)
                row = session.get(GeoStatus, ctx.country_id)
                data['checks'] = ((row.details or {}).get('checks') or {}) if row else {}
            data['continent'] = {id: info['continent'] for id, info in _sovereign_countries(session).items()}
            if data['status'].get(ctx.country_id) == 'continental':
                data['influence'] = _foreign_influence(session, ctx.country_id, data['continent'])
    except Exception:
        pass
    ctx._geostatus = data
    return data


def _foreign_influence(session, country_id, continents):
    """Państwa spoza kontynentu z bazami lub kopalniami na kontynencie potęgi kontynentalnej (WYM0027 d)."""
    from sqlalchemy import select
    from models import Region, Panstwo
    from game.military_models import MilitaryBase
    from game.commerce_models import Mine
    from game.governance import controller_id
    own = continents.get(country_id)
    if own is None:
        return set()
    region_continent = {r: continents.get(controller_id(session, p)) for r, p in session.execute(select(Region.region_id, Region.panstwo_id)).all()}
    result = set()
    for owner, region in list(session.execute(select(MilitaryBase.panstwo_id, MilitaryBase.region_id)).all()) + \
            list(session.execute(select(Mine.panstwo_id, Mine.region_id).where(Mine.removed_at.is_(None))).all()):
        guest = controller_id(session, owner)
        if region_continent.get(region) == own and continents.get(guest) not in (own, None) and guest != country_id:
            result.add(guest)
    return result


def status(ctx, country_id):
    return _session_data(ctx)['status'].get(country_id, 'peripheral')


def same_continent(ctx, other):
    continents = _session_data(ctx)['continent']
    return continents.get(ctx.country_id) is not None and continents.get(ctx.country_id) == continents.get(other)


def neighbour(ctx, other):
    try:
        return other in set(ctx.world_summary().get('neighbor_countries', []))
    except Exception:
        return False


def _applies(ctx, other, code, kind):
    """Czy przywilej państwa `other` (status `code`) dotyczy decyzji tego państwa PAGA2."""
    if kind not in PRIVILEGES.get(code, {}):
        return False
    if code == 'continental':
        return same_continent(ctx, other)
    if code == 'regional' and kind in ('loan', 'base'):
        return neighbour(ctx, other)
    return True


def privilege(ctx, other, kind):
    """Premia za status państwa `other` w decyzji rodzaju kind (loan — mnożnik gotowości, pozostałe — punkty)."""
    code = status(ctx, other)
    if not _applies(ctx, other, code, kind):
        return 1.0 if kind == 'loan' else 0.0
    return PRIVILEGES[code][kind]


def privilege_note(ctx, other, kind):
    code = status(ctx, other)
    if not _applies(ctx, other, code, kind):
        return None
    from game.geopolitics import label
    return f'Status geopolityczny państwa {other}: {label(code)} — uwzględniony w decyzji.'


def drive(ctx):
    """Siła dążenia do wyższego statusu 0..1 (WYM0035 b); 0 — państwo nie dąży (lub odstąpiło od dążenia)."""
    t = ctx.traits
    value = .45 * (t.get('ambition', 50) - 50) / 50 + .3 * (t.get('regional_dominance', 50) - 50) / 50 + (.35 if 'hegemonic' in ctx.categories else 0)
    level = ctx.situation.get('level')
    if level == 'war':
        value *= .4          # wojna — inne cele ważniejsze
    elif level == 'threat':
        value *= .7
    if (ctx.situation.get('multipliers') or {}).get('financial_stability', 1.0) > 1.3:
        value *= .6          # kryzys finansowy
    return max(0.0, min(1.0, value))


def next_status(ctx):
    code = status(ctx, ctx.country_id)
    index = ORDER.index(code)
    return ORDER[index + 1] if index + 1 < len(ORDER) else None


def missing(ctx):
    """Niespełnione warunki najbliższego wyższego statusu: [klucz]."""
    target = next_status(ctx)
    if target is None:
        return target, []
    checks = _session_data(ctx)['checks'].get(target) or []
    return target, [item['key'] for item in checks if not item.get('ok')]


def ambition(option, ctx):
    """(pkt, opis) — premia dla opcji, które przybliżają państwo do wyższego statusu (ograniczona, WYM0035 c)."""
    strength = drive(ctx)
    if strength <= .05:
        return 0.0, None
    target, keys = missing(ctx)
    if not keys:
        return 0.0, None
    helped = [key for key in keys if option.action.startswith(CONDITION_ACTIONS.get(key, ()))]
    if not helped:
        return 0.0, None
    checks = _session_data(ctx)['checks'].get(target) or []
    closeness = 1 - len(keys) / max(1, len(checks))         # bliżej awansu — silniejsza motywacja
    value = min(MAX_AMBITION, MAX_AMBITION * strength * (.5 + .5 * closeness) * min(1.5, .75 + .25 * len(helped)))
    return round(value, 3), {'cel': target, 'warunki': helped}


def rivalry(option, ctx):
    """(pkt, opis) — deklasacja innych hegemonów (WYM0026 c) i ograniczanie obcych wpływów na kontynencie (WYM0027 d)."""
    other = option.target
    if other is None or other == ctx.country_id or option.stance != 'hostile':
        return 0.0, None
    own = status(ctx, ctx.country_id)
    t = ctx.traits
    action = option.action
    if own == 'hegemon' and status(ctx, other) == 'hegemon':
        if action in ('WAR', 'WAR_PLAN_START'):
            relation = ((ctx.situation.get('relations') or {}).get(other) or {}).get('relation', 'neutralne')
            if relation not in BAD_RELATIONS or t.get('militarism', 50) < 60 or t.get('revenge', 50) < 60:
                return 0.0, None
            value = 3 + 5 * ((t.get('militarism', 50) + t.get('revenge', 50)) / 2 - 60) / 40
        elif action.startswith(HOSTILE_ACTIONS):
            value = 3 + 5 * (t.get('subversion', 50) + t.get('ambition', 50)) / 200
        else:
            return 0.0, None
        return round(min(MAX_RIVALRY, value), 3), {'rywalizacja': 'deklasacja innego hegemona'}
    if own == 'continental' and other in _session_data(ctx)['influence'] and action.startswith(HOSTILE_ACTIONS):
        determination = (t.get('revenge', 50) + t.get('regional_dominance', 50) + t.get('ambition', 50)) / 300 + (.2 if 'hegemonic' in ctx.categories else 0)
        return round(min(MAX_RIVALRY, 2 + 6 * determination), 3), {'rywalizacja': 'ograniczanie obcych wpływów na kontynencie'}
    return 0.0, None


def war_caution(option, ctx):
    """WYM0026–0028 b.ii: status celu wojny — przeciwnik wysokiego statusu odstrasza (słabiej przy wysokim militaryzmie)."""
    if option.action not in ('WAR', 'WAR_PLAN_START') or option.target is None:
        return 0.0
    value = privilege(ctx, option.target, 'war')
    if not value:
        return 0.0
    if status(ctx, ctx.country_id) == 'hegemon' and status(ctx, option.target) == 'hegemon':
        return 0.0   # rywalizacja hegemonów — rivalry()
    return round(value * (1.3 - ctx.traits.get('militarism', 50) / 100), 3)


def term(option, ctx):
    """Łączny składnik oceny: (pkt, części)."""
    parts = {}
    value, info = ambition(option, ctx)
    if value:
        parts['dążenie_do_statusu'] = value
    value, info = rivalry(option, ctx)
    if value:
        parts['rywalizacja_statusowa'] = value
    value = war_caution(option, ctx)
    if value:
        parts['status_przeciwnika'] = value
    return round(sum(parts.values()), 3), parts
