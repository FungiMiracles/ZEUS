"""ZEUS-GAME-0001 (30 Nov 2026): pobór energii przez obiekty w państwie — WYM0001, 0002, 0006, 0007, 0008, 0009."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import select
from extensions import db
from models import Region, Miasto
from test_game_commerce import CommerceFixture
from test_game_military import NOW
import test_industry_0011 as industry_fixture   # moduł, nie klasa — inaczej unittest uruchomiłby ponownie IndustryTests
from game.industry_catalog import FACTORIES
from game.industry_models import PowerPlant
from game.research_models import AmmunitionFactory
from game.industry_service import energy_balance, industry_state, idle_energy, settle_industry, change_industry
from game.finance_service import FinanceError
from game.rail_models import RailLine
from game.airport_models import Airport


class EnergyFixture(CommerceFixture):
    """Wspólna fixtura (bez testów) — państwo 1 z technologiami, czas gry NOW, ludność 0, infrastruktura energetyczna 100."""
    operation = industry_fixture.IndustryTests.operation
    add_stock = industry_fixture.IndustryTests.add_stock
    refresh = industry_fixture.IndustryTests.refresh

    def setUp(self):
        super().setUp()
        from game.research_models import ResearchAccount
        from game.industry_catalog import TECHNOLOGIES
        self.app.register_blueprint(__import__('game.infrastructure', fromlist=['infrastructure_bp']).infrastructure_bp)
        self.login(1)
        db.session.add(ResearchAccount(panstwo_id=1, points=10000, ammunition=0, nodes={key: value['cost'] for key, value in TECHNOLOGIES.items()}))
        db.session.commit()
        for target in ['game.research_service.game_now', 'game.research.game_now', 'game.industry_service.game_now', 'game.finance_service.game_now']:
            p = patch(target, return_value=NOW);p.start();self.addCleanup(p.stop)
        for target in ('game.rail.game_now', 'game.airports.game_now'):
            p = patch(target, return_value=NOW);p.start();self.addCleanup(p.stop)
        p = patch('game.industry_service.economy', return_value={'population': 0});p.start();self.addCleanup(p.stop)
        region = db.session.get(Region, 1);region.region_stan_infra_energetycznej = 100;db.session.commit()

    def power(self, kind='solar', count=1):
        for _ in range(count):
            self.operation(category='power', kind=kind)
        self.refresh()
        return Decimal(energy_balance(db.session, 1)['production'])

    def factory_view(self, id):
        with self.app.test_request_context():
            return next(o for o in industry_state(db.session, 1)['objects'] if o['category'] == 'factory' and o['id'] == id)


class EnergyGame0001Tests(EnergyFixture):
    # WYM0001 — połowa poboru (zaokrąglona w dół) dla każdej sprawnej fabryki, która nie produkuje
    def test_idle_factory_draws_half_rounded_down(self):
        id = self.operation(kind='chips')          # zlecenie produkcji, brak surowców → nie produkuje
        self.refresh();factory = db.session.get(AmmunitionFactory, id)
        self.assertEqual(FACTORIES['chips']['levels'][0]['energy'], 35)
        self.assertEqual(idle_energy(factory), Decimal(17), '35 // 2 = 17 (bez miejsc po przecinku, w dół)')
        balance = energy_balance(db.session, 1)
        self.assertEqual(Decimal(balance['consumption']), Decimal(17))
        factory.health = 0;db.session.commit()
        self.assertEqual(idle_energy(factory), 0, 'zniszczona fabryka nie pobiera energii')

    def test_working_factory_draws_full_energy(self):
        production = self.power('solar', 10)
        id = self.operation(kind='interceptor_ammo');self.add_stock('zelazo', 50);self.add_stock('ropa_naftowa', 50)
        balance = energy_balance(db.session, 1)
        self.assertGreaterEqual(production, 30)
        self.assertEqual(Decimal(balance['consumption']), Decimal(30), 'produkująca fabryka — pełny pobór')
        self.assertEqual(self.factory_view(id)['status'], 'pracuje')

    # WYM0002 — automatyczny stan „wstrzymana” i samoczynny powrót do pracy
    def test_factory_without_inputs_is_paused_automatically_and_resumes(self):
        self.power('solar', 10)
        id = self.operation(kind='interceptor_ammo')
        view = self.factory_view(id)
        self.assertEqual((view['status'], view['pauseReason']), ('wstrzymana', 'brak surowców'))
        self.assertEqual(view['currentEnergy'], 15)
        self.add_stock('zelazo', 50);self.add_stock('ropa_naftowa', 50)
        view = self.factory_view(id)
        self.assertEqual(view['status'], 'pracuje', 'po dostawie surowców fabryka wraca do pracy bez akcji gracza')
        self.assertEqual(view['currentEnergy'], 30)

    def test_factory_waiting_for_order_is_paused(self):
        self.power('solar', 10)
        id = self.operation(kind='chips', order=False)
        view = self.factory_view(id)
        self.assertEqual((view['status'], view['pauseReason'], view['currentEnergy']), ('wstrzymana', 'brak zlecenia', 17))

    # WYM0006 — budowa fabryki wymaga energii na jej pobór bez produkcji
    def test_cannot_build_factory_without_power_for_idle_draw(self):
        with self.assertRaisesRegex(FinanceError, 'Za mało energii'):
            self.operation(kind='chips', power_check=True)
        self.assertEqual(db.session.query(AmmunitionFactory).count(), 0)
        production = self.power('solar', 3)
        self.assertGreaterEqual(production, 17)
        self.operation(kind='chips', power_check=True)
        self.assertEqual(db.session.query(AmmunitionFactory).count(), 1)

    def test_build_check_counts_existing_idle_factories(self):
        production = self.power('solar', 3)               # 24 e/dzień
        self.assertEqual(production, 24)
        self.operation(kind='chips', power_check=True)     # 17 e we wstrzymaniu
        with self.assertRaisesRegex(FinanceError, 'Za mało energii'):
            self.operation(kind='interceptor_ammo', power_check=True)   # 17 + 15 > 24

    # WYM0007 — przy deficycie wyłączana jest produkcja od najbardziej energochłonnych; wyłączona fabryka pobiera połowę
    def test_deficit_stops_production_but_stopped_factory_still_draws_half(self):
        self.power('solar', 4)                               # 32 e/dzień
        small = self.operation(kind='interceptor_ammo')     # 30 e (15 we wstrzymaniu)
        large = self.operation(kind='chips')                 # 35 e (17 we wstrzymaniu)
        self.add_stock('zelazo', 500);self.add_stock('ropa_naftowa', 500)
        with patch('game.industry_service.factory_can_work', return_value=True):
            balance = energy_balance(db.session, 1)
            self.assertEqual(balance['stoppedFactories'], 2, '32 e nie wystarcza na pracę żadnej z fabryk przy minimum 32 e')
            self.assertEqual(Decimal(balance['consumption']), Decimal(32))
            self.assertEqual(self.factory_view(large)['pauseReason'], 'brak energii')

    # WYM0008 — kolej 0,05 E/km i lotniska 1 E / 10 000 mieszkańców
    def test_rail_and_airports_add_energy_demand(self):
        for model in (RailLine, Airport):
            model.__table__.create(db.engine, checkfirst=True)
        self.power('solar', 5)   # 40 E — bez deficytu (przy deficycie lotniska i kolej są wyłączane: GridShutdownTests)
        db.session.add(RailLine(initiator_id=1, partner_id=2, city_a_id=101, city_b_id=102, path=[[0, 0], [1, 1]], distance_km=300, cost=1,
                                shares={'1': {'countryId': 1, 'distanceKm': '200', 'cost': '1'}, '2': {'countryId': 2, 'distanceKm': '100', 'cost': '1'}},
                                build_days=1, status='ACTIVE', starts_at=NOW - timedelta(days=5), ready_at=NOW - timedelta(days=1), request_id=str(uuid4())))
        db.session.add(RailLine(initiator_id=1, city_a_id=101, city_b_id=103, path=[[0, 0], [1, 1]], distance_km=1000, cost=1,
                                shares={'1': {'countryId': 1, 'distanceKm': '1000', 'cost': '1'}}, build_days=9, status='ACTIVE',
                                starts_at=NOW, ready_at=NOW + timedelta(days=9), request_id=str(uuid4())))   # w budowie — bez poboru
        db.session.get(Miasto, 101).miasto_populacja = 255000
        db.session.add(Airport(panstwo_id=1, miasto_id=101, region_id=1, name='Port', map_x=0, map_y=0, cost=1, materials={}, health=100,
                               starts_at=NOW - timedelta(days=5), ready_at=NOW - timedelta(days=1), request_id=str(uuid4())))
        db.session.commit()
        balance = energy_balance(db.session, 1)
        self.assertEqual(Decimal(balance['breakdown']['rail']), Decimal('10'), '200 km odcinka państwa × 0,05')
        self.assertEqual(Decimal(balance['breakdown']['airports']), Decimal('25.5'), '255 000 / 10 000')
        self.assertEqual(Decimal(balance['consumption']), Decimal('35.5'))
        from game.industry_service import transport_demand
        self.assertEqual(transport_demand(db.session, 2)[0], Decimal('5'), 'zapotrzebowanie państwa 2: jego odcinek 100 km')

    # WYM0009 — rozbicie zużycia
    def test_breakdown_sums_to_consumption(self):
        self.power('solar', 10)
        self.operation(kind='chips', order=False)
        with patch('game.industry_service.economy', return_value={'population': 1500000}):
            balance = energy_balance(db.session, 1)
        parts = balance['breakdown']
        self.assertEqual(set(parts), {'residents', 'factories', 'rail', 'airports'})
        self.assertEqual(sum(Decimal(v) for v in parts.values()), Decimal(balance['consumption']))
        self.assertEqual((Decimal(parts['residents']), Decimal(parts['factories'])), (Decimal(15), Decimal(17)))

    def test_settlement_charges_no_production_when_idle(self):
        self.power('solar', 10)
        id = self.operation(kind='chips')
        settle_industry(db.session, 1, NOW + timedelta(days=1));db.session.commit()
        self.assertFalse(db.session.get(AmmunitionFactory, id).running)

    # 30 Nov 2026: pasek postępu rozbudowy w tooltipie — postęp liczony z kosztu rozbudowy (1 dzień na 1 mld ROI)
    def test_upgrade_progress_follows_upgrade_time(self):
        from game.industry_service import upgrade_progress, object_data
        from game.industry_catalog import POWER_PLANTS
        id = self.operation(category='power', kind='wind')
        self.operation('upgrade', category='power', object_id=id, instant=False)
        plant = db.session.get(PowerPlant, id, populate_existing=True)
        days = POWER_PLANTS['wind']['costs'][1] / 1e9
        self.assertEqual(upgrade_progress(plant, 'power', NOW), 0)
        self.assertEqual(upgrade_progress(plant, 'power', NOW + timedelta(days=days / 2)), 50)
        self.assertEqual(upgrade_progress(plant, 'power', NOW + timedelta(days=days * 2)), 99)
        self.assertEqual(object_data(plant, 'power')['upgradeProgress'], 0)
        plant.upgrade_ready_at = None
        self.assertIsNone(upgrade_progress(plant, 'power', NOW))


class GridShutdownTests(EnergyFixture):
    """WYM0007 (rozwinięte 30 Nov 2026): kolejność i zakres wyłączeń przy deficycie, powiadomienia, wznowienie."""
    def setUp(self):
        super().setUp()
        from game.industry_models import EnergyShutdown
        for model in (RailLine, Airport, EnergyShutdown):
            model.__table__.create(db.engine, checkfirst=True)

    def airport(self, city, population):
        db.session.get(Miasto, city).miasto_populacja = population
        row = Airport(panstwo_id=1, miasto_id=city, region_id=1, name=f'Port {city}', map_x=0, map_y=0, cost=1, materials={}, health=100,
                      starts_at=NOW - timedelta(days=5), ready_at=NOW - timedelta(days=1), request_id=str(uuid4()))
        db.session.add(row);db.session.commit();return row.id

    def line(self, km, a=101, b=102, partner=None):
        shares = {'1': {'countryId': 1, 'distanceKm': str(km), 'cost': '1'}}
        if partner:shares['2'] = {'countryId': 2, 'distanceKm': '10', 'cost': '1'}
        row = RailLine(initiator_id=1, partner_id=partner, city_a_id=a, city_b_id=b, path=[[0, 0], [1, 1]], distance_km=km + (10 if partner else 0), cost=1,
                       shares=shares, build_days=1, status='ACTIVE', starts_at=NOW - timedelta(days=5), ready_at=NOW - timedelta(days=1), request_id=str(uuid4()))
        db.session.add(row);db.session.commit();return row.id

    def test_order_factories_then_airports_then_rail_and_only_as_many_as_needed(self):
        from game.industry_service import balance_grid
        f = NS(id=1, kind='chips', level=1, removed_at=None, health=3, paused=False)
        airports = [(10, Decimal(20)), (11, Decimal(5))]
        rail = [(20, Decimal(30)), (21, Decimal(2))]
        with patch('game.industry_service.factory_can_work', return_value=True):
            # 35 (fabryka) + 25 (lotniska) + 32 (kolej) = 92; minimum fabryki 17
            self.assertEqual(balance_grid(db.session, [f], 92, Decimal(0), airports, rail), ({1}, set(), set()))
            self.assertEqual(balance_grid(db.session, [f], 74, Decimal(0), airports, rail), (set(), set(), set()), 'najpierw fabryka (oszczędza 18)')
            self.assertEqual(balance_grid(db.session, [f], 70, Decimal(0), airports, rail), (set(), {10}, set()), 'potem największe lotnisko — tylko jedno')
            # deficyt 34: wyłączane lotniska 20 i 5 oraz linia 30 (od największych); nadwyżka 21 przywraca mniejsze lotnisko (5),
            # a na fabrykę (18) już nie starcza — fabryka nie produkuje, gdy stoi kolej
            self.assertEqual(balance_grid(db.session, [f], 40, Decimal(0), airports, rail), (set(), {10}, {20}), 'na końcu kolej, od najdłuższych odcinków')
            self.assertEqual(balance_grid(db.session, [f], 17, Decimal(0), airports, rail), (set(), {10, 11}, {20, 21}), 'bez energii — wszystko')
            # 50 E: lotnisko (20) i minimum fabryki (17) mieszczą się, pełna produkcja fabryki (+18) już nie — stoi tylko fabryka
            self.assertEqual(balance_grid(db.session, [f], 50, Decimal(0), [(10, Decimal(20))], []), (set(), set(), set()))

    def test_sync_shuts_down_notifies_and_resumes(self):
        from game.industry_service import sync_shutdowns, shutdown_ids
        from game.airports import active_airports
        from game.rail import completed_edges, line_data
        from game.forum_models import GameNotification
        airport = self.airport(101, 200000)    # 20 E
        line = self.line(100)                  # 5 E
        self.power('solar', 2)                 # 16 E
        sync_shutdowns(db.session, 1, NOW);db.session.commit()
        self.assertEqual(shutdown_ids(db.session, 'airport'), {airport})
        self.assertEqual(shutdown_ids(db.session, 'rail'), set(), 'po wyłączeniu lotniska kolej (5 E) mieści się w 16 E')
        self.assertEqual(active_airports(db.session, NOW), [])
        texts = [n.system_text for n in db.session.scalars(select(GameNotification))]
        self.assertTrue(any('Deficyt energii' in t and 'Port 101' in t for t in texts), texts)
        self.power('solar', 2)                 # 32 E
        sync_shutdowns(db.session, 1, NOW);db.session.commit()
        self.assertEqual(shutdown_ids(db.session, 'airport'), set())
        self.assertEqual(len(active_airports(db.session, NOW)), 1)
        texts = [n.system_text for n in db.session.scalars(select(GameNotification))]
        self.assertTrue(any('wznowiono' in t and 'Port 101' in t for t in texts), texts)
        self.assertEqual(completed_edges(db.session, NOW), [(101, 102)])
        self.assertFalse(line_data(db.session, db.session.get(RailLine, line), 1, {})['powerOff'])

    def test_stopped_international_line_stops_for_both_countries(self):
        from game.industry_service import sync_shutdowns, energy_balance, transport_items
        from game.rail import completed_edges
        line = self.line(300, partner=2)       # 15 E dla państwa 1, 0,5 E dla państwa 2
        sync_shutdowns(db.session, 1, NOW);db.session.commit()   # państwo 1 bez elektrowni
        self.assertEqual(completed_edges(db.session, NOW), [], 'cała linia nieczynna')
        self.assertEqual(transport_items(db.session, 2)[1], [], 'linia zatrzymana przez sąsiada nie pobiera energii państwa 2')
        balance = energy_balance(db.session, 1)
        self.assertEqual((balance['stoppedRail'], Decimal(balance['breakdown']['rail'])), (1, Decimal(0)))

    def test_notification_lists_at_most_five_objects_per_kind(self):
        from game.industry_service import sync_shutdowns
        from game.forum_models import GameNotification
        for i in range(8):self.line(100 + i, a=101, b=102)
        sync_shutdowns(db.session, 1, NOW);db.session.commit()
        text = db.session.scalars(select(GameNotification)).one().system_text
        self.assertIn('oraz 3 innych', text);self.assertLessEqual(len(text), 1000)

    def test_without_table_nothing_is_shut_down(self):
        from game.industry_service import sync_shutdowns, shutdowns_ready
        from game.industry_models import EnergyShutdown
        EnergyShutdown.__table__.drop(db.engine);db.session.info.pop('energy_shutdowns_ready', None)
        self.airport(101, 200000)
        self.assertFalse(shutdowns_ready(db.session))
        sync_shutdowns(db.session, 1, NOW)   # brak tabeli — bez błędu
        from game.airports import active_airports
        self.assertEqual(len(active_airports(db.session, NOW)), 1)


class Paga2EnergyFirstTests(CommerceFixture):
    """WYM0008 c) — PAGA2 planuje rozbudowę energetyki przed koleją i lotniskiem."""
    def setUp(self):
        super().setUp()
        from game.paga2.models import Paga2Plan
        Paga2Plan.__table__.create(db.engine, checkfirst=True)

    def test_running_energy_plan_blocks_duplicates(self):
        from game.paga2 import planner
        from game.paga2.models import Paga2Plan
        db.session.add(Paga2Plan(country_id=1, goal='energy:30', status='ACTIVE', steps=[], reason='x', game_created_at=NOW));db.session.commit()
        ctx = NS(country_id=1, _holdings=self.holdings(2.0))
        self.assertEqual(planner.energy_first(ctx, 10.0, 'linia A – B'), (False, []))

    def holdings(self, surplus):
        return NS(energy_surplus=lambda: surplus, points=0, plants=[], idle_capacity=lambda: 0)

    def test_enough_energy_allows_build(self):
        from game.paga2 import planner
        ctx = NS(country_id=1, _holdings=self.holdings(50.0))
        self.assertEqual(planner.energy_first(ctx, 10.0, 'linia A – B'), (True, []))

    def test_missing_energy_starts_energy_plan_first(self):
        from game.paga2 import planner
        ctx = NS(country_id=1, _holdings=self.holdings(2.0))
        def fake_energy(plan, needed, h, key):
            plan.add(planner.step('power:wind:grid', 'build_power', 'Elektrownia wiatrowa', 'ready', {'kind': 'wind'}, cost=1e9, sector='infrastructure'))
            return False
        with patch('game.paga2.planner.energy', side_effect=fake_energy):
            ready, options = planner.energy_first(ctx, 10.4, 'linia A – B')
        self.assertFalse(ready)
        self.assertEqual(len(options), 1)
        option = options[0]
        self.assertEqual((option.action, option.payload['goal']), ('PLAN_START', 'energy:11'))
        self.assertIn('Rozbudowa energetyki', option.label)

    def test_energy_goal_is_done_when_surplus_covers_need(self):
        from game.paga2 import planner
        plan = planner.decompose('energy:10', self.holdings(12.0))
        self.assertTrue(plan.done())
        self.assertIn('energy', planner.PLANNER_KINDS)

    def test_airport_adapter_returns_energy_plan_instead_of_build(self):
        from game.paga2 import airports
        energy_option = NS(key='plan:new:energy:26', action='PLAN_START')
        ctx = NS(traits={'fiscal_conservatism': 50}, available=lambda sector: 5e9)
        screen = {'available': True, 'airports': [], 'worldAirports': 2, 'incomePerResident': '10',
                  'materials': [], 'cities': [{'id': 7, 'name': 'Duże', 'population': 255000, 'eligible': True, 'hasAirport': False, 'cost': '25500000'}]}
        with patch('game.paga2.planner.energy_first', return_value=(False, [energy_option])) as check:
            self.assertEqual(airports.build_options(ctx, screen), [energy_option])
        self.assertAlmostEqual(check.call_args[0][1], 25.5)

