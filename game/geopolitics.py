"""Geopolityczny status państwa (ZEUS-GAME-0004, WYM0024–WYM0030, 3 Dec 2026).

Statusy (od najwyższego): hegemon, potęga kontynentalna, potęga regionalna, państwo znaczące, państwo peryferyjne.
Państwa upadłego nie ma (decyzja użytkownika 3 Dec 2026).

Zasady (decyzje użytkownika 3 Dec 2026):
- państwo dostaje najwyższy status, którego warunki spełnia — bez wymogu spełniania warunków statusów niższych;
- awans następuje od razu; gdy państwo przestaje spełniać warunki swojego statusu, zostaje zdegradowane po dwóch okresach
  budżetowych (licząc od okresu, w którym przestało je spełniać). Jeśli w tym czasie znów je spełni — status zostaje;
- statusy przeliczają się automatycznie (harmonogram gry, engine.infrastructure_scheduler) bez udziału gracza ani PAGA2;
- awanse i degradacje trafiają do wydarzeń ze świata (tabela zdarzenia), a gracz dostaje powiadomienie;
- „największa armia” = żołnierze + sprzęt ważony jak w planach wojennych PAGA2 (czołg = 100 żołnierzy, wóz opancerzony = 50,
  wyrzutnia = 200, myśliwiec = 300, okręt wojenny = 2000, okręt podwodny = 2500); wyszkolenie = średnia trzech rodzajów sił;
- sąsiedzi = państwa z granicą lądową;
- okręty wojenne, okręty podwodne i lotniskowce produkuje stocznia (poziom 1 / 2 / 3).

Tabele game_geopolitical_status i game_geopolitical_changes (migracja geopolitical_status_20261203) są opcjonalne —
bez nich każde państwo jest peryferyjne, a przeliczanie nic nie robi.
"""
from datetime import datetime
from decimal import Decimal
from sqlalchemy import select, func, inspect
from extensions import db
from game.models import utc_now

ORDER = ('peripheral', 'significant', 'regional', 'continental', 'hegemon')
LEVEL = {code: index + 1 for index, code in enumerate(ORDER)}

STATUSES = {
    'hegemon': {
        'label': 'Hegemon', 'short': 'Hegemon', 'gen': 'hegemona', 'icon': 'HEGEMON',
        'bonus': Decimal('0.11'), 'imf_share': Decimal('0.30'),
        'privileges': [
            'Państwa PAGA2 chętniej udzielają pożyczek',
            'Państwa PAGA2 biorą pod uwagę status hegemona, planując wojnę',
            'Państwa PAGA2 chętniej zgadzają się na budowę baz wojskowych',
            'Państwa PAGA2 chętniej zgadzają się na budowę kopalń',
            'Możliwość nakładania sankcji gospodarczych na dowolne państwo',
            'Pożyczki z MFW do 30% rocznej puli funduszu',
            '+11% do kwartalnego budżetu',
            'Sankcje innych państw nie obowiązują hegemona',
        ],
    },
    'continental': {
        'label': 'Potęga kontynentalna', 'short': 'Potęga kontynentalna', 'gen': 'potęgi kontynentalnej', 'icon': 'POTĘGA KONTYNENTALNA',
        'bonus': Decimal('0.09'), 'imf_share': Decimal('0.20'),
        'privileges': [
            'Państwa PAGA2 z kontynentu chętniej udzielają pożyczek',
            'Państwa PAGA2 z kontynentu biorą pod uwagę status, planując wojnę',
            'Państwa PAGA2 z kontynentu chętniej zgadzają się na budowę baz wojskowych',
            'Państwa PAGA2 z kontynentu chętniej zgadzają się na budowę kopalń',
            'Możliwość nakładania sankcji gospodarczych na państwa własnego kontynentu',
            'Pożyczki z MFW do 20% rocznej puli funduszu',
            '+9% do kwartalnego budżetu',
        ],
    },
    'regional': {
        'label': 'Potęga regionalna', 'short': 'Potęga regionalna', 'gen': 'potęgi regionalnej', 'icon': 'POTĘGA REGIONALNA',
        'bonus': Decimal('0.06'), 'imf_share': None,
        'privileges': [
            'Sąsiednie państwa PAGA2 chętniej udzielają pożyczek',
            'Państwa PAGA2 biorą pod uwagę status, planując wojnę',
            'Sąsiednie państwa PAGA2 chętniej zgadzają się na budowę baz wojskowych',
            '+6% do kwartalnego budżetu',
        ],
    },
    'significant': {
        'label': 'Państwo znaczące', 'short': 'Państwo znaczące', 'gen': 'państwa znaczącego', 'icon': 'PAŃSTWO ZNACZĄCE',
        'bonus': Decimal('0.03'), 'imf_share': None,
        'privileges': [
            'Państwa PAGA2 chętniej zgadzają się na poprawę stosunków',
            'Państwa PAGA2 chętniej udzielają pożyczek',
            '+3% do kwartalnego budżetu',
        ],
    },
    'peripheral': {
        'label': 'Państwo peryferyjne', 'short': 'Państwo peryferyjne', 'gen': 'państwa peryferyjnego', 'icon': 'PAŃSTWO PERYFERYJNE',
        'bonus': Decimal('0'), 'imf_share': None,
        'privileges': [],
    },
}

# Rodzaje broni (WYM0026 a.ii / a.iii): kod → (etykieta, pole tabeli wojsko, rodzaj fabryki, minimalny poziom fabryki, technologia).
WEAPONS = {
    'tanks': ('Czołgi', 'czolgi_ilosc', 'tanks', 1, 'tanks'),
    'armored': ('Wozy opancerzone', 'wozy_opancerzone_ilosc', 'armored', 1, 'armored'),
    'fighters': ('Myśliwce', 'mysliwce_ilosc', 'fighters', 1, 'fighters'),
    'drones': ('Drony', 'drony_ilosc', 'drones', 1, 'drones'),
    'launchers': ('Wyrzutnie rakiet', 'wyrzutnie_rakiet_ilosc', 'launchers', 1, 'short_missiles'),
    'short_missiles': ('Rakiety krótkiego zasięgu', 'rakiety_krotkiego_zasiegu', 'missiles', 1, 'short_missiles'),
    'medium_missiles': ('Rakiety średniego zasięgu', 'rakiety_sredniego_zasiegu', 'missiles', 2, 'medium_missiles'),
    'long_missiles': ('Rakiety dalekiego zasięgu', 'rakiety_dalekiego_zasiegu', 'missiles', 3, 'long_missiles'),
    'warships': ('Okręty wojenne', 'okrety_wojenne_ilosc', 'shipyard', 1, 'warship'),
    'submarines': ('Okręty podwodne', 'okrety_podwodne_ilosc', 'shipyard', 2, 'submarine'),
    'carriers': ('Lotniskowce', 'lotniskowce_ilosc', 'shipyard', 3, 'carrier'),
}
NUCLEAR = ('Rakiety z głowicą nuklearną', 'nuclear_missiles', 1, 'nuclear_missiles')
CHIPS = {'chip_simple': ('Chipy proste', 1), 'chip_kerbit': ('Chipy kerbitowe', 2)}
# Wagi sprzętu w żołnierzach (WEIGHTS z game.land_war; pozostałe — wagi game.paga2.diplomacy.military_power × 100).
ARMY_WEIGHTS = {'czolgi_ilosc': 100, 'wozy_opancerzone_ilosc': 50, 'wyrzutnie_rakiet_ilosc': 200, 'mysliwce_ilosc': 300,
                'okrety_wojenne_ilosc': 2000, 'okrety_podwodne_ilosc': 2500}
TRAINING_FIELDS = ('wyszkolenie_ladowe', 'wyszkolenie_morskie', 'wyszkolenie_powietrzne')
RAIL_SHARE = Decimal('0.5')
GRACE_PERIODS = 2
EVENT_TYPE = 'STATUS_GEOPOLITYCZNY'


class GeoStatus(db.Model):
    __tablename__ = 'game_geopolitical_status'
    panstwo_id = db.Column(db.Integer, db.ForeignKey('panstwa.PANSTWO_ID'), primary_key=True)
    status = db.Column(db.String(16), nullable=False, default='peripheral')
    since = db.Column(db.DateTime, nullable=False)                 # czas gry uzyskania bieżącego statusu
    qualified = db.Column(db.String(16), nullable=False, default='peripheral')   # status, którego warunki spełnia teraz
    grace_since = db.Column(db.DateTime)                           # czas gry, od którego nie spełnia warunków statusu
    grace_period = db.Column(db.Integer)                           # numer kolejny okresu budżetowego początku zwłoki
    details = db.Column(db.JSON)                                   # warunki wszystkich statusów: {status: [{key,label,ok}]}
    checked_at = db.Column(db.DateTime)                            # czas gry ostatniego przeliczenia
    updated_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    __table_args__ = (db.CheckConstraint("status IN ('peripheral','significant','regional','continental','hegemon') AND "
                                         "qualified IN ('peripheral','significant','regional','continental','hegemon')", name='ck_geo_status'),
                      {'mysql_engine': 'InnoDB'})


class GeoStatusChange(db.Model):
    __tablename__ = 'game_geopolitical_changes'
    id = db.Column(db.Integer, primary_key=True)
    panstwo_id = db.Column(db.Integer, db.ForeignKey('panstwa.PANSTWO_ID'), nullable=False, index=True)
    old_status = db.Column(db.String(16))
    new_status = db.Column(db.String(16), nullable=False)
    kind = db.Column(db.String(16), nullable=False)               # initial / promotion / demotion
    game_at = db.Column(db.DateTime, nullable=False)
    event_id = db.Column(db.Integer)                               # wpis w tabeli zdarzenia (wydarzenia ze świata)
    user_id = db.Column(db.Integer, db.ForeignKey('game_users.id'))   # gracz zarządzający państwem w chwili zmiany
    seen_at = db.Column(db.DateTime)                               # gracz zobaczył okno awansu (WYM0034 b)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    __table_args__ = (db.CheckConstraint("kind IN ('initial','promotion','demotion')", name='ck_geo_change_kind'),
                      db.Index('ix_geo_change_user_seen', 'user_id', 'seen_at'), {'mysql_engine': 'InnoDB'})


def ready(session):
    try:
        return inspect(session.connection()).has_table(GeoStatus.__tablename__)
    except Exception:
        return False


def label(code):
    return STATUSES.get(code or 'peripheral', STATUSES['peripheral'])['label']


def period_ordinal(moment):
    """Numer kolejny okresu budżetowego (półrocza do III kw. 3001, potem kwartały) — rośnie o 1 z każdym okresem."""
    from game.finance_service import period_key, is_quarterly
    year, period = period_key(moment)
    return year * 4 + (period - 1 if is_quarterly(year, period) else (period - 1) * 2)


# ───────────────────────────── odczyt ─────────────────────────────

def status_of(session, country_id):
    """Bieżący status państwa (kod); bez tabel lub wpisu — 'peripheral'."""
    if country_id is None or not ready(session):
        return 'peripheral'
    return session.scalar(select(GeoStatus.status).where(GeoStatus.panstwo_id == country_id)) or 'peripheral'


def all_statuses(session):
    """{państwo: kod statusu} dla państw z wpisem (pozostałe — peryferyjne)."""
    if not ready(session):
        return {}
    return dict(session.execute(select(GeoStatus.panstwo_id, GeoStatus.status)).all())


def badges(session):
    """{id państwa (str): {'code','label'}} — plakietki statusu na mapach (WYM0037)."""
    from models import Panstwo
    statuses = all_statuses(session)
    ids = session.scalars(select(Panstwo.PANSTWO_ID).where(Panstwo.status == 'aktywne'))
    return {str(id): {'code': statuses.get(id, 'peripheral'), 'label': label(statuses.get(id, 'peripheral'))} for id in ids}


def budget_bonus_rate(session, country_id):
    """WYM0026–0029 b: premia do kwartalnego budżetu (ułamek) wg statusu państwa."""
    return STATUSES[status_of(session, country_id)]['bonus']


def imf_share(session, country_id):
    """WYM0026 b.vi / WYM0027 b.vi: część rocznej puli MFW dostępna dla państwa (None — zasada ogólna)."""
    return STATUSES[status_of(session, country_id)]['imf_share']


# ───────────────────────────── fakty o państwach ─────────────────────────────

def _sovereign_countries(session):
    from models import Panstwo
    from game.governance import controller_id
    rows = session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa, Panstwo.kontynent_id).where(Panstwo.status == 'aktywne')).all()
    return {id: {'name': name, 'continent': continent} for id, name, continent in rows if controller_id(session, id) == id}


def _researched(nodes, timers, key, now):
    from game.research_timing import developed
    try:
        return developed(nodes or {}, timers, key, now)
    except Exception:
        return False


def _facts(session, country, info, now):
    """Wskaźniki jednego państwa potrzebne do warunków wszystkich statusów."""
    from models import Miasto, Region, Panstwo
    from game.governance import army_for_country, economy, controlled_ids, controller_id
    from game.military_recruitment import totals
    from game.military_models import MilitaryBase, MilitaryVessel
    from game.research_models import ResearchAccount, AmmunitionFactory
    from game import nuclear
    facts = {'continent': info['continent'], 'name': info['name']}
    facts['gdp'] = int(economy(session, country)['gdp'] or 0)
    army = army_for_country(session, country)
    soldiers = sum(totals(army).values()) if army is not None else 0
    holdings = {code: int((getattr(army, spec[1]) or 0) if army is not None else 0) for code, spec in WEAPONS.items()}
    facts['holdings'] = holdings
    facts['warheads'] = int(nuclear.total(session, country) or 0)
    facts['army_size'] = soldiers + sum(int((getattr(army, field) or 0) if army is not None else 0) * weight for field, weight in ARMY_WEIGHTS.items())
    training = [int((getattr(army, field) if army is not None else None) or 100) for field in TRAINING_FIELDS] if army is not None else [100, 100, 100]
    facts['training'] = training
    facts['training_avg'] = sum(training) / len(training)
    facts['trained_army'] = facts['army_size'] * facts['training_avg'] / 100
    # Zdolność produkcji: technologia + sprawna fabryka odpowiedniego rodzaju i poziomu.
    account = session.get(ResearchAccount, country)
    nodes, timers = (account.nodes, getattr(account, 'timers', None)) if account is not None else ({}, None)
    factories = {}
    for kind, level in session.execute(select(AmmunitionFactory.kind, AmmunitionFactory.level).where(
            AmmunitionFactory.panstwo_id == country, AmmunitionFactory.removed_at.is_(None), AmmunitionFactory.health > 0,
            AmmunitionFactory.destroyed_at.is_(None))):
        factories[kind] = max(factories.get(kind, 0), int(level or 1))
    facts['producible'] = {code for code, (_, _, kind, level, tech) in WEAPONS.items()
                           if factories.get(kind, 0) >= level and _researched(nodes, timers, tech, now)}
    facts['nuclear_producible'] = factories.get(NUCLEAR[1], 0) >= NUCLEAR[2] and _researched(nodes, timers, NUCLEAR[3], now)
    facts['chips'] = {code for code, (_, level) in CHIPS.items() if factories.get('chips', 0) >= level and _researched(nodes, timers, code, now)}
    facts['naval_landing'] = _researched(nodes, timers, 'naval_landing', now)
    # Bazy wojskowe za granicą: kontynenty państw-gospodarzy.
    abroad = []
    for region_owner in session.scalars(select(Region.panstwo_id).join(MilitaryBase, MilitaryBase.region_id == Region.region_id).where(
            MilitaryBase.panstwo_id == country, MilitaryBase.health > 0)):
        host = controller_id(session, region_owner)
        if host is not None and host != country:
            abroad.append((host, session.scalar(select(Panstwo.kontynent_id).where(Panstwo.PANSTWO_ID == host))))
    facts['bases_abroad'] = abroad
    # Platformy rakietowe: baza lądowa z wyrzutniami, baza morska z okrętami albo okręt na morzu.
    platform = False
    for kind, garrison in session.execute(select(MilitaryBase.kind, MilitaryBase.garrison).where(MilitaryBase.panstwo_id == country, MilitaryBase.health > 0)):
        garrison = garrison or {}
        if (kind == 'land' and int(garrison.get('launchers', 0)) > 0) or (kind == 'naval' and (int(garrison.get('warships', 0)) > 0 or int(garrison.get('submarines', 0)) > 0)):
            platform = True
            break
    if not platform:
        platform = session.scalar(select(MilitaryVessel.id).where(MilitaryVessel.panstwo_id == country, MilitaryVessel.kind.in_(('warships', 'submarines')),
                                                                 MilitaryVessel.status.in_(('sailing', 'stationed', 'returning'))).limit(1)) is not None
    facts['missile_platform'] = platform
    # Kolej, lotniska, porty.
    owned = list(controlled_ids(session, country))
    visible = set(session.scalars(select(Miasto.miasto_id).where(Miasto.panstwo_id.in_(owned), Miasto.czy_na_mapie == 'TAK')))
    connected = set()
    try:
        from game.rail import completed_edges
        from game.rail_models import RailLine
        if inspect(session.connection()).has_table(RailLine.__tablename__):
            connected = {city for edge in completed_edges(session, now) for city in edge} & visible
    except Exception:
        connected = set()
    facts['cities'] = len(visible)
    facts['rail_cities'] = len(connected)
    facts['rail_share'] = (Decimal(len(connected)) / Decimal(len(visible))) if visible else Decimal(0)
    try:
        from game.airports import active_airports
        facts['airports'] = sum(1 for airport in active_airports(session, now) if airport.panstwo_id == country)
    except Exception:
        facts['airports'] = 0
    facts['ports'] = len(set(session.scalars(select(Miasto.miasto_id).where(Miasto.panstwo_id.in_(owned), Miasto.czy_na_mapie == 'TAK', Miasto.czy_portowe == 'TAK'))))
    facts['satellite'] = _has_satellite(session, country)
    facts['loans_given'] = _loans_given(session, country)
    return facts


def _has_satellite(session, country):
    try:
        from game.satellite_models import SpySatellite
        from game.commerce_models import ResourceStock
        if not inspect(session.connection()).has_table(SpySatellite.__tablename__):
            return False
        if session.scalar(select(SpySatellite.id).where(SpySatellite.panstwo_id == country).limit(1)) is not None:
            return True
        stock = session.get(ResourceStock, (country, 'spy_satellites'))
        return bool(stock and stock.quantity > 0)
    except Exception:
        return False


def _loans_given(session, country):
    try:
        from game.loan_models import StateLoan
        return session.scalar(select(func.count(StateLoan.id)).where(StateLoan.lender_id == country, StateLoan.status.in_(('accepted', 'repaid')))) or 0
    except Exception:
        return 0


def _exports(session, country, since):
    """Towary sprzedane innym państwom od `since` (czas gry): (rodzaje broni, surowce)."""
    from game.commerce_models import TradeShipment
    weapons, resources = set(), set()
    query = select(TradeShipment.cargo).where(TradeShipment.seller_id == country, TradeShipment.buyer_id != country)
    if since is not None:
        query = query.where(TradeShipment.starts_at >= since)
    for cargo in session.scalars(query):
        for code, quantity in (cargo or {}).items():
            if not quantity:
                continue
            if code in WEAPONS:
                weapons.add(code)
            else:
                resources.add(code)
    return weapons, resources


def _mined(session, country, now):
    from game.commerce_models import Mine
    return set(session.scalars(select(Mine.resource).where(Mine.panstwo_id == country, Mine.removed_at.is_(None), Mine.health > 0, Mine.ready_at <= now)))


# ───────────────────────────── warunki ─────────────────────────────

def _item(key, text, ok):
    return {'key': key, 'label': text, 'ok': bool(ok)}


def _rail(facts):
    return facts['cities'] > 0 and facts['rail_share'] >= RAIL_SHARE


def hegemon_checks(facts, ranking):
    holdings = facts['holdings']
    continents = {continent for _, continent in facts['bases_abroad'] if continent is not None and continent != facts['continent']}
    foreign = sum(1 for _, continent in facts['bases_abroad'] if continent is not None and continent != facts['continent'])
    return [
        _item('nuclear', 'Broń nuklearna', facts['warheads'] > 0),
        _item('all_weapons', 'Każdy rodzaj broni konwencjonalnej', all(holdings[code] > 0 for code in WEAPONS)),
        _item('production', 'Samodzielna produkcja każdego rodzaju broni', len(facts['producible']) == len(WEAPONS) and facts['nuclear_producible']),
        _item('bases', '5 baz na 2 obcych kontynentach', foreign >= 5 and len(continents) >= 2),
        _item('gdp_top3', 'PKB w pierwszej trójce świata', ranking.get('gdp_rank', 99) <= 3),
        _item('training', 'Wyszkolenie każdego rodzaju sił > 600', all(value > 600 for value in facts['training'])),
        _item('rail', 'Kolej: ≥ 50% miast', _rail(facts)),
        _item('airports', 'Co najmniej 2 lotniska', facts['airports'] >= 2),
        _item('ports', 'Co najmniej 2 porty', facts['ports'] >= 2),
        _item('landing', 'Technologia desantu morskiego', facts['naval_landing']),
        _item('satellite', 'Własny satelita szpiegowski', facts['satellite']),
    ]


def continental_checks(facts, ranking):
    same = sum(1 for _, continent in facts['bases_abroad'] if continent is not None and continent == facts['continent'])
    return [
        _item('army', 'Największa armia na kontynencie', ranking.get('army_top')),
        _item('bases', 'Bazy w innych państwach kontynentu', same >= 1),
        _item('training', 'Najlepiej wyszkolona armia na kontynencie', ranking.get('trained_top')),
        _item('gdp', 'Najwyższe PKB na kontynencie', ranking.get('gdp_top')),
        _item('rail', 'Kolej: ≥ 50% miast', _rail(facts)),
        _item('airport', 'Co najmniej 1 lotnisko', facts['airports'] >= 1),
        _item('port', 'Co najmniej 1 port', facts['ports'] >= 1),
        _item('no_hegemon', 'Brak hegemona na kontynencie', not ranking.get('hegemon_on_continent')),
    ]


def regional_checks(facts, ranking):
    return [
        _item('gdp', 'Najwyższe PKB wśród sąsiadów', ranking.get('neighbors_gdp')),
        _item('army', 'Największa armia wśród sąsiadów', ranking.get('neighbors_army')),
        _item('rail', 'Kolej: ≥ 50% miast', _rail(facts)),
        _item('airport', 'Co najmniej 1 lotnisko', facts['airports'] >= 1),
        _item('production', 'Produkcja co najmniej 2 rodzajów uzbrojenia', len(facts['producible']) + int(facts['nuclear_producible']) >= 2),
        _item('training', 'Wyszkolenie wyższe niż u sąsiadów', ranking.get('neighbors_training')),
    ]


def significant_checks(facts, ranking):
    holdings = facts['holdings']
    weapons, resources = ranking.get('exports', (set(), set()))
    mined = ranking.get('mined', set())
    return [
        _item('arms_export', 'Produkcja i eksport uzbrojenia', bool(weapons & facts['producible'])),
        _item('resource_export', 'Wydobycie i eksport 3 surowców', len(resources & mined) >= 3),
        _item('rail', 'Kolej: ≥ 50% miast', _rail(facts)),
        _item('loan', 'Udzielona pożyczka', facts['loans_given'] > 0),
        _item('missiles', 'Rakiety krótkiego i średniego zasięgu w użyciu',
              holdings['short_missiles'] > 0 and holdings['medium_missiles'] > 0 and facts['missile_platform']),
        _item('equipment', 'Myśliwce, czołgi i wozy opancerzone', holdings['fighters'] > 0 and holdings['tanks'] > 0 and holdings['armored'] > 0),
        _item('training', 'Średnie wyszkolenie > 280', facts['training_avg'] > 280),
        _item('chips', 'Produkcja chipów prostych i kerbitowych', facts['chips'] == set(CHIPS)),
    ]


CHECKS = {'hegemon': hegemon_checks, 'continental': continental_checks, 'regional': regional_checks, 'significant': significant_checks}


def _met(items):
    return all(item['ok'] for item in items)


def _regional_score(facts):
    """WYM0028 c: rozstrzygnięcie między sąsiadami spełniającymi warunki — wyszkolenie, produkcja, kolej, lotniska."""
    return (facts['training_avg'] / 1000 + (len(facts['producible']) + int(facts['nuclear_producible'])) / (len(WEAPONS) + 1)
            + float(facts['rail_share']) + min(facts['airports'], 10) / 10, facts['gdp'])


def evaluate(session, now, current=None):
    """Kwalifikacja wszystkich suwerennych państw: {państwo: {'qualified': kod, 'details': {status: [warunki]}}}.

    `current` — {państwo: bieżący kod statusu} (status z okresu zwłoki nadal wyklucza innych, np. hegemon na kontynencie)."""
    from game.paga2.geography import World
    current = current if current is not None else all_statuses(session)
    countries = _sovereign_countries(session)
    facts = {country: _facts(session, country, info, now) for country, info in countries.items()}
    since = {}
    if ready(session):
        since = dict(session.execute(select(GeoStatus.panstwo_id, GeoStatus.since)).all())
    graph = World(session).country_graph()
    ordered = sorted(facts, key=lambda c: (-facts[c]['gdp'], c))
    gdp_rank = {country: index + 1 for index, country in enumerate(ordered)}
    by_continent = {}
    for country, item in facts.items():
        by_continent.setdefault(item['continent'], []).append(country)

    def top(country, key):
        group = by_continent.get(facts[country]['continent'], [])
        value = facts[country][key]
        return value > 0 and all(value > facts[other][key] for other in group if other != country)

    result = {}
    # 1) Hegemoni.
    for country in facts:
        result[country] = {'details': {}, 'qualified': 'peripheral'}
        items = hegemon_checks(facts[country], {'gdp_rank': gdp_rank[country]})
        result[country]['details']['hegemon'] = items
        if _met(items):
            result[country]['qualified'] = 'hegemon'
    hegemon_continents = {facts[c]['continent'] for c in facts if result[c]['qualified'] == 'hegemon' or current.get(c) == 'hegemon'}
    # 2) Potęgi kontynentalne (jedna na kontynent; przy remisie — wyższe PKB, WYM0027 c).
    candidates = {}
    for country in facts:
        ranking = {'army_top': top(country, 'army_size'), 'trained_top': top(country, 'trained_army'), 'gdp_top': top(country, 'gdp'),
                   'hegemon_on_continent': facts[country]['continent'] in hegemon_continents and result[country]['qualified'] != 'hegemon' and current.get(country) != 'hegemon'}
        items = continental_checks(facts[country], ranking)
        result[country]['details']['continental'] = items
        if result[country]['qualified'] == 'peripheral' and _met(items):
            candidates.setdefault(facts[country]['continent'], []).append(country)
    for continent, group in candidates.items():
        winner = max(group, key=lambda c: (facts[c]['gdp'], -c))
        result[winner]['qualified'] = 'continental'
    upper = {c for c in facts if result[c]['qualified'] in ('hegemon', 'continental') or current.get(c) in ('hegemon', 'continental')}
    # 3) Potęgi regionalne — porównanie z sąsiadami lądowymi (bez sąsiadów-potęg kontynentalnych i hegemonów).
    regional = []
    for country in facts:
        neighbors = [n for n in graph.get(country, []) if n in facts]
        considered = [n for n in neighbors if n not in upper]
        ranking = {
            'neighbors_gdp': bool(neighbors) and all(facts[country]['gdp'] > facts[n]['gdp'] for n in considered),
            'neighbors_army': bool(neighbors) and all(facts[country]['army_size'] > facts[n]['army_size'] for n in considered),
            'neighbors_training': bool(neighbors) and (not considered or facts[country]['training_avg'] > sum(facts[n]['training_avg'] for n in considered) / len(considered)),
        }
        items = regional_checks(facts[country], ranking)
        result[country]['details']['regional'] = items
        if result[country]['qualified'] == 'peripheral' and _met(items):
            regional.append(country)
    regional_set = set(regional)
    for country in sorted(regional, key=lambda c: _regional_score(facts[c]), reverse=True):
        if country in regional_set:
            regional_set.difference_update(n for n in graph.get(country, []) if n != country)
    for country in regional_set:
        result[country]['qualified'] = 'regional'
    # 4) Państwa znaczące.
    for country in facts:
        ranking = {'exports': _exports(session, country, since.get(country)), 'mined': _mined(session, country, now)}
        items = significant_checks(facts[country], ranking)
        result[country]['details']['significant'] = items
        if result[country]['qualified'] == 'peripheral' and _met(items):
            result[country]['qualified'] = 'significant'
    for country in facts:
        result[country]['facts'] = {'gdp': facts[country]['gdp'], 'gdp_rank': gdp_rank[country], 'continent': facts[country]['continent'],
                                    'army_size': facts[country]['army_size'], 'training_avg': round(facts[country]['training_avg'], 1),
                                    'rail_share': str(facts[country]['rail_share'].quantize(Decimal('0.01'))) if facts[country]['cities'] else '0',
                                    'airports': facts[country]['airports'], 'ports': facts[country]['ports']}
    return result


# ───────────────────────────── zmiany statusu ─────────────────────────────

def transition(row_status, qualified, grace_period, ordinal):
    """Czysta reguła WYM0024 d: (nowy status, nowy grace_period, rodzaj zmiany | None).

    Awans — od razu. Niespełnianie warunków — zwłoka GRACE_PERIODS okresów budżetowych od okresu, w którym zaczęła się;
    po niej status spada do poziomu, którego warunki państwo spełnia."""
    if LEVEL[qualified] > LEVEL[row_status]:
        return qualified, None, 'promotion'
    if LEVEL[qualified] == LEVEL[row_status]:
        return row_status, None, None
    if grace_period is None:
        return row_status, ordinal, None
    if ordinal - grace_period >= GRACE_PERIODS:
        return qualified, None, 'demotion'
    return row_status, grace_period, None


def _owner(session, country):
    from game.paga_ai_actor import country_user_id
    try:
        return country_user_id(session, country)
    except Exception:
        return None


def _player(session, country):
    """Gracz (człowiek) zarządzający państwem — adresat okna awansu."""
    from game.models import GamePlayerCountry
    return session.scalar(select(GamePlayerCountry.user_id).where(GamePlayerCountry.panstwo_id == country))


def _publish(session, country, name, old, new, kind, now):
    """Wydarzenie ze świata (pasek wiadomości, gazeta) i powiadomienie gracza (WYM0025)."""
    from models import Zdarzenie
    from game.forum_models import GameNotification
    if kind == 'promotion':
        text = f'{name} awansuje w hierarchii światowej — nowy status geopolityczny: {label(new).lower()} (wcześniej: {label(old).lower()}).'
        own = f'Status geopolityczny: Twoje państwo uzyskało status „{label(new)}”.'
    else:
        text = f'{name} traci pozycję na arenie międzynarodowej — status geopolityczny obniżony z „{label(old).lower()}” do „{label(new).lower()}”.'
        own = f'Status geopolityczny: Twoje państwo zostało zdegradowane ze statusu „{label(old)}” do „{label(new)}”, bo przez dwa okresy budżetowe nie spełniało jego warunków.'
    event = Zdarzenie(zdarzenie_typ=EVENT_TYPE, zdarzenie_kategoria='polityczne', panstwo_id=country, opis_wygenerowany=text,
                      data_entenda=now, data_rzeczywista=datetime.now(), skala=LEVEL[new] if kind == 'promotion' else LEVEL[old],
                      status='aktywne', effect_applied=True, ilosc_ofiar=0)
    session.add(event)
    session.flush()
    user = _owner(session, country)
    if user is not None:
        session.add(GameNotification(user_id=user, notification_type='SYSTEM', system_text=own[:1000], created_at=utc_now()))
    return event.zdarzenie_id, _player(session, country)


def warning_text(old, qualified, grace_period, ordinal):
    left = GRACE_PERIODS - (ordinal - grace_period)
    return (f'Status geopolityczny: Twoje państwo nie spełnia już warunków statusu „{label(old)}”. Jeśli nie odzyska ich w ciągu '
            f'{left} {"okresu budżetowego" if left == 1 else "okresów budżetowych"}, status zostanie obniżony do „{label(qualified)}”.')


def settle(session, now, evaluation=None):
    """Przelicza statusy i zapisuje zmiany. Zwraca listę zmian [(państwo, stary, nowy, rodzaj)]."""
    from game.forum_models import GameNotification
    if not ready(session):
        return []
    rows = {row.panstwo_id: row for row in session.scalars(select(GeoStatus).order_by(GeoStatus.panstwo_id).with_for_update())}
    evaluation = evaluation if evaluation is not None else evaluate(session, now, {c: r.status for c, r in rows.items()})
    ordinal = period_ordinal(now)
    changes = []
    for country, data in sorted(evaluation.items()):
        qualified = data['qualified']
        row = rows.get(country)
        details = {'checks': data['details'], 'facts': data.get('facts', {})}
        if row is None:
            # Pierwsze przeliczenie: status przyznany bez wydarzenia w świecie; gracz zobaczy okno, jeśli status jest wyższy niż peryferyjny.
            row = GeoStatus(panstwo_id=country, status=qualified, qualified=qualified, since=now, details=details, checked_at=now, updated_at=utc_now())
            session.add(row)
            if qualified != 'peripheral':
                session.add(GeoStatusChange(panstwo_id=country, old_status=None, new_status=qualified, kind='initial', game_at=now, user_id=_player(session, country)))
            continue
        new, grace, kind = transition(row.status, qualified, row.grace_period, ordinal)
        if grace is not None and row.grace_period is None:
            user = _owner(session, country)
            if user is not None:
                session.add(GameNotification(user_id=user, notification_type='SYSTEM', system_text=warning_text(row.status, qualified, grace, ordinal), created_at=utc_now()))
        row.qualified = qualified
        row.details = details
        row.checked_at = now
        row.grace_period = grace
        row.grace_since = (row.grace_since or now) if grace is not None else None
        if kind:
            from models import Panstwo
            name = session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID == country)) or 'Państwo'
            event_id, user = _publish(session, country, name, row.status, new, kind, now)
            session.add(GeoStatusChange(panstwo_id=country, old_status=row.status, new_status=new, kind=kind, game_at=now, event_id=event_id, user_id=user))
            changes.append((country, row.status, new, kind))
            row.status = new
            row.since = now
        row.updated_at = utc_now()
    # WYM0027: jedna potęga kontynentalna na kontynent — nowa potęga odbiera status poprzedniej (ta nie spełnia już warunku).
    _resolve_continental(session, rows, evaluation, now, changes)
    # Państwa, które przestały istnieć lub utraciły suwerenność — status peryferyjny bez wydarzenia.
    for country, row in rows.items():
        if country not in evaluation and row.status != 'peripheral':
            row.status = row.qualified = 'peripheral'
            row.grace_period = row.grace_since = None
            row.since = now
    # WYM0033 (decyzja 3 Dec 2026): sankcje wygasają, gdy nakładający straci status hegemona / potęgi kontynentalnej.
    if changes:
        session.flush()
        from game.sanctions import revoke_lost
        revoke_lost(session, now)
    return changes


def _resolve_continental(session, rows, evaluation, now, changes):
    from models import Panstwo
    holders = {}
    for country, row in rows.items():
        if row.status == 'continental' and country in evaluation:
            holders.setdefault(evaluation[country].get('facts', {}).get('continent'), []).append(country)
    for continent, group in holders.items():
        if len(group) < 2:
            continue
        keep = [c for c in group if evaluation[c]['qualified'] == 'continental'] or [max(group, key=lambda c: evaluation[c]['facts'].get('gdp', 0))]
        for country in group:
            if country in keep[:1]:
                continue
            row = rows[country]
            new = evaluation[country]['qualified'] if LEVEL[evaluation[country]['qualified']] < LEVEL['continental'] else 'regional'
            name = session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID == country)) or 'Państwo'
            event_id, user = _publish(session, country, name, row.status, new, 'demotion', now)
            session.add(GeoStatusChange(panstwo_id=country, old_status=row.status, new_status=new, kind='demotion', game_at=now, event_id=event_id, user_id=user))
            changes.append((country, row.status, new, 'demotion'))
            row.status = new
            row.since = now
            row.grace_period = row.grace_since = None


def run_tick(app):
    """Harmonogram: przeliczenie statusów (odczyt poza blokadą, zapis w jednej transakcji)."""
    from sqlalchemy.orm import Session
    from game.finance_service import game_now
    with app.app_context():
        with Session(db.engine) as session:
            if not ready(session):
                return []
        with Session(db.engine) as session, session.begin():
            return settle(session, game_now())


# ───────────────────────────── widok gracza ─────────────────────────────

def view(session, country_id):
    """Status, warunki i przywileje państwa — dla paska ścieżki do hegemonii (WYM0034) i panelu bocznego."""
    row = session.get(GeoStatus, country_id) if ready(session) and country_id else None
    code = row.status if row else 'peripheral'
    checks = ((row.details or {}).get('checks') or {}) if row else {}
    path = []
    for status in ORDER:
        reached = LEVEL[code] >= LEVEL[status]
        conditions = checks.get(status, [])
        path.append({'code': status, 'label': label(status), 'reached': reached, 'current': code == status, 'icon': STATUSES[status]['icon'],
                     'hint': PATH_HINTS[status], 'met': sum(1 for item in conditions if item['ok']), 'total': len(conditions),
                     'conditions': conditions, 'privileges': STATUSES[status]['privileges']})
    warning = None
    if row is not None and row.grace_period is not None:
        warning = {'qualified': label(row.qualified), 'periods_left': max(0, GRACE_PERIODS - (period_ordinal(row.checked_at or row.since) - row.grace_period))}
    return {'code': code, 'label': label(code), 'level': LEVEL[code], 'path': path, 'warning': warning, 'icon': STATUSES[code]['icon'],
            'privileges': STATUSES[code]['privileges']}


# Krótki opis pod kulą ścieżki (WYM0034 a.v).
PATH_HINTS = {
    'peripheral': 'Status wyjściowy',
    'significant': 'Eksport uzbrojenia i surowców',
    'regional': 'Najwyższe PKB wśród sąsiadów',
    'continental': 'Najwyższe PKB na kontynencie',
    'hegemon': 'PKB w pierwszej trójce świata',
}


def pending_promotion(session, user_id):
    """WYM0034 b: najnowszy awans gracza, którego okna jeszcze nie widział (także sprzed logowania)."""
    if user_id is None or not ready(session):
        return None
    change = session.scalar(select(GeoStatusChange).where(GeoStatusChange.user_id == user_id, GeoStatusChange.seen_at.is_(None),
                                                         GeoStatusChange.kind.in_(('initial', 'promotion'))).order_by(GeoStatusChange.id.desc()).limit(1))
    if change is None:
        return None
    spec = STATUSES[change.new_status]
    return {'id': change.id, 'code': change.new_status, 'label': spec['label'], 'icon': spec['icon'], 'privileges': spec['privileges']}


def mark_seen(session, user_id):
    """Zamyka wszystkie oczekujące okna awansu gracza."""
    if not ready(session):
        return 0
    rows = list(session.scalars(select(GeoStatusChange).where(GeoStatusChange.user_id == user_id, GeoStatusChange.seen_at.is_(None)).with_for_update()))
    for row in rows:
        row.seen_at = utc_now()
    return len(rows)
