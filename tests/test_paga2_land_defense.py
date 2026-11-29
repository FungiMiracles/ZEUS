"""29 Nov 2026: aktywna obrona lądowa PAGA2 — przechwycenie wrogiej armii w marszu, obrona miasta, na które idzie,
obsadzenie miast przygranicznych w czasie wojny, powrót oddziałów po wojnie i anulowanie przemarszu (jak gracz)."""
import unittest
from datetime import timedelta
from unittest.mock import patch
from game.paga2 import land_defense,war
from test_paga2_defense import forces,base
from test_paga2_war import wctx,screen


def stamp(moment):return moment.isoformat()+'Z'


class LandDefenseTests(unittest.TestCase):
    def setUp(self):
        self.intel={'targets':{},'training':{},'marching':set()}
        for target in (patch('game.paga2.war.km',lambda ctx,a,b:abs(a[0]-b[0])*100),patch('game.paga2.war.battle_intel',lambda ctx:self.intel)):
            target.start();self.addCleanup(target.stop)
        self.c=wctx(traits={'loss_tolerance':50})

    def land(self,id=1,region=1,x=0.0,soldiers=20000,armored=500,tanks=500):
        b=base(id,kind='land',region=region,garrison={'soldiers':soldiers,'armored':armored,'tanks':tanks},x=x);b.operational=True;return b

    def enemy(self,id=900,target_kind='city',target_city=500,target_base=None,hours=10,units=None,country=7):
        now=self.c.now
        return {'id':id,'countryId':country,'role':'invasion','status':'MARCHING','targetKind':target_kind,'targetCityId':target_city,'targetBaseId':target_base,
                'targetCountryId':1,'targetRegionId':1,'targetName':'Stolica','units':units or {'soldiers':3000,'armored':0,'tanks':0},
                'source':[10.0,0.0],'target':[0.0,0.0],'route':None,'startsAt':stamp(now-timedelta(hours=hours)),'arrivesAt':stamp(now+timedelta(hours=hours)),'borderAt':stamp(now)}

    def options(self,armies,bases,cities=None):
        config={'cities':cities if cities is not None else {'500':{'countryId':1,'regionId':'1','point':[0.0,0.0],'name':'Stolica'}}}
        f=forces(bases=bases,army={'wyszkolenie_ladowe':100})
        return land_defense.defense_options(self.c,f,screen(armies=armies),config,{7})

    def test_city_under_attack_gets_defense_and_army_is_intercepted(self):
        by={o.action:o for o in self.options([self.enemy()],[self.land()])}
        city=by['CITY_DEFENSE'];intercept=by['INTERCEPT']
        self.assertEqual((city.payload['city_id'],city.payload['base_id']),(500,1))
        self.assertTrue(city.payload['required']);self.assertTrue(intercept.payload['required'])
        enemy=3000*land_defense.UNKNOWN_TRAINING*land_defense.margin(self.c)
        self.assertGreaterEqual(land_defense.weighted(city.payload),enemy)                         # obrona z przewagą
        self.assertLess(city.payload['soldiers'],20000)                                             # nie cały garnizon
        self.assertGreaterEqual(land_defense.weighted(intercept.payload),enemy)
        # Przydział do obrony miasta zmniejsza garnizon dostępny do przechwycenia (bez konfliktu w jednym przebiegu).
        used={u:city.payload[u]+intercept.payload[u] for u in land_defense.UNITS}
        self.assertTrue(all(used[u]<={'soldiers':20000,'armored':500,'tanks':500}[u] for u in used))
        self.assertEqual((intercept.payload['army_id'],intercept.payload['source_base_id']),(900,1))

    def test_no_reaction_without_war_or_when_too_weak_or_too_far(self):
        self.assertEqual(self.options([{**self.enemy(),'countryId':8}],[self.land()]),[])                      # bez wojny z państwem armii
        self.assertEqual(self.options([self.enemy()],[self.land(soldiers=100,armored=0,tanks=0)]),[])           # za słaby garnizon
        far=self.land(x=-500.0,region=2)                                                                        # 50 000 km — nie zdąży
        self.assertEqual(self.options([self.enemy()],[far]),[])

    def test_already_intercepted_army_and_defended_city(self):
        own_intercept={'id':5,'countryId':1,'role':'intercept','status':'MARCHING','targetArmyId':900,'units':{}}
        defenders={'id':6,'countryId':1,'role':'city_defense','status':'DEFENDING','targetCityId':500,'units':{'soldiers':10000,'armored':0,'tanks':0}}
        self.assertEqual(self.options([self.enemy(),own_intercept,defenders],[self.land()]),[])

    def test_base_under_attack_is_not_emptied_for_interception(self):
        attacked=self.land(id=1);other=self.land(id=2,x=1.0)
        actions=[(o.action,o.payload.get('source_base_id')) for o in self.options([self.enemy(target_kind='base',target_city=None,target_base=1)],[attacked,other])]
        self.assertEqual(actions,[('INTERCEPT',2)])

    def test_frontline_city_is_garrisoned_in_war(self):
        self.c.world_summary=lambda session=None:{'neighbor_countries':[7],'neighbor_regions':[{'id':70,'owner':7}],'regions':[{'id':1,'neighbors':[70]},{'id':2,'neighbors':[1]}]}
        cities={'500':{'countryId':1,'regionId':'1','point':[0,0],'name':'Graniczne'},'501':{'countryId':1,'regionId':'2','point':[0,0],'name':'Głąb'}}
        [option]=self.options([],[self.land(),self.land(id=2,region=2)],cities)
        self.assertEqual((option.action,option.payload['city_id'],option.payload['soldiers']),('CITY_DEFENSE',500,5000))
        self.assertFalse(option.payload.get('required'))

    def test_defenders_return_after_war(self):
        peace=wctx(level='peace',enemies=())
        armies=[{'id':6,'countryId':1,'status':'DEFENDING','targetCityId':500,'sourceBaseId':1,'units':{}},
                {'id':7,'countryId':1,'status':'DEFENDING','targetCityId':501,'sourceBaseId':None,'units':{}}]
        options=land_defense.withdraw_options(peace,screen(armies=armies),set())
        self.assertEqual([(o.payload['army_id'],o.payload.get('to_reserve')) for o in options],[(6,None),(7,True)])
        self.assertEqual(land_defense.withdraw_options(self.c,screen(armies=armies),{7}),[])

    def test_march_is_cancelled_when_war_ended_or_army_too_weak(self):
        own={'id':30,'countryId':1,'role':'invasion','status':'MARCHING','targetKind':'city','targetCityId':700,'targetCountryId':7,
             'units':{'soldiers':1000,'armored':0,'tanks':0},'arrivesAt':stamp(self.c.now+timedelta(hours=5))}
        self.assertEqual([o.payload['army_id'] for o in land_defense.cancel_options(self.c,screen(armies=[own]),set())],[30])   # wojna się skończyła
        with patch('game.paga2.defense._forces',lambda ctx:forces(army={'wyszkolenie_ladowe':100})):
            self.assertEqual(land_defense.cancel_options(self.c,screen(armies=[own]),{7}),[])              # obrona nieznana — marsz trwa
            self.intel['targets'][('city',700)]={'defeats':1,'last':{'strength':5000}}
            [cancel]=land_defense.cancel_options(self.c,screen(armies=[own]),{7})
        self.assertEqual(cancel.action,'MARCH_CANCEL')

    def test_execute_calls_player_endpoints(self):
        calls=[]
        self.c.call=lambda path,json=None,**k:(calls.append((path,json)),(200,{'id':1}))[1]
        from game.paga2.scoring import Option
        for action,payload in (('INTERCEPT',{'army_id':9,'source_base_id':1,'tanks':5,'group':'g','required':True}),('CITY_DEFENSE',{'city_id':5,'base_id':1,'soldiers':10}),
                               ('CITY_DEFENSE_WITHDRAW',{'action':'withdraw','army_id':6}),('MARCH_CANCEL',{'army_id':30})):
            war.execute(self.c,Option(key=f'k:{action}',domain='war',action=action,label='x',payload=payload))
        self.assertEqual([p for p,_ in calls],[land_defense.INTERCEPT,land_defense.CITY_DEFENSE,land_defense.CITY_DEFENSE,land_defense.CANCEL])
        self.assertIn('request_id',calls[0][1]);self.assertNotIn('group',calls[0][1]);self.assertNotIn('required',calls[0][1])
        self.assertNotIn('request_id',calls[3][1])


if __name__=='__main__':
    unittest.main()
