"""4 Dec 2026 (ZEUS-GAME-0005 / WYM0038–WYM0042): zapotrzebowania handlowe, technologie w handlu, broń nuklearna, PAGA2."""
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch
from sqlalchemy import select
from extensions import db
from test_game_commerce import CommerceFixture
from test_game_military import NOW
from game.commerce_models import TradeOffer, TradeDemand, ResourceStock, TradeShipment
from game.finance_models import StateFinancialAccount
from game.finance_service import FinanceError
from game.forum_models import GameNotification
from game.industry_catalog import TECHNOLOGIES
from game.research_models import ResearchAccount
from game import trade_demands
from game.trade_service import create_offer, cancel_offer, buy_offer
from game.trade_tech import required_technology, NUCLEAR


def grant(country, keys=None):
    nodes = {key: rule['cost'] for key, rule in TECHNOLOGIES.items() if keys is None or key in keys}
    row = db.session.get(ResearchAccount, country)
    if row is None:
        db.session.add(ResearchAccount(panstwo_id=country, points=0, ammunition=0, nodes=nodes, timers={}))
    else:
        row.nodes = nodes
    db.session.commit()


class DemandFixture(CommerceFixture):
    ENFORCE_TRADE_TECHNOLOGY = True

    def setUp(self):
        super().setUp()
        p = patch('game.trade_demands.game_now', return_value=NOW); p.start(); self.addCleanup(p.stop)
        p = patch('game.industry_service.game_now', return_value=NOW); p.start(); self.addCleanup(p.stop)
        # granice cen mają własne testy (test_game_trade_prices); tu — przepływ zapotrzebowań
        self._prices = patch('game.trade_prices.check_price', return_value=None); self._prices.start(); self.addCleanup(self._prices.stop)
        grant(2, {'mine_coal'})

    def demand(self, user=2, code='wegiel_kamienny', quantity=10, **extra):
        return trade_demands.create_demand(user, dict(request_id=str(uuid4()), code=code, quantity=quantity, **extra))

    def respond(self, demand_id, user=1, quantity=5, price='1000'):
        return trade_demands.respond(user, dict(request_id=str(uuid4()), demand_id=demand_id, quantity=quantity, price=price))

    def coal(self, country=1):
        db.session.expire_all()
        row = db.session.get(ResourceStock, (country, 'wegiel_kamienny'))
        return int(row.quantity) if row else 0

    def notes(self, user):
        return [n.system_text for n in db.session.scalars(select(GameNotification).where(GameNotification.user_id == user).order_by(GameNotification.id))]

    def accept(self, offer_id, user=2):
        return buy_offer(user, dict(request_id=str(uuid4()), offer_id=offer_id, delivery='sea:102'))


class TechnologyRuleTests(DemandFixture):
    def test_required_technologies_for_goods(self):
        self.assertEqual(required_technology('wegiel_kamienny'), 'mine_coal')
        self.assertEqual(required_technology('kamien'), 'mine_surface')
        self.assertEqual(required_technology('uran'), 'mine_uranium')
        self.assertEqual(required_technology('chip_kerbit'), 'chip_kerbit')
        self.assertEqual(required_technology('launchers'), 'short_missiles')
        self.assertEqual(required_technology('interceptor_ammunition'), 'interceptor_ammo')
        self.assertEqual(required_technology(NUCLEAR), 'nuclear_missiles')

    def test_buyer_without_technology_cannot_buy_offer(self):
        grant(2, set())
        offer = self.offer()
        with self.assertRaisesRegex(FinanceError, 'technologii'):
            self.buy(offer)
        grant(2, {'mine_coal'})
        self.assertTrue(self.buy(offer))

    def test_trade_state_marks_offer_unusable_without_technology(self):
        grant(2, set())
        offer = self.offer()
        from game.commerce import trade_state
        with self.app.test_request_context():
            state = trade_state(2)
        row = next(o for o in state['offers'] if o['id'] == offer)
        self.assertFalse(row['usable'])
        self.assertIn('Wymagana technologia', row['blockedReason'])
        self.assertIsNotNone(state['acquirable']['wegiel_kamienny'])

    def test_demand_only_for_acquirable_goods(self):
        with self.assertRaisesRegex(FinanceError, 'zapotrzebowania'):
            self.demand(code='uran')
        self.assertTrue(self.demand(code='wegiel_kamienny'))


class DemandFlowTests(DemandFixture):
    def test_offer_on_demand_reserves_goods_and_notifies_requester(self):
        demand = self.demand()
        offer = self.respond(demand)
        self.assertEqual(self.coal(), 15)
        row = db.session.get(TradeOffer, offer)
        self.assertEqual((row.demand_id, row.cargo, row.status), (demand, {'wegiel_kamienny': 5}, 'open'))
        self.assertTrue(any(t.startswith(f'Zapotrzebowanie #{demand}:') and f'#{offer}' in t for t in self.notes(2)))
        from game.forum import system_target
        self.assertEqual(system_target(self.notes(2)[-1]), f'/game/handel?zapotrzebowanie={demand}')

    def test_demand_offers_are_hidden_from_market_and_listed_with_demand(self):
        demand = self.demand()
        offer = self.respond(demand)
        from game.commerce import trade_state
        with self.app.test_request_context():
            requester, seller, other = trade_state(2), trade_state(1), trade_state(3)
        for state in (requester, seller, other):
            self.assertNotIn(offer, [o['id'] for o in state['offers']])
        own = next(d for d in requester['demands'] if d['id'] == demand)
        self.assertEqual([(r['id'], r['quantity']) for r in own['responses']], [(offer, 5)])
        self.assertEqual(next(d for d in seller['demands'] if d['id'] == demand)['myResponse']['id'], offer)
        self.assertIsNone(next(d for d in other['demands'] if d['id'] == demand)['myResponse'])

    def test_only_requester_can_accept_and_partial_reduces_demand(self):
        demand = self.demand()
        offer = self.respond(demand)
        grant(3, {'mine_coal'})
        db.session.add(StateFinancialAccount(panstwo_id=3, reserve_balance=10000, last_transaction_sequence=0, created_at=NOW, updated_at=NOW)); db.session.commit()
        with self.assertRaisesRegex(FinanceError, 'innego państwa'):
            buy_offer(3, dict(request_id=str(uuid4()), offer_id=offer, delivery='sea:103'))
        self.assertTrue(self.accept(offer))
        db.session.expire_all()
        row = db.session.get(TradeDemand, demand)
        self.assertEqual((row.remaining, row.status), (5, 'open'))
        self.assertEqual(db.session.get(TradeOffer, offer).status, 'sold')

    def test_full_offer_closes_demand_and_returns_other_offers(self):
        demand = self.demand(quantity=5)
        db.session.add(ResourceStock(panstwo_id=3, resource='wegiel_kamienny', quantity=9)); db.session.commit()
        first, second = self.respond(demand), self.respond(demand, user=3, quantity=4)
        self.assertEqual(self.coal(3), 5)
        self.accept(first)
        db.session.expire_all()
        self.assertEqual(db.session.get(TradeDemand, demand).status, 'fulfilled')
        self.assertEqual(db.session.get(TradeOffer, second).status, 'cancelled')
        self.assertEqual(self.coal(3), 9)
        self.assertTrue(any('zostało zamknięte' in t for t in self.notes(3)))

    def test_reject_returns_goods_notifies_offerer_and_keeps_demand(self):
        demand = self.demand()
        offer = self.respond(demand)
        trade_demands.reject_response(2, {'offer_id': offer})
        db.session.expire_all()
        self.assertEqual(db.session.get(TradeOffer, offer).status, 'cancelled')
        self.assertEqual(self.coal(), 20)
        self.assertEqual((db.session.get(TradeDemand, demand).remaining, db.session.get(TradeDemand, demand).status), (10, 'open'))
        self.assertTrue(any('odrzucił/a Twoją ofertę' in t for t in self.notes(1)))
        with self.assertRaisesRegex(FinanceError, 'innego państwa'):
            trade_demands.reject_response(1, {'offer_id': offer})

    def test_offerer_withdraws_offer(self):
        demand = self.demand()
        offer = self.respond(demand)
        with self.assertRaisesRegex(FinanceError, 'czeka już'):
            self.respond(demand)
        cancel_offer(1, {'offer_id': offer})
        self.assertEqual(self.coal(), 20)
        self.assertTrue(any('wycofał/a ofertę' in t for t in self.notes(2)))
        self.assertTrue(self.respond(demand))   # po wycofaniu można złożyć nową

    def test_offer_limits_quantity_price_and_own_demand(self):
        demand = self.demand(quantity=3)
        with self.assertRaisesRegex(FinanceError, 'przekracza'):
            self.respond(demand, quantity=4)
        with self.assertRaisesRegex(FinanceError, 'Twojego państwa'):
            self.respond(demand, user=2, quantity=1)
        self._prices.stop()
        with patch('game.trade_prices.check_price', return_value='Cena poza dozwolonym zakresem.'):
            with self.assertRaisesRegex(FinanceError, 'zakresem'):
                self.respond(demand, quantity=1)

    def test_sanctions_block_offer(self):
        demand = self.demand()
        with patch('game.sanctions.blocking', return_value=SimpleNamespace(imposer_id=3)):
            with self.assertRaisesRegex(FinanceError, 'sankcje'):
                self.respond(demand)
            from game.commerce import trade_state
            with self.app.test_request_context():
                state = trade_state(1)
        self.assertIn('sankcje', next(d for d in state['demands'] if d['id'] == demand)['problem'])

    def test_demand_expires_after_30_days_and_returns_offers(self):
        demand = self.demand()
        offer = self.respond(demand)
        self.assertEqual(trade_demands.expire_demands(db.session, NOW + timedelta(days=29, hours=23)), 0)
        self.assertEqual(trade_demands.expire_demands(db.session, NOW + timedelta(days=30)), 1)
        db.session.commit(); db.session.expire_all()
        self.assertEqual(db.session.get(TradeDemand, demand).status, 'expired')
        self.assertEqual(db.session.get(TradeOffer, offer).status, 'cancelled')
        self.assertEqual(self.coal(), 20)
        self.assertTrue(any('wygasło po 30 dniach' in t for t in self.notes(2)))

    def test_demand_offer_does_not_expire_after_14_days(self):
        from game.trade_service import expire_offers
        demand = self.demand()
        offer = self.respond(demand)
        self.assertEqual(expire_offers(db.session, NOW + timedelta(days=20)), 0)
        db.session.expire_all()
        self.assertEqual(db.session.get(TradeOffer, offer).status, 'open')

    def test_cancel_demand(self):
        demand = self.demand()
        offer = self.respond(demand)
        trade_demands.cancel_demand(2, {'demand_id': demand})
        db.session.expire_all()
        self.assertEqual(db.session.get(TradeDemand, demand).status, 'cancelled')
        self.assertEqual(db.session.get(TradeOffer, offer).status, 'cancelled')
        with self.assertRaisesRegex(FinanceError, 'nie należy'):
            trade_demands.cancel_demand(1, {'demand_id': demand})


class NuclearTradeTests(DemandFixture):
    def setUp(self):
        super().setUp()
        from game.geopolitics import GeoStatus
        GeoStatus.__table__.create(db.engine, checkfirst=True)
        db.session.add(ResourceStock(panstwo_id=1, resource=NUCLEAR, quantity=3)); db.session.commit()

    def status(self, country, value):
        from game.geopolitics import GeoStatus
        db.session.merge(GeoStatus(panstwo_id=country, status=value, qualified=value, since=NOW)); db.session.commit()

    def nuclear_offer(self):
        return create_offer(1, dict(request_id=str(uuid4()), cargo={NUCLEAR: 1}, price='1000'))

    def test_only_hegemon_offers_nuclear_missiles(self):
        with self.assertRaisesRegex(FinanceError, 'hegemona'):
            self.nuclear_offer()
        self.status(1, 'hegemon')
        self.assertTrue(self.nuclear_offer())
        db.session.expire_all()
        self.assertEqual(int(db.session.get(ResourceStock, (1, NUCLEAR)).quantity), 2)

    def test_only_country_with_nuclear_technology_buys(self):
        self.status(1, 'hegemon')
        offer = self.nuclear_offer()
        with self.assertRaisesRegex(FinanceError, 'technologii'):
            self.buy(offer)
        grant(2, {'nuclear_missiles'})
        shipment = self.buy(offer)
        db.session.expire_all()
        self.assertEqual(db.session.get(TradeShipment, shipment).cargo, {NUCLEAR: 1})

    def test_nuclear_demand_offer_requires_hegemon(self):
        grant(2, {'nuclear_missiles'})
        demand = self.demand(code=NUCLEAR, quantity=1)
        with self.assertRaisesRegex(FinanceError, 'hegemona'):
            self.respond(demand, quantity=1)
        self.status(1, 'hegemon')
        self.assertTrue(self.respond(demand, quantity=1))

    def test_missiles_in_silos_cannot_be_sold(self):
        self.status(1, 'hegemon')
        with patch('game.nuclear.loaded', return_value=3):
            with self.assertRaisesRegex(FinanceError, 'silosach'):
                self.nuclear_offer()


class Paga2DemandTests(DemandFixture):
    def paga(self, country=1):
        return SimpleNamespace(country_id=country, now=NOW, traits={'trade_propensity': 60, 'isolationism': 30, 'ambition': 50, 'militarism': 10},
                               situation={'level': 'peace'}, priorities=['trade'], relationships={}, _holdings=None)

    def holdings(self, stock=None):
        return SimpleNamespace(stock=stock or {}, factories=[], plants=[])

    def test_paga2_posts_demand_for_needed_good_without_market_offer(self):
        from game.paga2 import demands
        screen = {'demands': [], 'offers': [], 'reserve': '1000000000000', 'acquirable': {'wegiel_kamienny': None, 'uran': 'Kopalnia uranu'}}
        with patch('game.paga2.demands.needs', return_value=({'wegiel_kamienny': 40, 'uran': 5}, {'uran'})):
            options = demands.propose(self.paga(2), screen, {})
        self.assertEqual([(o.action, o.payload['code']) for o in options], [('TRADE_DEMAND', 'wegiel_kamienny')])

    def test_paga2_demand_affordable_at_minimum_price_and_counts_open_demands(self):
        from game.paga2 import demands
        from game.trade_prices import unit_limits
        minimum = unit_limits('wegiel_kamienny')[0] * demands.DELIVERY_MARGIN
        factors = {'wegiel_kamienny': .5}   # wycena PAGA2 poniżej ceny minimalnej
        need = ({'wegiel_kamienny': 1000}, set())
        reserve = minimum * 20.5 / demands.BUDGET_SHARE   # starcza na 20 jednostek po cenie minimalnej
        screen = {'demands': [], 'offers': [], 'reserve': str(reserve), 'acquirable': {'wegiel_kamienny': None, 'ropa_naftowa': None}}
        with patch('game.paga2.demands.needs', return_value=need):
            options = demands.propose(self.paga(2), screen, factors)
        self.assertEqual([o.payload['quantity'] for o in options], [20])
        screen['reserve'] = str(minimum * .9 / demands.BUDGET_SHARE)   # nie starcza na 1 jednostkę po cenie minimalnej
        with patch('game.paga2.demands.needs', return_value=need):
            self.assertEqual(demands.propose(self.paga(2), screen, factors), [])
        # rezerwa zajęta przez własne otwarte zapotrzebowanie — nowe nie powstaje
        screen = {'demands': [{'id': 3, 'own': True, 'code': 'ropa_naftowa', 'remaining': 10, 'responses': []}], 'offers': [],
                  'reserve': str(demands.demand_unit_cost('ropa_naftowa', {}) * 10), 'acquirable': {'wegiel_kamienny': None}}
        with patch('game.paga2.demands.needs', return_value=need):
            self.assertEqual([o for o in demands.propose(self.paga(2), screen, factors) if o.action == 'TRADE_DEMAND'], [])

    def test_paga2_answers_demand_with_unneeded_surplus_and_respects_budget_need(self):
        from game.paga2 import demands
        screen = {'demands': [{'id': 7, 'own': False, 'code': 'wegiel_kamienny', 'remaining': 30, 'countryId': 2, 'country': 'B', 'myResponse': None, 'problem': None}],
                  'offers': [], 'reserve': '0', 'warehouse': {'wegiel_kamienny': {'available': 20}}}
        with patch('game.paga2.demands.needs', return_value=({}, set())), patch('game.paga2.planner._holdings', return_value=self.holdings()), \
             patch('game.paga2.trade.unfriendly', return_value=set()), patch('game.paga2.demands.plan_money_gap', return_value=0.0):
            options = demands.propose(self.paga(), screen, {})
        self.assertEqual([(o.action, o.payload['quantity']) for o in options], [('TRADE_DEMAND_OFFER', 20)])
        with patch('game.paga2.demands.needs', return_value=({'wegiel_kamienny': 5}, set())), patch('game.paga2.planner._holdings', return_value=self.holdings()), \
             patch('game.paga2.trade.unfriendly', return_value=set()), patch('game.paga2.demands.plan_money_gap', return_value=0.0):
            self.assertEqual(demands.propose(self.paga(), screen, {}), [])   # towar potrzebny — bez oferty

    def test_paga2_does_not_answer_demand_with_goods_needed_by_active_plan(self):
        # 4 Dec 2026: odpowiedź na zapotrzebowanie tylko z ilości ponad potrzeby aktywnych planów
        from game.paga2 import demands
        screen = {'demands': [{'id': 7, 'own': False, 'code': 'kamien', 'remaining': 500, 'countryId': 2, 'country': 'B', 'myResponse': None, 'problem': None}],
                  'offers': [], 'reserve': '0', 'warehouse': {'kamien': {'available': 1500}}}
        ctx = self.paga()
        ctx._plan_steps = [(1, [{'key': 'airport:build', 'kind': 'build_airport', 'status': 'blocked', 'params': {}}])]
        with patch('game.paga2.demands.needs', return_value=({}, set())), patch('game.paga2.planner._holdings', return_value=self.holdings()), \
             patch('game.paga2.trade.unfriendly', return_value=set()), patch('game.paga2.demands.plan_money_gap', return_value=0.0):
            options = demands.propose(ctx, screen, {})
        self.assertEqual([(o.action, o.payload['quantity']) for o in options], [('TRADE_DEMAND_OFFER', 100)])

    def test_paga2_accepts_fair_and_rejects_expensive_responses(self):
        from game.paga2 import demands, pricing
        value = pricing.cargo_value({'wegiel_kamienny': 5}, {})
        screen = {'reserve': str(value * 100), 'offers': [], 'demands': [{'id': 7, 'own': True, 'code': 'wegiel_kamienny', 'remaining': 10, 'responses': [
            {'id': 11, 'sellerId': 1, 'seller': 'A', 'cargo': {'wegiel_kamienny': 5}, 'price': str(value * .8), 'problem': None},
            {'id': 12, 'sellerId': 3, 'seller': 'C', 'cargo': {'wegiel_kamienny': 5}, 'price': str(value * 5), 'problem': None}]}]}
        with patch('game.paga2.demands.needs', return_value=({}, set())), patch('game.paga2.trade.deliverable', return_value=True), \
             patch('game.paga2.planner._holdings', return_value=self.holdings()), patch('game.paga2.trade.unfriendly', return_value=set()):
            options = demands.propose(self.paga(2), screen, {})
        actions = {(o.action, o.payload.get('offer_id')) for o in options}
        self.assertIn(('TRADE_BUY', 11), actions)
        self.assertIn(('TRADE_DEMAND_REJECT', 12), actions)
        self.assertTrue(all(o.payload.get('required') for o in options if o.payload.get('offer_id')))
