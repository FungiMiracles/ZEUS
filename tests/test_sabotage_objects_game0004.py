"""3 Dec 2026 (ZEUS-GAME-0004 / WYM0036): sabotaż obiektów infrastruktury przez agenta wywiadu."""
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch
from sqlalchemy import select
from extensions import db
from models import Region, Miasto
from game.finance_service import FinanceError
from game.forum_models import GameNotification
from game.intelligence_models import IntelligenceMission, IntelligenceExpense, CounterIntelligence
from game.intelligence_service import complete_missions, HOSTILE, SABOTAGE
from game.military_models import MilitaryBase
from game import sabotage_service
from test_game_intelligence import IntelligenceFixture
from test_game_military import NOW


class SabotageTests(IntelligenceFixture):
    def setUp(self):
        super().setUp()
        known = patch('game.sabotage_service._known', side_effect=lambda session, country, kind: {self.enemy.id} if kind == 'bases' else set())
        known.start(); self.addCleanup(known.stop)

    def order(self, agent, kind='base', target_id=None, region_id=2):
        return self.operation('sabotage', agent_id=agent.id, target_kind=kind, target_id=target_id or self.enemy.id, region_id=region_id)

    def last(self):
        return db.session.scalar(select(IntelligenceMission).order_by(IntelligenceMission.id.desc()))

    def finish(self, rolls, days=30):
        with patch('game.intelligence_service.randbelow', side_effect=rolls), patch('game.sabotage_service.randbelow', side_effect=rolls[1:]):
            complete_missions(db.session, NOW + timedelta(days=days))
        db.session.commit(); db.session.expire_all()

    def test_level_table_matches_requirement(self):
        self.assertEqual([sabotage_service.chance(l) for l in range(1, 8)], [10, 15, 25, 35, 45, 60, 70])
        self.assertEqual([sabotage_service.max_damage(l) for l in range(1, 8)], [10, 15, 25, 30, 35, 45, 60])
        self.assertEqual([sabotage_service.cost(l) / 1e9 for l in range(1, 8)], [0.5, 0.5, 0.7, 0.9, 1.3, 1.7, 2.1])
        self.assertEqual([sabotage_service.days(l) for l in range(1, 8)], [5, 5, 8, 11, 14, 18, 21])
        self.assertIn(SABOTAGE, HOSTILE)

    def test_order_costs_level_price_and_lasts_level_days(self):
        agent = self.recruit(4); self.order(agent)
        mission = self.last()
        self.assertEqual(mission.kind, 'sabotage'); self.assertEqual(mission.target_country_id, 2)
        self.assertEqual(mission.ends_at - mission.starts_at, timedelta(days=11))
        self.assertEqual(mission.report['target'], {'kind': 'base', 'id': self.enemy.id, 'name': mission.report['target']['name'], 'level': 4})
        self.assertEqual(db.session.scalar(select(IntelligenceExpense.amount).order_by(IntelligenceExpense.id.desc())), 900_000_000)
        with self.assertRaises(FinanceError):
            self.order(agent)   # agent zajęty

    def test_successful_sabotage_damages_base_by_random_percent(self):
        agent = self.recruit(4); self.order(agent)
        self.finish([0, 29])   # sukces; uszkodzenie 30% (maks. dla poziomu 4)
        mission = self.last()
        self.assertTrue(mission.success)
        self.assertEqual(db.session.get(MilitaryBase, self.enemy.id).health, 70)
        self.assertEqual(mission.report['damage']['percent'], 30)
        self.assertEqual(mission.effective_chance, 35 * 95)   # kontrwywiad poziomu 1 — ochrona 5%
        victim = [n.system_text for n in db.session.scalars(select(GameNotification).where(GameNotification.user_id == 2))]
        self.assertTrue(any('Sabotaż obiektu' in text and '100% → 70%' in text for text in victim))

    def test_failed_attempt_captures_agent_and_reveals_culprit(self):
        db.session.add(CounterIntelligence(panstwo_id=2, level=7)); db.session.commit()
        agent = self.recruit(1); self.order(agent)
        self.finish([9999, 0])   # porażka; schwytanie (ochrona 75%)
        mission = self.last()
        self.assertFalse(mission.success)
        self.assertTrue(mission.report['captured']); self.assertTrue(mission.report['attributed'])
        self.assertEqual(db.session.get(MilitaryBase, self.enemy.id).health, 100)
        victim = [n.system_text for n in db.session.scalars(select(GameNotification).where(GameNotification.user_id == 2))]
        self.assertTrue(any('ustalił sprawcę' in text for text in victim))

    def test_sabotage_can_destroy_weak_base(self):
        db.session.get(MilitaryBase, self.enemy.id).health = 1; db.session.commit()
        agent = self.recruit(7); self.order(agent)
        with patch('game.military_destruction.destroy_base') as destroy:
            self.finish([0, 0])
        self.assertTrue(self.last().report['damage']['destroyed']); destroy.assert_called_once()

    def test_unknown_own_or_other_region_objects_are_rejected(self):
        agent = self.recruit(3)
        own = MilitaryBase(panstwo_id=1, region_id=1, kind='land', level=1, garrison={}, map_x=0, map_y=0)
        db.session.add(own); db.session.commit()
        for kind, target, region in [('base', own.id, 1), ('base', self.enemy.id, 1), ('power', 999, 2), ('tank', 1, 2)]:
            with self.subTest(kind=kind, target=target), self.assertRaises(FinanceError):
                self.order(agent, kind, target, region)
        with patch('game.sabotage_service._known', return_value=set()), self.assertRaises(FinanceError):
            self.order(agent)   # baza nierozpoznana przez wywiad

    def test_target_gone_before_completion_cancels(self):
        agent = self.recruit(2); self.order(agent)
        db.session.delete(db.session.get(MilitaryBase, self.enemy.id)); db.session.commit()
        self.finish([0, 0])
        mission = self.last()
        self.assertFalse(mission.success); self.assertTrue(mission.report['invalid_target'])

    def test_factory_sabotage_without_intelligence(self):
        from game.research_models import AmmunitionFactory
        factory = AmmunitionFactory(panstwo_id=2, region_id=2, budget_id=1, map_x=100, map_y=0, cost=2000000000, produced_at=NOW,
                                    created_game_at=NOW, request_id=str(uuid4()), production_target=10**6)
        db.session.add(factory); db.session.commit()
        self.assertIn(('factory', factory.id), {(t['kind'], t['id']) for t in sabotage_service.targets(db.session, 1, 2, NOW)})
        agent = self.recruit(7); self.order(agent, 'factory', factory.id)
        with patch('game.research_service.settle_production'):
            self.finish([0, 59])
        self.assertEqual(db.session.get(AmmunitionFactory, factory.id).health, 40)

    def test_rail_line_sabotage_lowers_region_rail_infrastructure(self):
        from game.rail_models import RailLine
        RailLine.__table__.create(db.engine, checkfirst=True)
        db.session.get(Region, 2).region_stan_infra_kolejowej = 80
        db.session.add_all([Miasto(miasto_id=21, miasto_nazwa='Wrogie', miasto_kod='WRG', panstwo_id=2, region_id=2, miasto_populacja=1000, czy_na_mapie='TAK'),
                            Miasto(miasto_id=22, miasto_nazwa='Drugie', miasto_kod='DRG', panstwo_id=2, region_id=2, miasto_populacja=1000, czy_na_mapie='TAK')])
        line = RailLine(initiator_id=2, city_a_id=21, city_b_id=22, path=[[0, 0], [1, 1]], distance_km=100, cost=0, shares={}, build_days=1,
                        status='ACTIVE', starts_at=NOW - timedelta(days=5), ready_at=NOW - timedelta(days=1), request_id=str(uuid4()))
        db.session.add(line); db.session.commit()
        agent = self.recruit(6); self.order(agent, 'rail', line.id)
        self.assertIn('Linia kolejowa Wrogie — Drugie', self.last().region_name)
        self.finish([0, 24])   # uszkodzenie 25%
        self.assertEqual(db.session.get(Region, 2).region_stan_infra_kolejowej, 60)
        self.assertEqual(self.last().report['damage']['kind'], 'rail')
