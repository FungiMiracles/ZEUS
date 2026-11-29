"""29 Nov 2026: cena punktu rozwoju = PKB × 0,00005 (20–400 mln ROI), stała w kwartale rozliczeniowym."""
import unittest
from datetime import date, datetime
from sqlalchemy import text
from extensions import db
from game import research_pricing as pricing
from test_game_military import MilitaryFixture


class FormulaTests(unittest.TestCase):
    def test_formula_and_limits(self):
        self.assertEqual(pricing.price_for_gdp(3_000_000_000_000), 150_000_000)
        self.assertEqual(pricing.price_for_gdp(1_041_619_159_078), 52_080_958)      # Parmia (UAT)
        self.assertEqual(pricing.price_for_gdp(100_000_000_000), 20_000_000)        # 5 mln → dolny próg
        self.assertEqual(pricing.price_for_gdp(20_623_916_925_724), 400_000_000)    # Ozilandia — górny limit
        self.assertEqual(pricing.price_for_gdp(0), 20_000_000)


class QuarterTests(MilitaryFixture):
    def setUp(self):
        super().setUp()
        from models import PKBStateHistory
        PKBStateHistory.__table__.create(db.engine, checkfirst=True)
        db.session.execute(text('UPDATE panstwa SET panstwo_PKB=4000000000000 WHERE PANSTWO_ID=1')); db.session.commit()

    def history(self, day, old, new):
        from models import PKBStateHistory
        db.session.add(PKBStateHistory(id=1, panstwo_id=1, data_entenda=day, data_rzeczywista=datetime.now(), source='ANEKSJA', old_pkb=old, new_pkb=new, change_delta=new - old))
        db.session.commit()

    def test_calendar_quarter_without_financial_period(self):
        start, end = pricing.quarter_bounds(db.session, 99, datetime(3002, 8, 15))
        self.assertEqual((start, end), (datetime(3002, 7, 1), datetime(3002, 10, 1)))
        self.assertEqual(pricing.quarter_bounds(db.session, 99, datetime(3002, 11, 2))[1], datetime(3003, 1, 1))

    def test_price_follows_gdp_at_quarter_start(self):
        now = datetime(3002, 8, 15)
        self.assertEqual(pricing.point_price(db.session, 1, now), 200_000_000)       # bez zmian PKB — bieżące PKB
        # aneksja w trakcie kwartału: cena nadal z PKB na początek kwartału (do następnego kwartału)
        self.history(date(3002, 8, 1), 4_000_000_000_000, 6_000_000_000_000)
        db.session.execute(text('UPDATE panstwa SET panstwo_PKB=6000000000000 WHERE PANSTWO_ID=1')); db.session.commit()
        self.assertEqual(pricing.point_price(db.session, 1, now), 200_000_000)
        self.assertEqual(pricing.point_price(db.session, 1, datetime(3002, 10, 2)), 300_000_000)   # następny kwartał
        quote = pricing.quote(db.session, 1, now)
        self.assertEqual((quote['gdp'], quote['until']), (4_000_000_000_000, datetime(3002, 10, 1)))


if __name__ == '__main__':
    unittest.main()
