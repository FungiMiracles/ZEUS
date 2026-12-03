"""ZEUS-GAME-0004 (3 Dec 2026): geopolityczny status państwa — WYM0024–WYM0030, WYM0034 b, WYM0037, przywileje budżetowe i MFW."""
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import patch
import unittest

from sqlalchemy import select, func
from extensions import db
from models import Zdarzenie
from game.forum_models import GameNotification
from game import geopolitics as geo
from game_features_support import FeatureTestCase

NOW = datetime(3002, 2, 10, 12, 0)          # I kwartał 3002


def facts(**extra):
    base = {'continent': 1, 'name': 'X', 'gdp': 1000, 'holdings': {code: 1 for code in geo.WEAPONS}, 'warheads': 1,
            'army_size': 1000, 'training': [700, 700, 700], 'training_avg': 700, 'trained_army': 7000,
            'producible': set(geo.WEAPONS), 'nuclear_producible': True, 'chips': set(geo.CHIPS), 'naval_landing': True,
            'bases_abroad': [(10, 2), (11, 2), (12, 3), (13, 3), (14, 3)], 'missile_platform': True,
            'cities': 10, 'rail_cities': 5, 'rail_share': Decimal('0.5'), 'airports': 2, 'ports': 2, 'satellite': True, 'loans_given': 1}
    base.update(extra)
    return base


class TransitionRuleTests(unittest.TestCase):
    """WYM0024 c, d: awans od razu, degradacja po dwóch okresach budżetowych, powrót warunków przerywa zwłokę."""

    def test_promotion_is_immediate(self):
        self.assertEqual(geo.transition('peripheral', 'regional', None, 100), ('regional', None, 'promotion'))

    def test_failing_conditions_starts_grace_without_demotion(self):
        self.assertEqual(geo.transition('regional', 'significant', None, 100), ('regional', 100, None))
        self.assertEqual(geo.transition('regional', 'significant', 100, 101), ('regional', 100, None))

    def test_demotion_after_two_budget_periods(self):
        self.assertEqual(geo.transition('regional', 'significant', 100, 102), ('significant', None, 'demotion'))

    def test_recovered_conditions_cancel_grace(self):
        self.assertEqual(geo.transition('regional', 'regional', 100, 101), ('regional', None, None))

    def test_period_ordinal_counts_quarters_and_old_half_years(self):
        self.assertEqual(geo.period_ordinal(datetime(3002, 4, 1)) - geo.period_ordinal(datetime(3002, 3, 31)), 1)
        self.assertEqual(geo.period_ordinal(datetime(3003, 1, 1)) - geo.period_ordinal(datetime(3002, 12, 31)), 1)
        self.assertEqual(geo.period_ordinal(datetime(3001, 10, 1)) - geo.period_ordinal(datetime(3001, 9, 30)), 1)


class ConditionTests(unittest.TestCase):
    def ok(self, items):
        return {item['key']: item['ok'] for item in items}

    def test_hegemon_requires_all_conditions(self):
        self.assertTrue(geo._met(geo.hegemon_checks(facts(), {'gdp_rank': 3})))
        self.assertFalse(geo._met(geo.hegemon_checks(facts(), {'gdp_rank': 4})))
        result = self.ok(geo.hegemon_checks(facts(training=[700, 600, 700]), {'gdp_rank': 1}))
        self.assertFalse(result['training'], 'każdy rodzaj sił > 600 (600 nie wystarcza)')

    def test_hegemon_bases_on_two_foreign_continents(self):
        one_continent = facts(bases_abroad=[(10, 2)] * 5)
        self.assertFalse(self.ok(geo.hegemon_checks(one_continent, {'gdp_rank': 1}))['bases'])
        own_continent = facts(bases_abroad=[(10, 1)] * 3 + [(11, 2), (12, 3)])
        self.assertFalse(self.ok(geo.hegemon_checks(own_continent, {'gdp_rank': 1}))['bases'], 'bazy na własnym kontynencie się nie liczą')

    def test_hegemon_production_includes_shipyard_ships(self):
        result = self.ok(geo.hegemon_checks(facts(producible=set(geo.WEAPONS) - {'carriers'}), {'gdp_rank': 1}))
        self.assertFalse(result['production'])
        self.assertEqual(geo.WEAPONS['carriers'][2:4], ('shipyard', 3))

    def test_rail_needs_half_of_visible_cities(self):
        self.assertFalse(self.ok(geo.regional_checks(facts(rail_share=Decimal('0.49')), {}))['rail'])
        self.assertTrue(self.ok(geo.regional_checks(facts(), {}))['rail'])

    def test_significant_counts_only_mined_and_produced_exports(self):
        ranking = {'exports': ({'tanks'}, {'zelazo', 'wegiel_kamienny', 'zloto'}), 'mined': {'zelazo', 'wegiel_kamienny'}}
        result = self.ok(geo.significant_checks(facts(training_avg=300), ranking))
        self.assertTrue(result['arms_export'])
        self.assertFalse(result['resource_export'], 'złoto sprzedane, ale niewydobywane')

    def test_missiles_need_launch_platform(self):
        ranking = {'exports': (set(), set()), 'mined': set()}
        self.assertFalse(self.ok(geo.significant_checks(facts(missile_platform=False), ranking))['missiles'])


class EvaluateTests(unittest.TestCase):
    """Rozstrzygnięcia między państwami: jedna potęga kontynentalna, brak potęgi przy hegemonie, potęga regionalna wśród sąsiadów."""

    def run_eval(self, data, graph, current=None):
        session = NS()
        with patch.object(geo, '_sovereign_countries', return_value={c: {'name': str(c), 'continent': f['continent']} for c, f in data.items()}), \
             patch.object(geo, '_facts', side_effect=lambda s, c, info, now: data[c]), \
             patch.object(geo, 'ready', return_value=False), \
             patch.object(geo, '_exports', return_value=(set(), set())), patch.object(geo, '_mined', return_value=set()), \
             patch('game.paga2.geography.World', return_value=NS(country_graph=lambda: graph)):
            return geo.evaluate(session, NOW, current or {})

    def weak(self, **extra):
        values = dict(warheads=0, bases_abroad=[], producible=set(), nuclear_producible=False, training=[300, 300, 300],
                      training_avg=300, airports=0, ports=0)
        values.update(extra)
        return facts(**values)

    def test_continental_power_has_highest_gdp_army_and_bases(self):
        data = {1: facts(warheads=0, gdp=900, army_size=5000, trained_army=50000, bases_abroad=[(2, 1)]),
                2: self.weak(gdp=500, army_size=100, trained_army=300), 3: self.weak(gdp=100, army_size=50, trained_army=150)}
        result = self.run_eval(data, {1: [2], 2: [1, 3], 3: [2]})
        self.assertEqual(result[1]['qualified'], 'continental')
        self.assertEqual(result[2]['qualified'], 'peripheral')

    def test_no_continental_power_on_continent_of_hegemon(self):
        data = {1: facts(gdp=900, army_size=5000, trained_army=50000), 2: facts(warheads=0, gdp=800, army_size=6000, trained_army=60000, bases_abroad=[(3, 1)])}
        result = self.run_eval(data, {})
        self.assertEqual(result[1]['qualified'], 'hegemon')
        self.assertNotEqual(result[2]['qualified'], 'continental')

    def test_regional_power_ignores_continental_neighbour(self):
        data = {1: facts(warheads=0, gdp=900, army_size=9000, trained_army=90000, bases_abroad=[(3, 1)], continent=1),
                2: self.weak(gdp=500, army_size=800, continent=1, producible={'tanks', 'drones'}, airports=1, training=[400, 400, 400], training_avg=400),
                3: self.weak(gdp=100, army_size=50, continent=1)}
        result = self.run_eval(data, {1: [2], 2: [1, 3], 3: [2]})
        self.assertEqual(result[1]['qualified'], 'continental')
        self.assertEqual(result[2]['qualified'], 'regional', 'PKB i armia potęgi kontynentalnej nie są brane pod uwagę')


class GeoFixture(FeatureTestCase):
    def setUp(self):
        super().setUp()
        for model in (geo.GeoStatus, geo.GeoStatusChange):
            model.__table__.create(db.engine, checkfirst=True)
        p = patch('game.paga_ai_actor.configured', return_value=False);p.start();self.addCleanup(p.stop)

    def evaluation(self, **levels):
        return {int(c[1:]): {'qualified': level, 'details': {}, 'facts': {'continent': 1, 'gdp': 1}} for c, level in levels.items()}


class SettleTests(GeoFixture):

    def test_first_run_assigns_without_world_event_but_with_window(self):
        geo.settle(db.session, NOW, self.evaluation(c1='regional', c2='peripheral'));db.session.commit()
        self.assertEqual(geo.status_of(db.session, 1), 'regional')
        self.assertEqual(self.count(Zdarzenie), 0)
        self.assertEqual(geo.pending_promotion(db.session, 1)['code'], 'regional')
        self.assertIsNone(geo.pending_promotion(db.session, 2))

    def test_promotion_publishes_world_event_and_notification(self):
        geo.settle(db.session, NOW, self.evaluation(c1='peripheral'));db.session.commit()
        changes = geo.settle(db.session, NOW, self.evaluation(c1='significant'));db.session.commit()
        self.assertEqual(changes, [(1, 'peripheral', 'significant', 'promotion')])
        event = db.session.scalar(select(Zdarzenie))
        self.assertEqual(event.zdarzenie_typ, geo.EVENT_TYPE)
        self.assertIn('państwo znaczące', event.opis_wygenerowany)
        texts = list(db.session.scalars(select(GameNotification.system_text).where(GameNotification.user_id == 1)))
        self.assertTrue(any(text.startswith('Status geopolityczny:') for text in texts))
        self.assertEqual(geo.mark_seen(db.session, 1), 1);db.session.commit()
        self.assertIsNone(geo.pending_promotion(db.session, 1))

    def test_demotion_waits_two_budget_periods_and_is_published(self):
        geo.settle(db.session, NOW, self.evaluation(c1='regional'));db.session.commit()
        geo.settle(db.session, NOW, self.evaluation(c1='peripheral'));db.session.commit()
        self.assertEqual(geo.status_of(db.session, 1), 'regional', 'zwłoka — status bez zmian')
        warning = db.session.scalar(select(func.count()).select_from(GameNotification).where(GameNotification.system_text.like('%nie spełnia już warunków%')))
        self.assertEqual(warning, 1)
        geo.settle(db.session, datetime(3002, 5, 1), self.evaluation(c1='peripheral'));db.session.commit()
        self.assertEqual(geo.status_of(db.session, 1), 'regional', 'jeden okres później — nadal zwłoka')
        changes = geo.settle(db.session, datetime(3002, 7, 1), self.evaluation(c1='peripheral'));db.session.commit()
        self.assertEqual(changes, [(1, 'regional', 'peripheral', 'demotion')])
        self.assertEqual(self.count(Zdarzenie), 1)

    def test_recovery_during_grace_keeps_status(self):
        geo.settle(db.session, NOW, self.evaluation(c1='regional'));db.session.commit()
        geo.settle(db.session, NOW, self.evaluation(c1='significant'));db.session.commit()
        geo.settle(db.session, datetime(3002, 5, 1), self.evaluation(c1='regional'));db.session.commit()
        changes = geo.settle(db.session, datetime(3002, 8, 1), self.evaluation(c1='regional'));db.session.commit()
        self.assertEqual(changes, [])
        row = db.session.get(geo.GeoStatus, 1)
        self.assertEqual((row.status, row.grace_period), ('regional', None))

    def test_second_continental_power_on_continent_replaces_previous(self):
        geo.settle(db.session, NOW, self.evaluation(c1='continental', c2='peripheral'));db.session.commit()
        changes = geo.settle(db.session, NOW, self.evaluation(c1='regional', c2='continental'));db.session.commit()
        self.assertIn((2, 'peripheral', 'continental', 'promotion'), changes)
        self.assertIn((1, 'continental', 'regional', 'demotion'), changes)

    def test_view_lists_five_orbs_and_reached_levels(self):
        geo.settle(db.session, NOW, self.evaluation(c1='regional'));db.session.commit()
        view = geo.view(db.session, 1)
        self.assertEqual([step['code'] for step in view['path']], list(geo.ORDER))
        self.assertEqual([step['reached'] for step in view['path']], [True, True, True, False, False])

    def test_badges_default_to_peripheral(self):
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        badges = geo.badges(db.session)
        self.assertEqual(badges['1']['label'], 'Hegemon')
        self.assertEqual(badges['3']['code'], 'peripheral')


class PrivilegeTests(GeoFixture):
    def test_budget_bonus_rates(self):
        for level, rate in (('hegemon', '0.11'), ('continental', '0.09'), ('regional', '0.06'), ('significant', '0.03'), ('peripheral', '0')):
            self.assertEqual(geo.STATUSES[level]['bonus'], Decimal(rate))
        self.assertEqual(geo.budget_bonus_rate(db.session, 1), Decimal('0'))

    def test_status_income_is_added_after_all_other_income(self):
        from game.finance_service import calculate_budget
        shares = {code: Decimal('0') for code in __import__('game.finance_service', fromlist=['EXPENDITURE_CODES']).EXPENDITURE_CODES}
        plain = calculate_budget(Decimal('1000000'), 1000, Decimal('0'), Decimal('10'), Decimal('0'), shares, share=Decimal('0.25'), air_income=Decimal('100'))
        bonus = calculate_budget(Decimal('1000000'), 1000, Decimal('0'), Decimal('10'), Decimal('0'), shares, share=Decimal('0.25'), air_income=Decimal('100'),
                                 status_bonus_rate=Decimal('0.11'))
        income = plain['tax_total'] + plain['rail_income'] + plain['air_income']
        self.assertEqual(bonus['status_income'], (income * Decimal('0.11')).quantize(Decimal('0.01')))
        self.assertEqual(bonus['budget_total'], plain['budget_total'] + bonus['status_income'])
        self.assertEqual(plain['status_income'], Decimal('0.00'))

    def test_imf_share_by_status(self):
        from game.imf import country_limit
        pool = Decimal('1000')
        self.assertEqual(country_limit(pool, db.session, 1), Decimal('100.00'))
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon', c2='continental'));db.session.commit()
        self.assertEqual(country_limit(pool, db.session, 1), Decimal('300.00'))
        self.assertEqual(country_limit(pool, db.session, 2), Decimal('200.00'))
        self.assertEqual(country_limit(pool), Decimal('100.00'))


class SanctionFixture(GeoFixture):
    def setUp(self):
        super().setUp()
        from game.sanctions import Sanction
        Sanction.__table__.create(db.engine, checkfirst=True)
        p = patch('game.finance_service.game_now', return_value=NOW);p.start();self.addCleanup(p.stop)

    def impose(self, user=1, target=2, goods=('zelazo',), months=6):
        from uuid import uuid4
        from game.sanctions import impose
        return impose(user, {'request_id': str(uuid4()), 'target_id': target, 'goods': list(goods), 'months': months})

    def relation(self, a, b, relation_id):
        from models import Stosunki
        db.session.add(Stosunki(PANSTWO_ID=a, PANSTWO_ID2=b, relacja_id=relation_id, stan_id=1));db.session.commit()


class SanctionTests(SanctionFixture):
    """WYM0033: nakładanie sankcji, blokada sprzedaży i zakupu, wymuszone wykluczenia, odporność hegemona, wygasanie."""

    def test_only_hegemon_or_continental_power_may_impose(self):
        from game.finance_service import FinanceError
        geo.settle(db.session, NOW, self.evaluation(c1='regional'));db.session.commit()
        with self.assertRaises(FinanceError):
            self.impose()

    def test_continental_power_only_on_own_continent(self):
        from models import Panstwo
        from game.finance_service import FinanceError
        from sqlalchemy import update
        for id, continent in ((1, 1), (2, 1), (3, 2)):
            db.session.execute(update(Panstwo).where(Panstwo.PANSTWO_ID == id).values(kontynent_id=continent))
        db.session.commit()
        geo.settle(db.session, NOW, self.evaluation(c1='continental'));db.session.commit()
        self.assertTrue(self.impose(target=2))
        with self.assertRaises(FinanceError):
            self.impose(target=3)

    def test_duration_must_be_3_6_9_or_12_months(self):
        from game.finance_service import FinanceError
        from game.sanctions import Sanction
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        with self.assertRaises(FinanceError):
            self.impose(months=4)
        sanction = db.session.get(Sanction, self.impose(months=12))
        self.assertEqual(sanction.ends_at, datetime(3003, 2, 10, 12, 0))
        self.assertEqual(db.session.scalar(select(func.count()).select_from(Zdarzenie).where(Zdarzenie.zdarzenie_typ == 'SANKCJE_GOSPODARCZE')), 1)

    def test_blocks_sales_and_purchases_of_chosen_goods_for_bound_countries(self):
        from game.sanctions import blocking, exclusions_for
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        self.impose(target=2, goods=('zelazo',));db.session.expire_all()
        self.assertIsNotNone(blocking(db.session, 3, 2, {'zelazo': 5}), 'państwo 3 (neutralne wobec hegemona) nie sprzeda żelaza')
        self.assertIsNotNone(blocking(db.session, 2, 3, {'zelazo': 5}), 'ani nie kupi go od państwa objętego sankcjami')
        self.assertIsNone(blocking(db.session, 3, 2, {'wegiel_kamienny': 5}), 'inne towary bez ograniczeń')
        self.assertEqual(exclusions_for(db.session, 3, {'zelazo': 1}), {2})
        self.assertEqual(exclusions_for(db.session, 3, {'zloto': 1}), set())

    def test_hostile_countries_are_not_bound(self):
        from game.sanctions import blocking
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        self.relation(3, 1, 10)       # Wrogie
        self.impose(target=2);db.session.expire_all()
        self.assertIsNone(blocking(db.session, 3, 2, {'zelazo': 5}))

    def test_sanctions_do_not_affect_a_hegemon(self):
        from game.sanctions import blocking
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon', c2='hegemon'));db.session.commit()
        self.impose(target=2);db.session.expire_all()
        self.assertIsNone(blocking(db.session, 3, 2, {'zelazo': 5}))

    def test_sanctions_end_when_imposer_loses_status(self):
        from game.sanctions import blocking, Sanction
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        id = self.impose(target=2)
        geo.settle(db.session, NOW, self.evaluation(c1='peripheral'));db.session.commit()          # zwłoka — sankcje trwają
        self.assertEqual(db.session.get(Sanction, id).status, 'active')
        geo.settle(db.session, datetime(3002, 7, 1), self.evaluation(c1='peripheral'));db.session.commit()
        db.session.expire_all()
        self.assertEqual(db.session.get(Sanction, id).status, 'revoked')
        self.assertIsNone(blocking(db.session, 3, 2, {'zelazo': 5}, datetime(3002, 7, 2)))

    def test_lift_by_imposer(self):
        from game.sanctions import lift, Sanction
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon'));db.session.commit()
        id = self.impose(target=2)
        lift(1, {'sanction_id': id});db.session.expire_all()
        self.assertEqual(db.session.get(Sanction, id).status, 'lifted')


if __name__ == '__main__':
    unittest.main()


class PagaSanctionOptionTests(SanctionFixture):
    """WYM0036 f / WYM0027 d: hegemon lub potęga kontynentalna PAGA2 nakłada sankcje na częstego sprawcę sabotażu."""

    def paga_ctx(self, statuses, attempts=2, **traits):
        from test_paga2_geostatus_game0004 import ctx, detected
        c = ctx(statuses, traits={'revenge': 80, 'militarism': 70, **traits})
        c.memory['actions_against_us'] = [detected(i, actor=2) for i in range(attempts)]
        return c

    def test_sanction_option_for_frequent_culprit_when_entitled(self):
        from game.paga2.diplomacy import sanction_options
        geo.settle(db.session, NOW, self.evaluation(c1='hegemon', c2='regional'));db.session.commit()
        options = sanction_options(self.paga_ctx({1: 'hegemon', 2: 'regional'}))
        self.assertEqual([(o.action, o.target) for o in options], [('SANCTIONS', 2)])
        self.assertIn(options[0].payload['months'], (3, 6, 9, 12))
        self.assertEqual(sanction_options(self.paga_ctx({1: 'regional', 2: 'regional'})), [])     # brak uprawnienia
        self.assertEqual(sanction_options(self.paga_ctx({1: 'hegemon', 2: 'hegemon'})), [])      # hegemon odporny
        self.assertEqual(sanction_options(self.paga_ctx({1: 'hegemon', 2: 'regional'}, attempts=1)), [])
        self.impose(1, 2)
        self.assertEqual(sanction_options(self.paga_ctx({1: 'hegemon', 2: 'regional'})), [])     # sankcje już obowiązują
