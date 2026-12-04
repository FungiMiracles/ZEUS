"""Kolej (19 Nov 2026): technologie, czas budowy, bonus budżetowy, ludność połączona koleją, wydatki infrastruktury i PAGA2."""
import unittest
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import patch
from sqlalchemy import text
from extensions import db
from models import Miasto
from game.rail_models import RailLine, RailExpense
from game import rail
from test_game_military import MilitaryFixture, NOW


class RailRulesTests(unittest.TestCase):
    def test_technologies(self):
        from game.industry_catalog import TECHNOLOGIES
        from game.research_timing import DURATION_DAYS
        hubs, line = TECHNOLOGIES['national_hubs'], TECHNOLOGIES['rail_transport']
        self.assertEqual((hubs['cost'], hubs['parent'], DURATION_DAYS['national_hubs']), (50, 'method', 14))
        self.assertEqual((line['cost'], line['parent'], DURATION_DAYS['rail_transport']), (100, 'national_hubs', 21))   # 22 Nov 2026: 200 → 100 pkt
        from game.research import technology_layout
        self.assertIn('rail_transport', technology_layout()['positions'])

    def test_build_days_cut_remainder(self):
        self.assertEqual(rail.build_days(Decimal('230')), 4)
        self.assertEqual(rail.build_days(Decimal('49.9')), 1)
        self.assertEqual(rail.build_days(Decimal('50')), 1)
        self.assertEqual(rail.build_days(Decimal('100')), 2)

    def test_price(self):
        self.assertEqual(rail.PRICE_PER_KM, Decimal('4000000'))   # 29 Nov 2026 (22 Nov 2026: 2,5 mln)

    def test_bonus_formula(self):
        # PKB per capita 30 000 × 0,01 × 5,5 mln połączonych = 1,65 MLD
        self.assertEqual(rail.bonus(Decimal('300000000000'), 10_000_000, 5_500_000), Decimal('1650000000.00'))
        self.assertEqual(rail.bonus(Decimal('1'), 0, 10), Decimal('0.00'))
        # 19 Nov 2026: × średnia infrastruktura kolejowa / 100 (65 → × 0,65)
        self.assertEqual(rail.bonus(Decimal('300000000000'), 10_000_000, 5_500_000, 65), Decimal('1072500000.00'))
        self.assertEqual(rail.bonus(Decimal('300000000000'), 10_000_000, 5_500_000, 0), Decimal('0.00'))

    def test_budget_includes_rail_income(self):
        from game.finance_service import calculate_budget
        from game.finance_service import EXPENDITURE_CODES
        shares = {code: 0 for code in EXPENDITURE_CODES}
        shares[EXPENDITURE_CODES[0]] = 50
        shares['reserve'] = 50
        base = calculate_budget(Decimal('300000000000'), 10_000_000, Decimal('100'), 10, 10, shares)
        with_rail = calculate_budget(Decimal('300000000000'), 10_000_000, Decimal('100'), 10, 10, shares, rail_population=5_500_000)
        self.assertEqual(base['rail_income'], 0)
        self.assertEqual(with_rail['rail_income'], Decimal('1650000000.00'))
        lower = calculate_budget(Decimal('300000000000'), 10_000_000, Decimal('100'), 10, 10, shares, rail_population=5_500_000, rail_infrastructure=Decimal('65'))
        self.assertEqual(lower['rail_income'], Decimal('1072500000.00'))
        self.assertEqual(with_rail['budget_total'], with_rail['opening_reserve'] + with_rail['tax_total'] + with_rail['rail_income'] - with_rail['imf_collection'])


class RailCoastRouteTests(unittest.TestCase):
    """19 Nov 2026: gdy prosta trasa przecina wodę (zatoka), tor biegnie po lądzie wzdłuż wybrzeża."""

    def features(self):
        # ląd w kształcie litery U: zatoka (woda) między ramionami x∈(2,8), y>2
        ring = [[0, 0], [10, 0], [10, 10], [8, 10], [8, 2], [2, 2], [2, 10], [0, 10], [0, 0]]
        return [{'owner': 1, 'geometry': {'type': 'Polygon', 'coordinates': [ring]}, 'bounds': (0, 0, 10, 10)}]

    def test_route_goes_around_the_bay(self):
        from shapely.geometry import LineString, Polygon
        features = self.features()
        a = {'name': 'A', 'point': [1, 9]}
        b = {'name': 'B', 'point': [9, 9]}
        path = rail._route(features, a, b, km_per_unit=1)
        land = Polygon(features[0]['geometry']['coordinates'][0]).buffer(.2)
        self.assertTrue(land.covers(LineString(path)), path)
        self.assertGreater(rail.path_length(path), 20)          # wokół zatoki, nie 8 jednostek na wprost
        self.assertEqual((path[0], path[-1]), ([1, 9], [9, 9]))

    def test_partition_skips_pieces_over_water(self):
        """19 Nov 2026 (Saint Mona – Harffa): odcinek poza lądem nie przerywa podziału kosztów między państwa."""
        a = {'owner': 1, 'geometry': {'type': 'Polygon', 'coordinates': [[[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]]}, 'bounds': (0, 0, 10, 10)}
        b = {'owner': 2, 'geometry': {'type': 'Polygon', 'coordinates': [[[10, 0], [20, 0], [20, 10], [10, 10], [10, 0]]]}, 'bounds': (10, 0, 20, 10)}
        parts = rail.partition([[-2, 5], [5, 5], [15, 5]], [a, b])      # start 2 jednostki nad wodą (port)
        self.assertEqual([p['countryId'] for p in parts], [1, 2])
        self.assertEqual(rail.path_length(parts[0]['path']), 10)

    def test_separate_islands_are_rejected(self):
        from game.finance_service import FinanceError
        island = lambda x: {'owner': 1, 'geometry': {'type': 'Polygon', 'coordinates': [[[x, 0], [x + 2, 0], [x + 2, 2], [x, 2], [x, 0]]]}, 'bounds': (x, 0, x + 2, 2)}
        with self.assertRaises(FinanceError):
            rail._route([island(0), island(10)], {'name': 'A', 'point': [1, 1]}, {'name': 'B', 'point': [11, 1]}, km_per_unit=1)


class RailDataTests(MilitaryFixture):
    def setUp(self):
        super().setUp()
        for model in (RailLine, RailExpense):
            model.__table__.create(db.engine, checkfirst=True)
        db.session.add_all([Miasto(miasto_id=11, miasto_nazwa='A', panstwo_id=1, miasto_populacja=1_000_000, czy_na_mapie='TAK'),
                            Miasto(miasto_id=12, miasto_nazwa='B', panstwo_id=1, miasto_populacja=3_000_000, czy_na_mapie='TAK'),
                            Miasto(miasto_id=13, miasto_nazwa='C', panstwo_id=1, miasto_populacja=1_500_000, czy_na_mapie='TAK'),
                            Miasto(miasto_id=14, miasto_nazwa='D', panstwo_id=1, miasto_populacja=9_000_000, czy_na_mapie='TAK'),
                            Miasto(miasto_id=21, miasto_nazwa='X', panstwo_id=2, miasto_populacja=7_000_000, czy_na_mapie='TAK')])
        db.session.commit()

    def line(self, a, b, status='ACTIVE', ready=-1, partner=None, key=None):
        row = RailLine(initiator_id=1, partner_id=partner, city_a_id=a, city_b_id=b, path=[[0, 0], [1, 1]], distance_km=100, cost=600000000,
                       shares={'1': {'countryId': 1, 'distanceKm': '100', 'cost': '600000000'}}, build_days=2, status=status,
                       starts_at=NOW - timedelta(days=3), ready_at=NOW + timedelta(days=ready), request_id=key or f'{a}-{b}-{status}')
        db.session.add(row); db.session.commit(); return row

    def test_connected_population_counts_completed_lines_and_each_city_once(self):
        self.line(11, 12); self.line(12, 13)                 # A–B–C: 1 + 3 + 1,5 mln (B raz)
        self.line(13, 14, ready=+5)                          # w budowie — D się nie liczy
        self.line(14, 11, status='PENDING', key='p')         # wniosek — nie liczy się
        self.line(11, 21, partner=2, key='x')                # linia do sąsiada: liczy się tylko własne miasto A
        with patch('game.rail.controlled_ids', side_effect=lambda s, c: [c]):
            # 22 Nov 2026: sieć połączona z siecią sąsiada — +10% za każde obce państwo w sieci
            self.assertEqual(rail.network_partners(db.session, 1, NOW), {2})
            self.assertEqual(rail.connected_population(db.session, 1, NOW), 6_050_000)
            self.assertEqual(rail.connected_population(db.session, 2, NOW), 7_700_000)

    def test_network_without_foreign_cities_has_no_partner_bonus(self):
        self.line(11, 12)
        with patch('game.rail.controlled_ids', side_effect=lambda s, c: [c]):
            self.assertEqual(rail.network_partners(db.session, 1, NOW), set())
            self.assertEqual(rail.connected_population(db.session, 1, NOW), 4_000_000)

    def test_only_largest_coherent_network_counts(self):
        # 20 Nov 2026: odcinki A–B i C–D nie tworzą sieci — liczy się tylko większa z nich (C–D: 1,5 + 9 mln)
        self.line(11, 12); self.line(13, 14)
        with patch('game.rail.controlled_ids', side_effect=lambda s, c: [c]):
            self.assertEqual(rail.connected_population(db.session, 1, NOW), 10_500_000)
            self.assertEqual(rail.network(db.session, 1, NOW)[0], {13, 14})
            self.line(12, 13, key='bc')                      # B–C łączy oba odcinki w jedną sieć A–B–C–D
            self.assertEqual(rail.connected_population(db.session, 1, NOW), 14_500_000)

    def test_wiki_network_summary(self):
        # 20 Nov 2026: strona państwa w WIKI — linie państwa, budowy i spójna sieć
        self.line(11, 12); self.line(13, 14, ready=+5); self.line(11, 21, partner=2, key='x')
        points = {11: [0, 0], 12: [1, 0], 13: [2, 0], 14: [3, 0], 21: [4, 0]}
        with patch('game.rail.controlled_ids', side_effect=lambda s, c: [c]), \
             patch('game.military_geography.city_point', side_effect=points.get), patch('game.rail._multiplier', return_value=12), patch('game.rail.game_now', return_value=NOW):
            data = rail.wiki_network(db.session, 1)
            self.assertEqual({k: data['summary'][k] for k in ('lines', 'completed', 'building', 'international', 'networkCities')},
                             {'lines': 3, 'completed': 2, 'building': 1, 'international': 1, 'networkCities': 2})
            self.assertEqual(data['summary']['networkPopulation'], 4_000_000)
            self.assertEqual({c['id'] for c in data['cities'] if c['inNetwork']}, {11, 12})   # miasto sąsiada — tylko węzeł
            self.assertEqual(rail.wiki_network(db.session, 2)['summary']['lines'], 1)     # współfinansowana linia sąsiada

    def test_network_through_neighbour_city(self):
        # A–X i X–D (X — miasto sąsiada): A i D w jednej sieci, ludność X się nie liczy
        self.line(11, 21, partner=2, key='ax'); self.line(21, 14, partner=2, key='xd'); self.line(12, 13, key='bc')
        with patch('game.rail.controlled_ids', side_effect=lambda s, c: [c]):
            self.assertEqual(rail.connected_population(db.session, 1, NOW), 11_000_000)   # 22 Nov 2026: +10% za sieć sąsiada (X)

    def test_infrastructure_balance_includes_rail_expenses(self):
        from game.budget_transfers import infrastructure_balance
        from game.finance_models import StateBudget
        db.session.execute(text("INSERT INTO game_state_budget_allocations (id,budget_id,category_code,amount) VALUES (2,1,'infrastructure',1000000000)"))
        db.session.commit()
        budget = db.session.get(StateBudget, 1)
        before = infrastructure_balance(db.session, budget)[1]
        line = self.line(11, 12)
        db.session.add(RailExpense(line_id=line.id, panstwo_id=1, budget_id=1, amount=Decimal('250000000'))); db.session.commit()
        self.assertEqual(before - infrastructure_balance(db.session, budget)[1], Decimal('250000000'))


class Paga2RailTests(unittest.TestCase):
    def setUp(self):
        # 30 Nov 2026 (WYM0008): sprawdzanie energii przed budową (game.paga2.planner.energy_first) testuje test_energy_game0001;
        # tutaj — reguły opłacalności przy wystarczającej energii.
        p = patch('game.paga2.rail.energy_first', return_value=(True, []));p.start();self.addCleanup(p.stop)

    def ctx(self, relation='Neutralne', war=False, available=5e9):
        return NS(country_id=2, traits={'fiscal_conservatism': 50},
                  situation={'relations': {1: {'relation_label': relation}}, 'at_war': [1] if war else []},
                  available=lambda sector: available)

    def screen(self):
        return {'available': True, 'lines': [{'id': 7, 'awaitingMe': True, 'initiatorId': 1, 'initiator': 'A', 'cityAName': 'a', 'cityBName': 'b',
                                             'shares': {'2': {'cost': '1000000000'}}, 'status': 'PENDING'}]}

    def test_cofinancing_decision(self):
        from game.paga2.rail import decision_options
        self.assertEqual(decision_options(self.ctx(), self.screen())[0].action, 'RAIL_ACCEPT')
        self.assertEqual(decision_options(self.ctx('Wrogie'), self.screen())[0].action, 'RAIL_REJECT')
        self.assertEqual(decision_options(self.ctx(war=True), self.screen())[0].action, 'RAIL_REJECT')
        self.assertEqual(decision_options(self.ctx(available=1e8), self.screen())[0].action, 'RAIL_REJECT')
        option = decision_options(self.ctx(), self.screen())[0]
        self.assertTrue(option.payload['required']); self.assertEqual(option.cost, 0)

    def test_decisions_without_own_technology_and_in_immediate_runs(self):
        from game.paga2.rail import propose
        ctx = self.ctx(); ctx.mode = 'IMMEDIATE'
        screen = {**self.screen(), 'available': False}
        ctx.screen = lambda name: {'data': screen}
        self.assertEqual([o.action for o in propose(ctx)], ['RAIL_ACCEPT'])

    def test_route_through_intermediate_city_is_split(self):
        from game.paga2.rail import staged_quote
        a = {'id': 1, 'name': 'A', 'own': True, 'population': 1, 'point': [0, 0]}
        b = {'id': 2, 'name': 'B', 'own': True, 'population': 1, 'point': [50, 5]}
        c = {'id': 3, 'name': 'C', 'own': True, 'population': 1, 'point': [100, 0]}
        screen = {'kmPerUnit': 1, 'cities': [a, b, c], 'lines': []}
        calls = []
        def call(path, json=None, **kw):
            calls.append((json['city_a'], json['city_b']))
            target = {1: a, 2: b, 3: c}[json['city_b']]
            return 200, {'path': [a['point'], target['point']], 'partnerId': None, 'cost': '1', 'distanceKm': '1'}
        ctx = self.ctx(); ctx.call = call
        quote, target = staged_quote(ctx, screen, a, c)
        self.assertEqual(target['id'], 2)                    # A→C przechodzi obok B (5 km) → najpierw A→B
        self.assertEqual(calls, [(1, 3), (1, 2)])

    def test_city_within_50_km_in_the_middle_is_on_the_way_but_not_near_the_ends(self):
        """28 Nov 2026: próg 50 km; miasto obok końca trasy albo wymagające dużego objazdu nie jest „po drodze”."""
        from game.paga2.rail import on_the_way
        a = {'point': [0, 0]}; c = {'point': [300, 0]}; path = [[0, 0], [300, 0]]
        self.assertTrue(on_the_way(a, c, {'point': [150, 45]}, path, 1))      # środek, 45 km od toru, objazd ~4%
        self.assertFalse(on_the_way(a, c, {'point': [150, 60]}, path, 1))     # dalej niż 50 km
        self.assertFalse(on_the_way(a, c, {'point': [15, 40]}, path, 1))      # obok początku trasy (5%)
        self.assertFalse(on_the_way(a, c, {'point': [295, 30]}, path, 1))     # obok końca trasy
        short = {'point': [60, 0]}
        self.assertFalse(on_the_way(a, short, {'point': [30, 45]}, [[0, 0], [60, 0]], 1))   # objazd ×1,8 na krótkiej linii

    def test_build_candidates_prefer_populous_unconnected_cities(self):
        from game.paga2.rail import candidates
        screen = {'kmPerUnit': 1, 'lines': [], 'cities': [
            {'id': 1, 'name': 'Duże', 'own': True, 'population': 5_000_000, 'point': [0, 0]},
            {'id': 2, 'name': 'Blisko', 'own': True, 'population': 100_000, 'point': [10, 0]},
            {'id': 3, 'name': 'Daleko', 'own': True, 'population': 2_000_000, 'point': [500, 0]},
            {'id': 4, 'name': 'Obce', 'own': False, 'population': 9_000_000, 'point': [5, 0]}]}
        best = candidates(self.ctx(), screen)[0]
        self.assertEqual((best[1]['id'], best[2]['id']), (1, 2))

    def build(self, trade, payback_cost):
        """Linia 1–2 (przyrost sieci 1 mln mieszkańców); koszt dobrany do czasu zwrotu."""
        from game.paga2.rail import build_options
        cities = [{'id': 1, 'name': 'A', 'own': True, 'population': 5_000_000, 'point': [0, 0]},
                  {'id': 2, 'name': 'B', 'own': True, 'population': 1_000_000, 'point': [10, 0]}]
        screen = {'kmPerUnit': 1, 'cities': cities, 'lines': [], 'gdpPerCapita': '100000', 'railInfrastructure': '100'}
        ctx = self.ctx(available=1e15); ctx.traits = {'fiscal_conservatism': 50, 'trade_propensity': trade}
        ctx.call = lambda path, json=None, **kw: (200, {'path': [[0, 0], [10, 0]], 'partnerId': None, 'cost': str(payback_cost), 'distanceKm': '10'})
        return build_options(ctx, screen)

    def test_trade_propensity_extends_accepted_payback_and_raises_score(self):
        # 22 Nov 2026: przyrost sieci 6 mln × 1000 ROI = 6 MLD na cykl; zwrot po 13 cyklach przekracza limit 12 (skłonność 50),
        # ale mieści się w limicie 12 × 1,32 przy skłonności do handlu 90.
        cost = 6e9 * 13
        self.assertEqual(self.build(50, cost), [])
        option = self.build(90, cost)[0]
        self.assertIn('trade_propensity', option.traits)
        cheap = 6e9 * 2
        self.assertGreater(self.build(90, cheap)[0].base, self.build(20, cheap)[0].base)

    def test_paga2_requests_international_line_to_friendly_neighbour(self):
        # 22 Nov 2026: PAGA2 sama występuje z wnioskiem o współfinansowanie linii do sąsiada (premia +10% dochodów z kolei).
        from game.paga2.rail import international_options
        cities = [{'id': 1, 'name': 'A', 'own': True, 'countryId': 2, 'population': 5_000_000, 'point': [0, 0]},
                  {'id': 9, 'name': 'Obce', 'own': False, 'countryId': 1, 'population': 1, 'point': [30, 0]},
                  {'id': 8, 'name': 'Wrogie', 'own': False, 'countryId': 3, 'population': 1, 'point': [10, 0]}]
        screen = {'cities': cities, 'networkCities': [1], 'neighbors': [1, 3], 'lines': [], 'bonus': '10000000000', 'networkPartners': [], 'countries': {'1': 'Sąsiad'}}
        ctx = self.ctx(available=1e15); ctx.traits = {'fiscal_conservatism': 50, 'trade_propensity': 80}
        ctx.situation = {'relations': {1: {'relation_label': 'Przyjazne'}, 3: {'relation_label': 'Wrogie'}}, 'at_war': []}
        calls = []
        def call(path, json=None, **kw):
            calls.append(json['city_b'])
            return 200, {'partnerId': 1, 'cost': '4000000000', 'distanceKm': '30', 'shares': {'2': {'cost': '2000000000'}}}
        ctx.call = call
        [option] = international_options(ctx, screen)
        self.assertEqual((option.action, option.target, option.cost, calls), ('RAIL_INTERNATIONAL', 1, 2e9, [9]))   # tylko przyjazny sąsiad, nasz udział
        self.assertTrue(option.payload['fast_payback'], 'gain 1 MLD per cycle, own share 2 MLD — payback 2 cycles')
        screen['lines'] = [{'own': True, 'partnerId': 1, 'status': 'PENDING'}]
        self.assertEqual(international_options(ctx, screen), [], 'one pending request at a time')
        # 29 Nov 2026: sąsiad bez gracza i bez PAGA nie może przyjąć współfinansowania (gra odrzucała 1848 takich wniosków w 3 dni)
        screen['lines'] = []; screen['cofinanceNeighbors'] = [3]
        self.assertEqual(international_options(ctx, screen), [])

    def international(self, savings=0.0, share_cost='2000000000', partners=(), bonus='0', available=1e10):
        """4 Dec 2026: państwo bez obcego partnera w sieci (pierwsze połączenie z zagranicą), bez własnej sieci kolejowej."""
        from game.paga2.rail import international_options
        cities = [{'id': 1, 'name': 'A', 'own': True, 'countryId': 2, 'population': 5_000_000, 'point': [0, 0]},
                  {'id': 9, 'name': 'Obce', 'own': False, 'countryId': 1, 'population': 1, 'point': [30, 0]}]
        screen = {'cities': cities, 'networkCities': [1] if partners else [], 'neighbors': [1], 'lines': [], 'bonus': bonus, 'networkPartners': list(partners),
                  'countries': {'1': 'Sąsiad'}}
        ctx = self.ctx(available=available); ctx.traits = {'fiscal_conservatism': 50, 'trade_propensity': 50}
        ctx.situation = {'relations': {1: {'relation_label': 'Przyjazne'}}, 'at_war': []}
        ctx.call = lambda path, json=None, **kw: (200, {'partnerId': 1, 'cost': '4000000000', 'distanceKm': '30', 'shares': {'2': {'cost': share_cost}}})
        with patch('game.paga2.rail.trade_savings', return_value=(savings, None)), patch('game.paga2.rail.cut_off', return_value=False):
            return international_options(ctx, screen)

    def test_first_foreign_rail_link_is_requested_even_without_own_network(self):
        # 4 Dec 2026: handel koleją jest tańszy (bez opłat MFW i portowych) — także państwo handlujące przez port buduje kolej
        [option] = self.international(share_cost='2000000000', available=1e10)   # 2 MLD ≤ 30% z 10 MLD
        self.assertEqual(option.action, 'RAIL_INTERNATIONAL')
        self.assertTrue(any('Pierwsze kolejowe połączenie' in note for note in option.notes))
        self.assertEqual(self.international(share_cost='4000000000', available=1e10), [], 'too expensive without measurable savings')

    def test_sea_and_air_trade_costs_count_as_rail_savings(self):
        [option] = self.international(savings=1e9, share_cost='4000000000', available=1e10)   # zwrot po 4 cyklach z oszczędności
        self.assertTrue(option.payload['fast_payback'])
        self.assertTrue(any('1.00 MLD na cykl' in note for note in option.notes))
        # z obcym partnerem w sieci liczy się tylko część oszczędności (30%) i zwykły limit zwrotu
        self.assertTrue(self.international(savings=1e9, share_cost='6000000000', available=1e11))
        self.assertEqual(self.international(savings=1e9, share_cost='6000000000', partners=[5], bonus='1000000000', available=1e11), [])
        self.assertTrue(self.international(savings=1e9, share_cost='3000000000', partners=[5], bonus='1000000000', available=1e11))

    def test_line_to_warehouse_outside_foreign_network_counts_trade_savings(self):
        from game.paga2.rail import build_options
        cities = [{'id': 1, 'name': 'A', 'own': True, 'population': 5_000_000, 'point': [0, 0]},
                  {'id': 2, 'name': 'B', 'own': True, 'population': 1_000_000, 'point': [10, 0]},
                  {'id': 3, 'name': 'Port', 'own': True, 'population': 10_000, 'point': [20, 0]}]
        lines = [{'cityA': 1, 'cityB': 2, 'status': 'ACTIVE', 'own': True, 'completed': True}]
        screen = {'kmPerUnit': 1, 'cities': cities, 'lines': lines, 'gdpPerCapita': '100000', 'railInfrastructure': '100', 'networkPartners': [7]}
        ctx = self.ctx(available=1e15); ctx.traits = {'fiscal_conservatism': 50, 'trade_propensity': 50}
        ctx.call = lambda path, json=None, **kw: (200, {'path': [[20, 0], [10, 0]], 'partnerId': None, 'cost': '20000000000', 'distanceKm': '10'})
        with patch('game.paga2.rail.cut_off', return_value=False):
            with patch('game.paga2.rail.trade_savings', return_value=(0.0, 3)):
                self.assertEqual(build_options(ctx, screen), [], '10 000 residents: payback far beyond the limit')
            with patch('game.paga2.rail.trade_savings', return_value=(5e9, 3)):
                [option] = build_options(ctx, screen)
        self.assertEqual({option.payload['city_a'], option.payload['city_b']}, {2, 3})
        self.assertTrue(any('magazyn z siecią połączoną z zagranicą' in note for note in option.notes))

    def test_fast_payback_transport_ignores_per_action_limit(self):
        from game.paga2.scoring import Option, check_resources
        ctx = NS(available=lambda sector: 100.0, sector_start=lambda sector: 100.0, limits={'per_action': .5, 'per_run': 1.0}, spent={}, stock=lambda r: 0)
        slow = Option(key='a', domain='economy', action='RAIL_BUILD', label='x', cost=60, sector='infrastructure', payload={})
        fast = Option(key='b', domain='economy', action='RAIL_BUILD', label='x', cost=60, sector='infrastructure', payload={'fast_payback': True})
        self.assertIn('Nierozważny', check_resources(slow, ctx))
        self.assertIsNone(check_resources(fast, ctx))

    def test_planner_ranks_transport_technology_by_trade_propensity(self):
        from game.paga2 import planner
        self.assertEqual(planner.PRIORITY_GOALS['trade'][:2], ['tech:rail_transport', 'tech:air_transport'])
        self.assertIn('trade_propensity', planner.goal_traits('tech:rail_transport'))
        self.assertAlmostEqual(planner.TRANSPORT_TRADE_BONUS * (100 - 50) / 50, .15)

    def test_main_network_pure(self):
        population = {1: 10, 2: 10, 3: 5, 4: 30, 5: 1}
        self.assertEqual(rail.main_network([(1, 2), (3, 4)], population), ({3, 4}, 35))
        self.assertEqual(rail.main_network([(1, 2), (3, 4), (2, 3)], population), ({1, 2, 3, 4}, 55))
        self.assertEqual(rail.main_network([(1, 99), (99, 5)], population), ({1, 5, 99}, 11))   # 99 — węzeł sąsiada
        self.assertEqual(rail.main_network([], population), (set(), 0))

    def test_build_candidates_join_main_network(self):
        from game.paga2.rail import candidates, network_gain
        cities = [{'id': 1, 'name': 'A', 'own': True, 'population': 5_000_000, 'point': [0, 0]},
                  {'id': 2, 'name': 'B', 'own': True, 'population': 4_000_000, 'point': [10, 0]},
                  {'id': 3, 'name': 'C', 'own': True, 'population': 1_000_000, 'point': [100, 0]},
                  {'id': 4, 'name': 'D', 'own': True, 'population': 1_000_000, 'point': [110, 0]}]
        screen = {'kmPerUnit': 1, 'cities': cities, 'lines': [{'cityA': 1, 'cityB': 2, 'status': 'ACTIVE'}]}
        self.assertEqual(network_gain(screen, 3, 4), 0)                  # oderwany odcinek C–D nic nie daje
        self.assertEqual(network_gain(screen, 2, 3), 1_000_000)
        for _, city, target, gain in candidates(self.ctx(), screen):
            self.assertIn(target['id'], {1, 2}); self.assertGreater(gain, 0)


class RailQuoteOnRealMapTests(unittest.TestCase):
    """Wycena na prawdziwej mapie i bazie UAT (tylko odczyt) — pomijana bez dostępu do bazy."""

    def test_quote_domestic_line(self):
        try:
            from zeus_app import app
        except Exception as error:
            self.skipTest(str(error))
        from sqlalchemy.orm import Session
        with app.app_context():
            try:
                with Session(db.engine) as session:
                    country = session.execute(text("SELECT panstwo_id FROM miasta WHERE czy_na_mapie='TAK' AND panstwo_id IS NOT NULL GROUP BY panstwo_id HAVING COUNT(*)>=5 ORDER BY panstwo_id LIMIT 1")).scalar()
                    cities = [c for c in rail.city_rows(session, [country]).values()]
                    with patch('game.rail.has_technology', return_value=True), patch('game.rail.require_technology'):
                        for a in cities:
                            for b in cities:
                                if a['id'] >= b['id']:
                                    continue
                                try:
                                    quote = rail.quote(session, country, {'city_a': a['id'], 'city_b': b['id']})
                                except Exception:
                                    continue
                                km = Decimal(quote['distanceKm'])
                                self.assertEqual(Decimal(quote['cost']), (km * rail.PRICE_PER_KM).quantize(Decimal('.01')))
                                self.assertEqual(quote['buildDays'], max(1, int(km // 50)))
                                self.assertIsNone(quote['partnerId'])
                                return
                    self.skipTest('Brak pary miast z trasą lądową.')
            except Exception as error:
                if 'Unknown database' in str(error) or 'no such table' in str(error) or "doesn't exist" in str(error):
                    self.skipTest(str(error))
                raise


if __name__ == '__main__':
    unittest.main()
