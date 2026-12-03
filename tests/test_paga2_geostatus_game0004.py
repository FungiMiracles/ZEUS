"""3 Dec 2026 (ZEUS-GAME-0004): status geopolityczny w decyzjach PAGA2 — przywileje, dążenie do awansu (WYM0035),
rywalizacja hegemonów i potęg kontynentalnych (WYM0026 c, WYM0027 d), konsekwencje sabotażu (WYM0036 f)."""
import unittest
from game.paga2 import geostatus, sabotage
from game.paga2.scoring import Option
from game.paga2.finance import loan_decision
from test_paga2_diplomacy import dctx


def ctx(statuses=None, checks=None, continents=None, influence=(), traits=None, categories=(), level='peace', relations=None):
    c = dctx(relations or {}, level=level)
    c.traits = {**c.traits, **(traits or {})}
    c.categories = list(categories)
    c._geostatus = {'status': statuses or {}, 'checks': checks or {}, 'continent': continents or {1: 1, 2: 1, 3: 1, 4: 2}, 'influence': set(influence)}
    c._sabotage = None
    return c


def option(action, target=None, stance='neutral'):
    return Option(key=action, domain='x', action=action, label=action, target=target, stance=stance)


CONTINENTAL_CHECKS = {'continental': [{'key': 'rail', 'label': 'Kolej', 'ok': False}, {'key': 'army', 'label': 'Armia', 'ok': True},
                                      {'key': 'gdp', 'label': 'PKB', 'ok': True}, {'key': 'airport', 'label': 'Lotnisko', 'ok': True}]}


class AmbitionTests(unittest.TestCase):
    def test_drive_depends_on_ambition_dominance_and_hegemonic_character(self):
        self.assertEqual(geostatus.drive(ctx(traits={'ambition': 50, 'regional_dominance': 50})), 0)
        self.assertEqual(geostatus.drive(ctx(traits={'ambition': 20, 'regional_dominance': 30})), 0)   # brak dążenia (WYM0035 b.ii)
        strong = geostatus.drive(ctx(traits={'ambition': 90, 'regional_dominance': 80}, categories=['hegemonic']))
        self.assertGreater(strong, .6)
        at_war = geostatus.drive(ctx(traits={'ambition': 90, 'regional_dominance': 80}, categories=['hegemonic'], level='war'))
        self.assertLess(at_war, strong)   # okoliczności osłabiają dążenie

    def test_bonus_only_for_options_meeting_missing_conditions_and_bounded(self):
        c = ctx({1: 'regional'}, CONTINENTAL_CHECKS, traits={'ambition': 100, 'regional_dominance': 100}, categories=['hegemonic'])
        value, info = geostatus.ambition(option('RAIL_BUILD'), c)
        self.assertGreater(value, 0); self.assertLessEqual(value, geostatus.MAX_AMBITION)
        self.assertEqual(info, {'cel': 'continental', 'warunki': ['rail']})
        self.assertEqual(geostatus.ambition(option('AIRPORT_BUILD'), c)[0], 0)   # warunek już spełniony
        self.assertEqual(geostatus.ambition(option('RAIL_BUILD'), ctx({1: 'regional'}, CONTINENTAL_CHECKS))[0], 0)   # neutralne cechy

    def test_hegemon_has_no_higher_goal(self):
        c = ctx({1: 'hegemon'}, traits={'ambition': 100}, categories=['hegemonic'])
        self.assertEqual(geostatus.ambition(option('RAIL_BUILD'), c), (0.0, None))


class RivalryTests(unittest.TestCase):
    def test_hegemon_targets_other_hegemon_with_espionage_and_sabotage(self):
        c = ctx({1: 'hegemon', 2: 'hegemon'})
        self.assertGreater(geostatus.rivalry(option('SABOTAGE_base', 2, 'hostile'), c)[0], 0)
        self.assertGreater(geostatus.rivalry(option('HYBRID_arson', 2, 'hostile'), c)[0], 0)
        self.assertEqual(geostatus.rivalry(option('SABOTAGE_base', 3, 'hostile'), c)[0], 0)   # 3 nie jest hegemonem

    def test_war_against_hegemon_only_with_bad_relations_militarism_and_revenge(self):
        calm = ctx({1: 'hegemon', 2: 'hegemon'}, relations={2: {'relation': 'zle', 'state': 'pokoj'}})
        self.assertEqual(geostatus.rivalry(option('WAR_PLAN_START', 2, 'hostile'), calm)[0], 0)
        hot = ctx({1: 'hegemon', 2: 'hegemon'}, traits={'militarism': 90, 'revenge': 90}, relations={2: {'relation': 'wrogie', 'state': 'pokoj'}})
        self.assertGreater(geostatus.rivalry(option('WAR_PLAN_START', 2, 'hostile'), hot)[0], 0)
        neutral = ctx({1: 'hegemon', 2: 'hegemon'}, traits={'militarism': 90, 'revenge': 90}, relations={2: {'relation': 'neutralne', 'state': 'pokoj'}})
        self.assertEqual(geostatus.rivalry(option('WAR_PLAN_START', 2, 'hostile'), neutral)[0], 0)

    def test_continental_power_counters_foreign_influence(self):
        c = ctx({1: 'continental'}, influence={4}, traits={'revenge': 80, 'regional_dominance': 80})
        self.assertGreater(geostatus.rivalry(option('STRIKE_mine', 4, 'hostile'), c)[0], 0)
        self.assertEqual(geostatus.rivalry(option('STRIKE_mine', 2, 'hostile'), c)[0], 0)


class PrivilegeTests(unittest.TestCase):
    def test_privileges_by_status_continent_and_neighbourhood(self):
        c = ctx({2: 'hegemon', 3: 'continental', 4: 'continental'})
        self.assertEqual(geostatus.privilege(c, 2, 'base'), 6.0)
        self.assertEqual(geostatus.privilege(c, 3, 'mine'), 5.0)      # ten sam kontynent
        self.assertEqual(geostatus.privilege(c, 4, 'mine'), 0.0)      # inny kontynent
        self.assertEqual(geostatus.privilege(c, 4, 'loan'), 1.0)
        regional = ctx({2: 'regional', 5: 'regional'})               # sąsiedzi: 2, 3
        self.assertEqual(geostatus.privilege(regional, 2, 'loan'), 1.3)
        self.assertEqual(geostatus.privilege(regional, 5, 'loan'), 1.0)
        significant = ctx({2: 'significant'})
        self.assertEqual(geostatus.privilege(significant, 2, 'relation'), 3.0)
        self.assertLess(geostatus.privilege(significant, 2, 'loan'), geostatus.privilege(regional, 2, 'loan'))   # słabiej niż potęgi

    def test_status_of_war_target_deters(self):
        c = ctx({2: 'hegemon'}, traits={'militarism': 50})
        self.assertLess(geostatus.war_caution(option('WAR_PLAN_START', 2, 'hostile'), c), 0)
        self.assertEqual(geostatus.war_caution(option('WAR_PLAN_START', 3, 'hostile'), c), 0)

    def test_loan_readiness_grows_with_status(self):
        _, base, _ = loan_decision(1e9, 100e9, 'neutralne', 50, 50)
        accept, share, note = loan_decision(1e9, 100e9, 'neutralne', 50, 50, status_factor=1.6)
        self.assertGreater(share, base); self.assertTrue(accept); self.assertIn('status geopolityczny', note)
        self.assertLessEqual(loan_decision(1e9, 100e9, 'sojusznicze', 0, 100, status_factor=1.6)[1], .9)


def detected(id, actor=5, at='2999-12-01T00:00:00'):
    return {'id': id, 'kind': 'HYBRID_DETECTED', 'actor': actor, 'target': 1, 'at': at, 'operation': 'sabotage', 'success': True}


class SabotageConsequenceTests(unittest.TestCase):
    def victim(self, attempts, **traits):
        c = ctx(traits=traits); c.memory['actions_against_us'] = [detected(i) for i in range(attempts)]
        return c

    def test_offers_blocked_for_frequent_culprit(self):
        self.assertEqual(sabotage.offer_blocked(self.victim(1)), set())
        self.assertEqual(sabotage.offer_blocked(self.victim(2, militarism=70, revenge=70, provocation=60)), {5})
        self.assertEqual(sabotage.offer_blocked(self.victim(3)), {5})

    def test_war_pressure_needs_repeated_attempts_militarism_and_revenge(self):
        self.assertEqual(sabotage.war_pressure(self.victim(5), option('WAR_PLAN_START', 5, 'hostile')), 0)
        angry = self.victim(4, militarism=80, revenge=80)
        self.assertGreater(sabotage.war_pressure(angry, option('WAR_PLAN_START', 5, 'hostile')), 0)
        self.assertEqual(sabotage.war_pressure(self.victim(2, militarism=80, revenge=80), option('WAR', 5, 'hostile')), 0)

    def test_sanction_candidates(self):
        self.assertEqual(sabotage.sanction_candidates(self.victim(1, revenge=90)), [])
        self.assertEqual(sabotage.sanction_candidates(self.victim(2, revenge=70, militarism=60)), [(5, 2)])


if __name__ == '__main__':
    unittest.main()
