"""4 Dec 2026: handel tylko z drogą dostawy — państwo bez kolei do innego państwa, dostępnego portu i czynnego lotniska
nie wystawia ofert ani zapotrzebowań, a na zapotrzebowanie odpowiada tylko państwo z drogą do magazynu zgłaszającego.
PAGA2 w takim państwie nie handluje, przenosi magazyn do miasta z drogą dostawy, a kolej i lotniska dostają pierwszeństwo."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from extensions import db
from models import Miasto
from game.commerce_models import TradeDemand
from game.finance_service import FinanceError
from game.rail_models import RailLine
from game import trade_demands, trade_routes
from game.trade_service import create_offer
from test_game_military import NOW
from test_trade_demands import DemandFixture


class IsolationFixture(DemandFixture):
    """Fixture: miasta 101–103 (państwa 1–3) są portami, magazyn = stolica = port."""

    def landlock(self, country=1):
        db.session.get(Miasto, 100 + country).czy_portowe = 'NIE'
        db.session.commit()

    def rail(self, a, b):
        RailLine.__table__.create(db.engine, checkfirst=True)
        db.session.add(RailLine(initiator_id=1, partner_id=None, city_a_id=a, city_b_id=b, path=[[(a - 101) * 100, 0], [(b - 101) * 100, 0]],
                                distance_km=100, cost=0, shares={}, build_days=1, status='ACTIVE', starts_at=NOW - timedelta(days=5),
                                ready_at=NOW - timedelta(days=1), request_id=str(uuid4())))
        db.session.commit()

    def delivers(self, seller, buyer):
        offer = SimpleNamespace(panstwo_id=seller, price=1000, cargo={'wegiel_kamienny': 1})
        return bool(trade_routes.delivery_options(db.session, offer, buyer, NOW)), trade_routes.can_deliver(db.session, seller, buyer, {'wegiel_kamienny': 1}, NOW)



class TradeIsolationTests(IsolationFixture):
    def test_port_country_trades(self):
        self.assertIsNone(trade_routes.trade_route_problem(db.session, 1, NOW))
        self.assertEqual(self.delivers(1, 2), (True, True))

    def test_country_without_port_rail_and_airport_cannot_offer_or_demand(self):
        self.landlock(1)
        self.assertEqual(trade_routes.trade_route_problem(db.session, 1, NOW), trade_routes.NO_TRADE_ROUTE)
        self.assertEqual(self.delivers(1, 2), (False, False), 'the light check agrees with the delivery options of a purchase')
        with self.assertRaisesRegex(FinanceError, 'nie ma jak wysłać'):
            create_offer(1, {'request_id': str(uuid4()), 'cargo': {'wegiel_kamienny': 5}, 'price': '1000'})
        self.landlock(2)
        with self.assertRaisesRegex(FinanceError, 'nie ma jak wysłać'):
            self.demand()
        self.assertEqual(db.session.query(TradeDemand).count(), 0)

    def test_rail_to_a_foreign_city_opens_trade(self):
        self.landlock(1)
        self.rail(101, 102)
        self.assertIsNone(trade_routes.trade_route_problem(db.session, 1, NOW))
        self.assertEqual(self.delivers(1, 2), (True, True))
        create_offer(1, {'request_id': str(uuid4()), 'cargo': {'wegiel_kamienny': 5}, 'price': '1000'})

    def test_demand_response_needs_a_route_to_the_demanding_country(self):
        demand_id = self.demand()
        demand = db.session.get(TradeDemand, demand_id)
        self.assertIsNone(trade_demands.response_problem(db.session, demand, 1))
        self.landlock(1)
        problem = trade_demands.response_problem(db.session, db.session.get(TradeDemand, demand_id), 1)
        self.assertIn('Brak drogi dostawy', problem)
        with self.assertRaisesRegex(FinanceError, 'Brak drogi dostawy'):
            self.respond(demand_id)

    def test_other_warehouse_city_can_open_trade(self):
        self.landlock(1)
        db.session.add(Miasto(miasto_id=105, panstwo_id=1, region_id=1, miasto_nazwa='Port 1b', czy_portowe='TAK', czy_na_mapie='TAK'))
        db.session.commit()
        self.assertIsNotNone(trade_routes.trade_route_problem(db.session, 1, NOW))
        self.assertIsNone(trade_routes.trade_route_problem(db.session, 1, NOW, origin=105))


class Paga2IsolationTests(IsolationFixture):
    def paga_ctx(self, **traits):
        return SimpleNamespace(country_id=1, now=NOW, traits={'trade_propensity': 50, 'fiscal_conservatism': 50, **traits})

    def test_isolated_is_cached_per_run(self):
        ctx = self.paga_ctx()
        from game.paga2.trade import isolated
        self.assertEqual(isolated(ctx), '')
        self.landlock(1)
        self.assertEqual(isolated(ctx), '', 'computed once per run')
        self.assertEqual(isolated(self.paga_ctx()), trade_routes.NO_TRADE_ROUTE)

    def test_isolated_country_does_not_offer_or_demand(self):
        from game.paga2 import trade as adapter
        sell = SimpleNamespace(action='TRADE_OFFER', payload={})
        demand = SimpleNamespace(action='TRADE_DEMAND', payload={})
        with patch.object(adapter, 'trade_screen', return_value={'offers': [], 'demands': [], 'tradeProblem': 'brak'}), \
                patch.object(adapter, 'policy_options', return_value=[]), patch.object(adapter, 'sell_options', return_value=[sell]), \
                patch.object(adapter, 'withdraw_options', return_value=[]), patch.object(adapter, 'reprice_options', return_value=[]), \
                patch.object(adapter, 'buy_options', return_value=[]), patch('game.paga2.demands.needs', return_value=({}, set())), \
                patch('game.paga2.demands.decision_options', return_value=[]), patch('game.paga2.demands.respond_options', return_value=[]), \
                patch('game.paga2.demands.demand_options', return_value=[demand]):
            self.assertEqual(adapter.propose(self.paga_ctx()), [])
        with patch.object(adapter, 'trade_screen', return_value={'offers': [], 'demands': []}), \
                patch.object(adapter, 'policy_options', return_value=[]), patch.object(adapter, 'sell_options', return_value=[sell]), \
                patch.object(adapter, 'withdraw_options', return_value=[]), patch.object(adapter, 'reprice_options', return_value=[]), \
                patch.object(adapter, 'buy_options', return_value=[]), patch('game.paga2.demands.needs', return_value=({}, set())), \
                patch('game.paga2.demands.decision_options', return_value=[]), patch('game.paga2.demands.respond_options', return_value=[]), \
                patch('game.paga2.demands.demand_options', return_value=[demand]):
            self.assertEqual(adapter.propose(self.paga_ctx()), [sell, demand])

    def test_isolated_country_moves_warehouse_to_a_city_with_a_route(self):
        from game.paga2 import warehouse
        self.landlock(1)
        db.session.add(Miasto(miasto_id=105, panstwo_id=1, region_id=1, miasto_nazwa='Port 1b', czy_portowe='TAK', czy_na_mapie='TAK'))
        db.session.commit()
        screen = {'current': 101, 'cities': [{'id': 101, 'name': 'Port 1', 'population': 900, 'capital': True},
                                             {'id': 105, 'name': 'Port 1b', 'population': 100, 'port': True}]}
        with patch('game.paga2.trade.recent_policy', return_value=True):   # niedawna zmiana nie blokuje otwarcia handlu
            options = warehouse.options_for(self.paga_ctx(), screen)
        self.assertEqual([(o.action, o.payload['city_id'], o.payload['required']) for o in options], [('WAREHOUSE_SET', 105, True)])

    def test_isolated_country_prefers_transport_investments(self):
        from game.paga2 import rail
        ctx = self.paga_ctx()
        ctx._isolation = trade_routes.NO_TRADE_ROUTE
        self.assertTrue(rail.cut_off(ctx))
        ctx._isolation = ''
        self.assertFalse(rail.cut_off(ctx))

    def test_rail_savings_are_sea_and_air_fees_paid_by_the_country(self):
        # 4 Dec 2026: dostawa morska — kupujący płaci MFW 5% i port odbioru, sprzedający port wysyłki; kolej tych opłat nie ma
        from game.paga2.rail import trade_savings
        from game.trade_service import buy_offer
        from game.commerce_models import TradeShipment
        offer_id = create_offer(1, {'request_id': str(uuid4()), 'cargo': {'wegiel_kamienny': 5}, 'price': '1000'})
        shipment = db.session.get(TradeShipment, buy_offer(2, {'request_id': str(uuid4()), 'offer_id': offer_id, 'delivery': 'sea:102'}))
        buyer, _ = trade_savings(SimpleNamespace(country_id=2, now=NOW))
        seller, warehouse = trade_savings(SimpleNamespace(country_id=1, now=NOW))
        self.assertEqual(buyer, 50.0 + float(shipment.arrival_fee))
        self.assertEqual((seller, warehouse), (float(shipment.departure_fee), 101))
        self.assertEqual(trade_savings(SimpleNamespace(country_id=2, now=NOW + timedelta(days=200)))[0], 0.0, 'only the last 90 days')
