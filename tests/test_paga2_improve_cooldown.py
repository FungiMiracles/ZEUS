"""28 Nov 2026: karencja 30 dni Entendy na propozycje poprawy stosunków państw bez gracza (PAGA2) po rozpatrzeniu poprzedniej."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from extensions import db
from game.diplomacy_models import DiplomaticAction
from game.diplomacy_service import create_action,decide_action,improvement_lock_until,DiplomacyError
from game.models import utc_now
from game_features_support import FeatureTestCase
import test_diplomacy_rules as rules
from models import DictStosunkiRelacja,DictStosunkiStan
from test_game_military import NOW

GOOD,COLD,NEUTRAL=4,7,6


class ImproveCooldownTests(FeatureTestCase):
    pair=rules.DiplomacyRuleTests.pair;npc=rules.DiplomacyRuleTests.npc

    def setUp(self):
        super().setUp();self.login(1)
        for id,name in rules.RELATIONS.items():
            if db.session.get(DictStosunkiRelacja,id) is None:db.session.add(DictStosunkiRelacja(relacja_id=id,relacja_nazwa=name))
        for id,name in [(9,'Wojna informacyjna'),(10,'Wojna hybrydowa'),(11,'Wojna kinetyczna (zamrożone)'),(12,'Okupacja')]:db.session.add(DictStosunkiStan(stan_id=id,stan_nazwa=name))
        db.session.commit()

    def propose(self,source,target,relation,at,**kw):
        action=create_action(db.session,source,target,'RELATION',relation,at,**kw);db.session.commit();return action

    def test_npc_improvement_locked_for_30_days_after_rejection_but_can_worsen(self):
        self.npc();self.pair(NEUTRAL)
        offer=self.propose(1,2,GOOD,NOW,npc=True)
        self.assertEqual(decide_action(db.session,offer.id,2,False,NOW+timedelta(days=2),user_id=2),'REJECTED');db.session.commit()
        self.assertIn('decided_game_at',db.session.get(DiplomaticAction,offer.id).params)
        with self.assertRaises(DiplomacyError) as error:self.propose(1,3,GOOD,NOW+timedelta(days=20),npc=True)
        self.assertIn('Karencja na propozycje poprawy stosunków',str(error.exception));db.session.rollback()
        with self.assertRaises(DiplomacyError):self.propose(1,2,GOOD,NOW+timedelta(days=31),npc=True)   # do 2+30 dnia
        db.session.rollback()
        self.assertEqual(self.propose(1,3,COLD,NOW+timedelta(days=20),npc=True).status,'APPLIED')        # pogorszenie bez karencji
        self.assertEqual(self.propose(1,2,GOOD,NOW+timedelta(days=33),npc=True).status,'PENDING')

    def test_acceptance_also_starts_cooldown(self):
        self.npc();self.pair(NEUTRAL)
        offer=self.propose(1,2,GOOD,NOW,npc=True)
        self.assertEqual(decide_action(db.session,offer.id,2,True,NOW,user_id=2),'ACCEPTED');db.session.commit()
        self.assertEqual(improvement_lock_until(db.session,1,NOW+timedelta(days=5)),NOW+timedelta(days=30))
        with self.assertRaises(DiplomacyError):self.propose(1,3,GOOD,NOW+timedelta(days=5),npc=True)

    def test_human_players_have_no_cooldown(self):
        self.pair(NEUTRAL)
        offer=self.propose(1,2,GOOD,NOW,sender_user_id=1)
        decide_action(db.session,offer.id,2,False,NOW,user_id=2);db.session.commit()
        self.assertEqual(self.propose(1,3,GOOD,NOW+timedelta(days=1),sender_user_id=1).status,'PENDING')

    def test_legacy_decision_uses_real_time_and_clock_speed(self):
        self.npc();self.pair(NEUTRAL)
        offer=self.propose(1,2,GOOD,NOW,npc=True)
        offer.status='REJECTED';offer.decided_at=utc_now()-timedelta(hours=24);db.session.commit()   # bez decided_game_at
        with patch('engine.clock.get_time_multiplier',return_value=12):
            self.assertLess(abs(improvement_lock_until(db.session,1,NOW)-(NOW+timedelta(days=18))),timedelta(minutes=30))   # 24 h × 12 = 12 dni temu
        with patch('engine.clock.get_time_multiplier',return_value=31):
            self.assertIsNone(improvement_lock_until(db.session,1,NOW))   # 24 h × 31 = 31 dni temu — karencja minęła

    def test_paga2_algorithm_skips_improvement_while_locked(self):
        from game.paga2.diplomacy import improvement_locked
        self.npc();self.pair(NEUTRAL)
        offer=self.propose(1,2,GOOD,NOW,npc=True)
        decide_action(db.session,offer.id,2,False,NOW,user_id=2);db.session.commit()
        self.assertIsNotNone(improvement_locked(SimpleNamespace(country_id=1,now=NOW+timedelta(days=10))))
        self.assertIsNone(improvement_locked(SimpleNamespace(country_id=1,now=NOW+timedelta(days=31))))
        self.assertIsNone(improvement_locked(SimpleNamespace(country_id=2,now=NOW)))



if __name__=='__main__':
    import unittest;unittest.main()
