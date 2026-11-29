"""Granice cen jednostki, jeden rodzaj towaru na ofertę i minimum 1 MLN (12 Nov 2026)."""
import unittest
from decimal import Decimal
from uuid import uuid4
from test_game_commerce import CommerceFixture
from game.finance_service import FinanceError
from game.trade_service import create_offer
from game import trade_prices


class PriceLimitTests(unittest.TestCase):
    def test_limits_follow_production_costs_with_margins(self):
        low,high=trade_prices.unit_limits('wegiel_kamienny')
        # minimum: kopalnia poz. 1 (2 MLD / 365 jedn. rocznie — wydobycie codzienne) −5%; maksimum: + technologie (75 pkt × cena punktu) +10%
        # 29 Nov 2026: wcześniej roczne wydobycie dzielono przez czas budowy (5 dni): 26 / 200 MLN
        self.assertEqual(low,5_000_000);self.assertEqual(high,40_000_000)
        self.assertEqual(trade_prices.unit_limits('kamien')[0],1_000_000)            # nie mniej niż 1 MLN
        for code in ('tanks','chip_natsyt','interceptor_ammunition','cemium'):
            low,high=trade_prices.unit_limits(code);self.assertLess(low,high);self.assertGreaterEqual(low,1_000_000)

    def test_mines_extract_daily_build_time_does_not_change_cost(self):
        # 29 Nov 2026: ostatnie pole MINE_RULES to czas budowy (uran 14 dni, cemium „miesiąc”), a wydobycie jest codzienne
        from game.paga2 import pricing
        from game.industry_catalog import MINE_RULES
        for code,(label,tech,costs,outputs,build) in MINE_RULES.items():
            self.assertAlmostEqual(pricing.unit_value(code),costs[0]*1e9/(outputs[0]*365),delta=1,msg=code)
        self.assertEqual(trade_prices.unit_limits('uran')[0],41_000_000)      # 20 MLD / 365 −5% (było 583 MLN)

    def test_offer_rules(self):
        self.assertIn('jeden rodzaj',trade_prices.check_offer({'zloto':1,'srebro':1},'100000000'))
        self.assertIsNone(trade_prices.check_offer({'wegiel_kamienny':10},'200000000'))    # 20 MLN za jedn.
        self.assertIn('poza dozwolonym',trade_prices.check_offer({'wegiel_kamienny':10},'40000000'))
        self.assertIn('poza dozwolonym',trade_prices.check_offer({'wegiel_kamienny':1},'60000000'))
        self.assertIn('1 MLN',trade_prices.check_offer({'kamien':1},'999999'))
        self.assertEqual(trade_prices.clamp('wegiel_kamienny',2,Decimal(1)),Decimal(10_000_000))


class OfferPriceTests(CommerceFixture):
    ENFORCE_TRADE_RULES=True
    def offer(self,cargo,price):
        return create_offer(1,dict(request_id=str(uuid4()),cargo=cargo,price=price,port_id=101,departure_rate='0'))

    def test_create_offer_enforces_rules(self):
        with self.assertRaisesRegex(FinanceError,'1 MLN'):self.offer({'wegiel_kamienny':5},'1000')
        with self.assertRaisesRegex(FinanceError,'poza dozwolonym'):self.offer({'wegiel_kamienny':5},'20000000')
        self.assertIsNotNone(self.offer({'wegiel_kamienny':5},'100000000'))
