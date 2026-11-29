"""29 Nov 2026: pamięć operacji odrzuconych przez grę — opcja odrzucona nie wraca w każdym przebiegu (przerwa rośnie
z liczbą odrzuceń), a nieudana próba nie zajmuje miejsca w limicie działań przebiegu."""
import unittest
from datetime import datetime,timedelta
from extensions import db
from game.paga2 import rejections
from game.paga2.models import Paga2Profile,Paga2Decision,Paga2CountryState
from test_paga2_foundation import Paga2Fixture
from test_paga2_engine import adapter

START=datetime(3000,1,1)


class CooldownTests(unittest.TestCase):
    def test_cooldown_grows_with_rejections(self):
        found={'k':(1,START,'Sąsiad nie ma gracza')}
        self.assertIn('Sąsiad nie ma gracza',rejections.blocked(found,'k',START+timedelta(hours=23)))
        self.assertIsNone(rejections.blocked(found,'k',START+timedelta(days=1)))
        self.assertIsNotNone(rejections.blocked({'k':(2,START,'x')},'k',START+timedelta(days=2)))
        self.assertIsNone(rejections.blocked({'k':(2,START,'x')},'k',START+timedelta(days=3)))
        self.assertIsNotNone(rejections.blocked({'k':(50,START,'x')},'k',START+timedelta(days=9)))
        self.assertIsNone(rejections.blocked({'k':(50,START,'x')},'k',START+timedelta(days=10)))
        self.assertIsNone(rejections.blocked(found,'other',START))


class EngineRejectionTests(Paga2Fixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        from game.paga_relationships import PagaRelationship
        from models import Stosunki,DictStosunkiRelacja,DictStosunkiStan
        for model in (PagaRelationship,Paga2CountryState,Stosunki,DictStosunkiRelacja,DictStosunkiStan):model.__table__.create(db.engine,checkfirst=True)

    def run_engine(self,adapters,now,key):
        from game.paga2.engine import run
        return db.session.get(Paga2Decision,run(self.app,1,'CYCLIC','test',request_key=key,adapters=adapters,now=now),populate_existing=True)

    def test_rejected_option_waits_and_is_retried_after_cooldown(self):
        options=[dict(key='rail:international:1:2',domain='economy',action='RAIL_INTERNATIONAL',label='kolej',base=30)]
        item,executed=adapter('a',options,results={'rail:international:1:2':{'status':400,'error':'Sąsiad nie ma gracza, który mógłby zaakceptować współfinansowanie.'}})
        self.assertEqual(self.run_engine([item],START,'k1').status,'REJECTED')
        row=self.run_engine([item],START+timedelta(hours=2),'k2')                 # kolejny przebieg: bez ponownej próby
        self.assertEqual((row.status,executed),('PASSIVE',['rail:international:1:2']))
        blocked=next(o for o in row.options if o['key']=='rail:international:1:2')
        self.assertFalse(blocked['feasible']);self.assertIn('odrzuciła tę operację 1×',blocked['blocked'])
        self.run_engine([item],START+timedelta(days=1,hours=1),'k3')              # po dniu — ponowna próba
        self.assertEqual(len(executed),2)
        self.run_engine([item],START+timedelta(days=3),'k4')                      # po 2. odrzuceniu przerwa 3 dni
        self.assertEqual(len(executed),2)

    def test_failed_attempt_does_not_use_the_action_limit(self):
        profile=db.session.get(Paga2Profile,1);profile.traits={**profile.traits,'ambition':0};db.session.commit()   # limit: 1 działanie
        item,executed=adapter('a',[dict(key='bad1',domain='economy',action='A',label='a',base=40),dict(key='bad2',domain='economy',action='B',label='b',base=38),
                                   dict(key='good',domain='economy',action='C',label='c',base=30),dict(key='more',domain='economy',action='D',label='d',base=28)],
                              results={'bad1':{'status':400,'error':'x'},'bad2':{'status':409,'error':'y'}})
        row=self.run_engine([item],START,'k1')
        self.assertEqual(executed,['bad1','bad2','good'])   # dwie nieudane próby, potem jedno udane działanie (limit 1)
        self.assertEqual((row.status,row.action),('EXECUTED','C'))

    def test_failed_attempts_per_run_are_capped(self):
        from game.paga2.engine import MAX_FAILED_ATTEMPTS
        options=[dict(key=f'bad{i}',domain='economy',action='A',label='a',base=40-i) for i in range(6)]
        item,executed=adapter('a',options,results={f'bad{i}':{'status':400,'error':'x'} for i in range(6)})
        self.run_engine([item],START,'k1')
        self.assertEqual(len(executed),MAX_FAILED_ATTEMPTS)


if __name__=='__main__':
    unittest.main()
