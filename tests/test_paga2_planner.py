"""PAGA2 etap 4 — planowanie wieloetapowe: rozkład celu na etapy, rozpoznawanie celów niemożliwych, wybór lokalizacji,
realizacja kolejnych etapów przez silnik i porzucanie planów."""
import unittest
from datetime import datetime
from unittest.mock import patch
from sqlalchemy import select
from extensions import db
from game.industry_catalog import TECHNOLOGIES
from game.paga2 import planner
from game.paga2.models import Paga2Plan,Paga2Decision,Paga2Profile
from test_paga2_foundation import Paga2Fixture


class FakeHoldings:
    def __init__(self,nodes=None,points=0,factories=(),mines=(),plants=(),stock=None,deposits=None,coastal=(1,),regions=(1,2),energy=(0.0,0.0)):
        self.nodes={k:TECHNOLOGIES[k]['cost'] if v is True else v for k,v in (nodes or {}).items()};self.points=points
        self.factories=[{'kind':k,'health':100,'region':1,'x':0,'y':0,'level':1} if isinstance(k,str) else {'kind':k[0],'level':k[1],'health':k[2] if len(k)>2 else 100,'region':1,'x':0,'y':0} for k in factories]
        self.mines=[{'resource':r,'ready':True,'region':1,'x':0,'y':0} for r in mines]
        self.plants=[{'kind':k,'health':3,'region':1,'x':0,'y':0} for k in plants]
        self.stock=stock or {};self.deposits=deposits or {};self.energy={'production':energy[0],'demand':energy[1]}
        self.regions=[{'id':r,'coastal':r in coastal} for r in regions];self.objects=[]
    def developed(self,node):return int(self.nodes.get(node,0))>=TECHNOLOGIES[node]['cost']
    def missing_points(self,node):return max(0,TECHNOLOGIES[node]['cost']-int(self.nodes.get(node,0)))
    def has_factory(self,kind,level=None):return any(f['kind']==kind and f['health']>0 and (level is None or f.get('level',1)==level) for f in self.factories)
    def destroyed_factories(self):return {(f['kind'],f.get('level',1)) for f in self.factories if f['health']<=0}
    def has_mine(self,resource):return any(m['resource']==resource for m in self.mines)
    def mine_ready(self,resource):return self.has_mine(resource)
    def has_plant(self,kind):return any(p['kind']==kind for p in self.plants)
    def energy_surplus(self):return self.energy['production']-self.energy['demand']
    def coastal_regions(self):return [r['id'] for r in self.regions if r['coastal']]
    def deposit_regions(self,resource):return self.deposits.get(resource,[])
    def objects_in(self,region):return 0


def statuses(plan):return [(s['key'],s['status']) for s in plan.steps]


class DecompositionTests(unittest.TestCase):
    def test_technology_path_from_root_with_points(self):
        plan=planner.decompose('tech:tanks',FakeHoldings())
        keys=[s['key'] for s in plan.steps]
        self.assertEqual(keys,['buy:method','invest:method','buy:arms_industry','invest:arms_industry','buy:armored','invest:armored','buy:tanks','invest:tanks'])
        self.assertEqual(plan.next()['key'],'buy:method')
        self.assertEqual(plan.steps[0]['params']['count'],25);self.assertEqual(plan.steps[0]['cost'],25*planner.POINT_PRICE)
        # Wystarczające punkty: od razu inwestycja, bez zakupu.
        plan=planner.decompose('tech:arms_industry',FakeHoldings(nodes={'method':True},points=40))
        self.assertEqual(statuses(plan),[('tech:method','done'),('invest:arms_industry','ready')])
        # Punkty przydzielane od korzenia: brakujące tylko dla technologii potomnej.
        plan=planner.decompose('tech:armored',FakeHoldings(nodes={'method':True},points=30))
        self.assertEqual(statuses(plan),[('tech:method','done'),('invest:arms_industry','ready'),('buy:armored','ready'),('invest:armored','blocked')])
        self.assertEqual(plan.steps[2]['params']['count'],60)

    def test_factory_needs_technology_resources_energy_then_building(self):
        h=FakeHoldings(nodes={'method':True,'arms_industry':True,'armored':True,'tanks':True,'mining_industry':True,'mine_oil':True,'it_industry':True,'chip_simple':True,
                              'mine_surface':True,'energy_industry':True,'power_wind':True},
                       deposits={'ropa_naftowa':[2],'zloto':[1],'srebro':[1]},energy=(0,0))
        plan=planner.decompose('factory:tanks',h)
        kinds=[(s['kind'],s['status']) for s in plan.steps if s['status']!='done']
        self.assertIn(('acquire','external'),kinds)                     # żelazo: brak złóż -> handel
        self.assertEqual(plan.next()['kind'],'build_mine')               # najpierw surowce
        self.assertEqual([s['kind'] for s in plan.steps][-1],'build_factory')
        self.assertIn('build_power',[s['kind'] for s in plan.steps])     # energia dla fabryki
        self.assertIsNone(plan.impossible);self.assertFalse(plan.done())
        # Wszystko gotowe poza budową fabryki.
        h.mines=[{'resource':r,'ready':True,'region':1,'x':0,'y':0} for r in ('ropa_naftowa',)];h.factories=[{'kind':'chips','health':100,'region':1,'x':0,'y':0}]
        h.energy={'production':100,'demand':0};h.stock={'zelazo':5}
        plan=planner.decompose('factory:tanks',h)
        self.assertEqual(plan.next()['kind'],'build_factory');self.assertEqual(plan.next()['status'],'ready')
        h.factories.append({'kind':'tanks','health':100,'region':1,'x':0,'y':0})
        self.assertTrue(planner.decompose('factory:tanks',h).done())

    def test_energy_choice_and_count(self):
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_coal':True,'mining_industry':True,'mine_coal':True},deposits={'wegiel_kamienny':[1]},energy=(0,1000))
        plan=planner.Plan();plan.points={'left':0}
        self.assertFalse(planner.energy(plan,10,h,'x'))
        power=next(s for s in plan.steps if s['kind']=='build_power')
        self.assertEqual(power['params']['kind'],'coal');self.assertIn('ok. 11',power['label'])
        plan=planner.Plan();plan.points={'left':0}
        planner.energy(plan,5,FakeHoldings(energy=(0,0)),'y')
        self.assertEqual(next(s for s in plan.steps if s['kind']=='build_power')['params']['kind'],'wind')

    def test_plant_chosen_by_cost_of_covering_deficit(self):
        # 29 Nov 2026: najniższy koszt pokrycia braku (budowa + brakujące technologie + paliwo na rok), nie tylko „złoże węgla i brak > 24”
        base={'method':True,'energy_industry':True,'power_coal':True,'power_wind':True,'power_solar':True,'mining_industry':True,'mine_coal':True}
        coal=FakeHoldings(nodes=base,deposits={'wegiel_kamienny':[1]})
        self.assertEqual(planner.cheapest_plant(20,coal),'coal')        # 1 węglowa 2,3 mld < 3 wiatrowe 3,6 mld (wcześniej: słoneczna)
        self.assertEqual(planner.cheapest_plant(5,coal),'wind')         # 1 wiatrowa 1,2 mld < węglowa 2,3 mld
        no_fuel=FakeHoldings(nodes=base)
        self.assertNotIn('coal',planner.plant_costs(20,no_fuel))        # bez złoża i zapasu paliwa — tylko OZE
        self.assertEqual(planner.cheapest_plant(20,no_fuel),'solar')    # 3 słoneczne 4,5 mld < 4 wiatrowe 4,8 mld
        nuclear=FakeHoldings(nodes={**base,'power_nuclear':True},deposits={'wegiel_kamienny':[1],'uran':[1]})
        costs=planner.plant_costs(950,nuclear)
        self.assertEqual(costs['coal'][1],10);self.assertGreater(costs['coal'][0],10*2_300_000_000)   # paliwo wliczone
        self.assertEqual(planner.cheapest_plant(950,nuclear),'coal')     # 10 węglowych + węgiel (43 mld) < atomowa + uran (45,7 mld)
        uranium=FakeHoldings(nodes={**base,'power_nuclear':True},deposits={'uran':[1]})
        self.assertEqual(planner.cheapest_plant(950,uranium),'nuclear')  # bez węgla: atomowa zamiast 119 słonecznych
        # brakujące technologie podnoszą koszt
        self.assertGreater(planner.plant_costs(5,FakeHoldings(nodes={'method':True,'energy_industry':True,'power_solar':True}))['wind'][0],1_200_000_000)

    def test_factory_level_goal_and_shipyard(self):
        # 29 Nov 2026: fabryka poziomu 2–3 = budowa od razu na tym poziomie (inny produkt); fabryka poziomu 1 nie spełnia celu poziomu 2
        h=FakeHoldings(nodes={'method':True,'arms_industry':True,'short_missiles':True},factories=['missiles'],energy=(1000,0),stock={'zelazo':99,'ropa_naftowa':99,'chip_kerbit':9})
        plan=planner.decompose('factory:missiles:2',h)
        build=plan.steps[-1]
        self.assertEqual((build['key'],build['params']['level']),('factory:missiles:2',2))
        self.assertIn('średniego',build['label']);self.assertEqual(build['cost'],16_000_000_000)
        self.assertIn('invest:medium_missiles',[s['key'] for s in plan.steps])
        self.assertTrue(planner.decompose('factory:missiles',h).done())
        h.factories.append({'kind':'missiles','level':2,'health':100,'region':1,'x':0,'y':0})
        self.assertTrue(planner.decompose('factory:missiles:2',h).done())
        self.assertIn('poziomu 4',planner.decompose('factory:missiles:4',h).impossible)
        self.assertIn('factory:shipyard',planner.PRIORITY_GOALS['offensive_army']);self.assertIn('factory:shipyard',planner.PRIORITY_GOALS['conquest'])
        self.assertIn('okręty podwodne',planner.goal_label('factory:shipyard:2'))
        self.assertIsNotNone(planner.decompose('factory:shipyard',FakeHoldings(coastal=())).impossible)

    def test_launcher_factory_goal(self):
        # 29 Nov 2026: fabryka wyrzutni rakiet — technologia rakiet krótkiego zasięgu, chipy kerbitowe (handel) i energia 75 e/dzień
        for priority in ('offensive_army','conquest','defensive_army'):self.assertIn('factory:launchers',planner.PRIORITY_GOALS[priority])
        plan=planner.decompose('factory:launchers',FakeHoldings(energy=(1000,0),stock={'zelazo':99,'ropa_naftowa':99}))
        keys=[s['key'] for s in plan.steps]
        self.assertIn('invest:short_missiles',keys);self.assertIn(('buy:chip_kerbit','external'),statuses(plan))
        self.assertEqual((plan.steps[-1]['key'],plan.steps[-1]['cost']),('factory:launchers',5_000_000_000))
        self.assertIn('militarism',planner.goal_traits('factory:launchers'))

    def test_no_new_plants_while_existing_ones_lack_fuel(self):
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_coal':True,'mining_industry':True,'mine_coal':True},deposits={'wegiel_kamienny':[1]},energy=(0,1000),mines=['wegiel_kamienny'])
        h.plants=[{'kind':'coal','level':1,'health':3,'running':False,'region':1,'x':0,'y':0}]
        h.idle_capacity=lambda:100.0
        plan=planner.Plan();plan.points={'left':0}
        self.assertFalse(planner.energy(plan,10,h,'x'))
        kinds=[s['kind'] for s in plan.steps]
        self.assertNotIn('build_power',kinds);self.assertIn('acquire',kinds)   # najpierw paliwo, nie kolejna elektrownia

    def test_fuel_shortage_with_existing_mine_plans_more_mines_and_purchase(self):
        # 26 Nov 2026: Sajstan — 5 elektrowni węglowych poz. 3 (15 węgla/dzień) i jedna kopalnia poz. 3 (5/dzień): wcześniej plan stał.
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_coal':True,'mining_industry':True,'mine_coal':True},deposits={'wegiel_kamienny':[1]},energy=(0,1000))
        h.mines=[{'resource':'wegiel_kamienny','level':3,'ready':True,'region':1,'x':0,'y':0}]
        h.plants=[{'kind':'coal','level':3,'health':3,'running':i<2,'region':1,'x':0,'y':0} for i in range(5)]
        h.stock={'wegiel_kamienny':1};h.idle_capacity=lambda:900.0
        plan=planner.Plan();plan.points={'left':0}
        self.assertFalse(planner.energy(plan,10,h,'x'))
        mine=next(s for s in plan.steps if s['key']=='fuelmine:wegiel_kamienny:x')
        self.assertEqual((mine['kind'],mine['status']),('build_mine','ready'));self.assertIn('ok. 10 kopalń',mine['label'])
        self.assertIn(('buy:wegiel_kamienny','external'),statuses(plan))
        self.assertFalse(any('uran' in s['key'] for s in plan.steps))   # bez elektrowni atomowych — bez uranu
        self.assertNotIn('build_power',[s['kind'] for s in plan.steps])

    def test_fuel_mines_under_construction_count_and_no_duplicate(self):
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_coal':True,'mining_industry':True,'mine_coal':True},deposits={'wegiel_kamienny':[1]},energy=(0,1000))
        h.mines=[{'resource':'wegiel_kamienny','level':1,'ready':False,'region':1,'x':0,'y':0}]
        h.plants=[{'kind':'coal','level':1,'health':3,'running':False,'region':1,'x':0,'y':0}]
        h.stock={'wegiel_kamienny':5};h.idle_capacity=lambda:100.0
        plan=planner.Plan();plan.points={'left':0}
        planner.energy(plan,10,h,'x')
        self.assertIn(('fuelmine:wegiel_kamienny:x','building'),statuses(plan))   # kopalnia w budowie pokrywa zużycie
        self.assertFalse(any(s['status']=='ready' and s['kind']=='build_mine' for s in plan.steps))

    def test_fuel_without_deposits_buys_and_builds_renewables(self):
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_coal':True,'power_wind':True},energy=(0,1000))
        h.plants=[{'kind':'coal','level':1,'health':3,'running':False,'region':1,'x':0,'y':0}]
        h.idle_capacity=lambda:100.0
        plan=planner.Plan();plan.points={'left':0}
        planner.energy(plan,10,h,'x')
        self.assertIn(('buy:wegiel_kamienny','external'),statuses(plan))
        self.assertIn(('power:wind:x','ready'),statuses(plan))

    def test_uranium_only_for_idle_nuclear_plants(self):
        h=FakeHoldings(nodes={'method':True,'energy_industry':True,'power_nuclear':True,'mining_industry':True,'mine_uranium':True},deposits={'uran':[2]},energy=(0,1000))
        h.plants=[{'kind':'nuclear','level':1,'health':3,'running':False,'region':1,'x':0,'y':0}]
        h.idle_capacity=lambda:1000.0
        plan=planner.Plan();plan.points={'left':0}
        planner.energy(plan,10,h,'x')
        self.assertIn(('fuelmine:uran:x','ready'),statuses(plan))
        self.assertFalse(any('wegiel' in s['key'] for s in plan.steps))

    def test_impossible_goals_are_recognised(self):
        self.assertIn('Brak złóż',planner.decompose('mine:zelazo',FakeHoldings()).impossible)
        self.assertIn('nadmorskiego',planner.decompose('factory:shipyard',FakeHoldings(coastal=())).impossible)
        self.assertIn('paliwa',planner.decompose('power:nuclear',FakeHoldings()).impossible)
        self.assertIn('niedostępna',planner.decompose('tech:no_such_technology',FakeHoldings()).impossible)
        # 13 Nov 2026: rakieta z głowicą nuklearną jest dostępna — ścieżka obejmuje wszystkie trzy wymagania
        keys=[step['key'] for step in planner.decompose('tech:nuclear_missiles',FakeHoldings()).steps]
        for node in ('long_missiles','mine_uranium','chip_cemium_i','nuclear_missiles'):self.assertIn(f'invest:{node}',keys)
        self.assertTrue(planner.decompose('mine:zloto',FakeHoldings(mines=['zloto'])).done())

    def test_mine_targets_deposit_regions(self):
        plan=planner.decompose('mine:zloto',FakeHoldings(nodes={'method':True,'mining_industry':True,'mine_surface':True},deposits={'zloto':[7]}))
        self.assertEqual(plan.next()['params']['regions'],[7])


class AirportMaterialsTests(unittest.TestCase):
    """4 Dec 2026: plan „Transport lotniczy” obejmuje materiały portu lotniczego, dopóki państwo go nie ma."""
    def holdings(self,stock=None,airports=0,**extra):
        h=FakeHoldings(stock=stock,**extra)
        h.nodes={k:TECHNOLOGIES[k]['cost'] for k in TECHNOLOGIES}   # wszystkie technologie (transport lotniczy, wydobycie)
        h.airports=airports;return h

    def test_missing_materials_keep_plan_active_with_mine_and_purchase(self):
        h=self.holdings(stock={'kamien':400,'chip_simple':5},deposits={'kamien':[1]})
        plan=planner.decompose('tech:air_transport',h)
        steps={s['key']:s for s in plan.steps}
        self.assertEqual(steps['mine:kamien']['status'],'ready')                       # złoże kamienia — kopalnia
        self.assertEqual(steps['buy:kamien:airport']['params'],{'resource':'kamien','quantity':1000,'purpose':'airport'})
        self.assertEqual(steps['buy:zelazo:airport']['params']['quantity'],200)         # żelazo bez złoża — tylko zakup
        self.assertNotIn('buy:chip_simple:airport',steps)                                # chipów wystarcza
        self.assertEqual(steps['airport:materials']['params']['materials'],{'kamien':1000,'zelazo':200})
        self.assertFalse(plan.done());self.assertEqual(plan.next()['key'],'mine:kamien')

    def test_complete_materials_wait_for_airport_and_existing_airport_closes_plan(self):
        full={'kamien':1400,'zelazo':200,'chip_simple':5}
        plan=planner.decompose('tech:air_transport',self.holdings(stock=full))
        self.assertEqual(plan.steps[-1]['key'],'airport:build');self.assertFalse(plan.done())
        self.assertTrue(planner.decompose('tech:air_transport',self.holdings(stock={},airports=1)).done())
        h=self.holdings(stock={});del h.airports   # brak danych o lotniskach — zachowanie jak dotąd
        self.assertTrue(planner.decompose('tech:air_transport',h).done())

    def test_gathering_from_own_mine_counts_as_progress(self):
        h=self.holdings(stock={},mines=('kamien',));plan=planner.decompose('tech:air_transport',h)
        self.assertTrue(planner.gathering(plan,h))
        h=self.holdings(stock={});self.assertFalse(planner.gathering(planner.decompose('tech:air_transport',h),h))

    def test_plan_reservations_cover_factory_inputs_fuel_purchases_and_airport(self):
        from types import SimpleNamespace
        steps=[{'key':'factory:tanks','kind':'build_factory','status':'blocked','params':{'kind':'tanks','level':1}},
               {'key':'buy:ropa_naftowa','kind':'acquire','status':'external','params':{'resource':'ropa_naftowa'}},
               {'key':'tech:x','kind':'research','status':'done','params':{}}]
        airport=[{'key':'buy:kamien:airport','kind':'acquire','status':'external','params':{'resource':'kamien','quantity':1000,'purpose':'airport'}},
                 {'key':'airport:materials','kind':'materials','status':'blocked','params':{'materials':{'kamien':1000}}}]
        ctx=SimpleNamespace(_plan_steps=[(1,steps),(2,airport)])
        reserved=planner.plan_reservations(ctx)
        self.assertEqual(reserved['zelazo'],86+200)                  # czołgi: 10 żelaza na 7 dni przez 60 dni (zaokr. w górę) + materiał lotniska
        self.assertEqual(reserved['ropa_naftowa'],43)                # większa z potrzeb planu (wejście fabryki 5/7 dni × 60 > zakup 10)
        self.assertEqual(reserved['kamien'],1400)
        self.assertEqual(planner.planned_quantities(ctx),{'ropa_naftowa':10,'kamien':1000})


class LocationTests(unittest.TestCase):
    SQUARE={'type':'Polygon','coordinates':[[[0,0],[10,0],[10,10],[0,10],[0,0]]]}
    def features(self,path):return [{'properties':{'region_id':1},'geometry':self.SQUARE}]

    def test_point_inside_region_and_away_from_objects(self):
        from game.paga2 import location
        with patch('game.paga2.location.map_features',self.features):
            point=location.pick_point(1,[(5,5)],km_per_unit=10,seed='a')
            self.assertTrue(0<=point[0]<=10 and 0<=point[1]<=10)
            self.assertGreaterEqual(((point[0]-5)**2+(point[1]-5)**2)**.5*10,location.MIN_DISTANCE_KM)
            self.assertEqual(point,location.pick_point(1,[(5,5)],km_per_unit=10,seed='a'))  # deterministycznie
            crowded=[(x+.5,y+.5) for x in range(10) for y in range(10)]
            relaxed=location.pick_point(1,crowded,km_per_unit=10,seed='b')
            self.assertIsNotNone(relaxed)  # gdy brak miejsca, odstęp jest zmniejszany

    def test_coastal_point_within_three_km(self):
        from game.paga2 import location
        with patch('game.paga2.location.map_features',self.features),patch('game.paga2.location.coastline_segments',return_value=[[[0,0],[10,0]]]):
            point=location.pick_point(1,[],km_per_unit=1,seed='c',coastal=True)
            self.assertIsNotNone(point);self.assertLessEqual(point[1],3.0)

    def test_site_prefers_emptier_region_and_reports_missing_region(self):
        from game.paga2 import location
        h=FakeHoldings(regions=(1,2),coastal=());h.objects_in=lambda r:5 if r==1 else 0
        with patch('game.paga2.location.pick_point',return_value=[1,1]):
            self.assertEqual(location.site(h,10,seed='s')[0],2)
        region,reason=location.site(h,10,seed='s',coastal=True)
        self.assertIsNone(region);self.assertIn('nadmorskiego',reason)


class PlannerEngineTests(Paga2Fixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        from game.paga_relationships import PagaRelationship
        from game.paga2.models import Paga2CountryState
        from models import Stosunki,DictStosunkiRelacja,DictStosunkiStan
        for model in (PagaRelationship,Paga2CountryState,Paga2Plan,Stosunki,DictStosunkiRelacja,DictStosunkiStan):model.__table__.create(db.engine,checkfirst=True)
        profile=db.session.get(Paga2Profile,1);profile.priorities=['offensive_army','trade'];db.session.commit()
        self.holdings=FakeHoldings();self.calls=[]
        def call(ctx,path,*,method='POST',json=None,form=None):self.calls.append((path,json));return 200,{'ok':True}
        for target in (patch('game.paga2.planner._holdings',lambda ctx:self.holdings),patch('game.paga2.planner._km',lambda ctx:10),
                       patch('game.paga2.engine.Context.call',call),patch('game.paga2.engine.Context.sector_start',lambda ctx,s:1e12),
                       patch('game.paga2.engine.Context.available',lambda ctx,s:1e12),patch('game.paga2.location.site',return_value=(1,[5,5]))):
            target.start();self.addCleanup(target.stop)
        self.counter=0

    def cycle(self):
        from game.paga2.engine import run
        self.counter+=1
        return db.session.get(Paga2Decision,run(self.app,1,'CYCLIC','test',request_key=f'c{self.counter}',adapters=[planner.ADAPTER],now=datetime(3000,1,1)),populate_existing=True)

    def test_plan_is_started_then_steps_executed_in_order(self):
        decision=self.cycle()
        self.assertEqual(decision.action,'PLAN_START')
        plan=db.session.scalar(select(Paga2Plan));self.assertEqual(plan.goal,'factory:tanks');self.assertEqual(plan.priority,'offensive_army')
        self.assertEqual(self.calls,[])  # rozpoczęcie planu nie jest operacją w grze
        decision=self.cycle()
        self.assertIn('BUY_POINTS',decision.action)
        path,body=self.calls[0]
        self.assertEqual(path,'/game/badania/zmien');self.assertEqual(body['action'],'buy');self.assertEqual(body['count'],25)
        from game.research_pricing import point_price   # 29 Nov 2026: cena z ekranu badań państwa (PKB)
        self.assertEqual(body['expected_point_price'],point_price(db.session,1))
        # Kolejny przebieg po zakupie: inwestycja w tę samą technologię.
        self.holdings.points=25
        self.cycle()
        self.assertEqual(self.calls[-1][1],{'action':'invest','node':'method','count':25,'request_id':self.calls[-1][1]['request_id']})

    def test_build_step_uses_chosen_site(self):
        self.holdings=FakeHoldings(nodes={'method':True,'mining_industry':True,'mine_surface':True},deposits={'zloto':[1]})
        db.session.add(Paga2Plan(country_id=1,goal='mine:zloto',priority='trade',status='ACTIVE',steps=[]));db.session.commit()
        self.cycle()
        path,body=next(c for c in self.calls if c[0]=='/game/handel/wydobycie/buduj')
        self.assertEqual((body['resource'],body['region_id'],body['x'],body['y'],body['level']),('zloto',1,5,5,1))

    def test_impossible_done_and_abandoned_plans_are_closed(self):
        db.session.add_all([Paga2Plan(country_id=1,goal='mine:zelazo',priority='trade',status='ACTIVE',steps=[]),
                            Paga2Plan(country_id=1,goal='tech:method',priority='trade',status='ACTIVE',steps=[]),
                            Paga2Plan(country_id=1,goal='factory:chips',priority='environment',status='ACTIVE',steps=[])])
        db.session.commit()
        self.holdings=FakeHoldings(nodes={'method':True})
        self.cycle()
        rows={row.goal:row for row in db.session.scalars(select(Paga2Plan).execution_options(populate_existing=True))}
        self.assertEqual(rows['mine:zelazo'].status,'IMPOSSIBLE');self.assertIn('żelazo',rows['mine:zelazo'].reason)
        self.assertEqual(rows['tech:method'].status,'DONE')
        self.assertEqual(rows['factory:chips'].status,'ABANDONED')

    def test_research_purchase_respects_spending_limit(self):
        with patch('game.paga2.engine.Context.sector_start',lambda ctx,s:10*planner.POINT_PRICE),patch('game.paga2.engine.Context.available',lambda ctx,s:10*planner.POINT_PRICE):
            db.session.add(Paga2Plan(country_id=1,goal='tech:method',priority='offensive_army',status='ACTIVE',steps=[]));db.session.commit()
            decision=self.cycle()
        buy=next(o for o in decision.options if o['key'].endswith('buy:method'))
        self.assertLess(buy['payload']['count'],25)  # zakup częściowy w granicach rozwagi
        self.assertTrue(any('częściowy' in note for note in buy['notes']))

    def test_country_without_trade_route_considers_transport_goals(self):
        # 4 Dec 2026: brak drogi dostawy (kolej, port, lotnisko) — technologie transportu są kandydatami także poza priorytetami
        profile=db.session.get(Paga2Profile,1);profile.priorities=['offensive_army'];db.session.commit()
        goals=lambda decision:{o['payload']['goal'] for o in decision.options if o['action']=='PLAN_START'}
        with patch('game.paga2.trade.isolated',return_value=''):
            self.assertFalse(goals(self.cycle())&set(planner.TRANSPORT_GOALS))
        db.session.query(Paga2Plan).delete();db.session.commit()
        with patch('game.paga2.trade.isolated',return_value='Państwo nie ma jak wysłać ani odebrać towaru.'):
            self.assertTrue(goals(self.cycle())&set(planner.TRANSPORT_GOALS))

    def test_plan_without_progress_is_abandoned(self):
        self.holdings=FakeHoldings()
        with patch('game.paga2.engine.Context.sector_start',lambda ctx,s:0),patch('game.paga2.engine.Context.available',lambda ctx,s:0):
            db.session.add(Paga2Plan(country_id=1,goal='tech:method',priority='offensive_army',status='ACTIVE',steps=[],idle_cycles=planner.ABANDON_AFTER));db.session.commit()
            self.cycle()
        row=db.session.scalar(select(Paga2Plan).where(Paga2Plan.goal=='tech:method').execution_options(populate_existing=True))
        self.assertEqual(row.status,'ABANDONED');self.assertIn('Brak postępu',row.reason)

    def test_plan_waiting_for_research_is_not_abandoned(self):
        # 29 Nov 2026: trwający rozwój technologii to postęp — licznik bezczynności się zeruje (78 planów porzuconych na UAT).
        self.holdings=FakeHoldings();self.holdings.researching=lambda node:node=='method'
        with patch('game.paga2.engine.Context.sector_start',lambda ctx,s:0),patch('game.paga2.engine.Context.available',lambda ctx,s:0):
            db.session.add(Paga2Plan(country_id=1,goal='tech:method',priority='offensive_army',status='ACTIVE',steps=[],idle_cycles=planner.ABANDON_AFTER*10));db.session.commit()
            self.cycle()
        row=db.session.scalar(select(Paga2Plan).where(Paga2Plan.goal=='tech:method').execution_options(populate_existing=True))
        self.assertEqual((row.status,row.idle_cycles),('ACTIVE',0))

    def test_abandon_limit_follows_game_time(self):
        # cykl = interwał × 12 minut gry: 10 min → co 2 h gry → 180 dni = 2160 przebiegów; 60 min → 360
        self.assertEqual(planner.abandon_after(10),2160)
        self.assertEqual(planner.abandon_after(60),360)
        self.assertEqual(planner.abandon_after(None),planner.ABANDON_AFTER)

    def test_closed_goal_returns_when_state_changes(self):
        # 29 Nov 2026: cel zamknięty (DONE / IMPOSSIBLE) nie jest wykluczany na zawsze — zniszczona fabryka wraca do kolejki celów,
        # a cel niemożliwy przez okupację złóż wraca po ich odzyskaniu; cel nadal osiągnięty nie jest proponowany.
        db.session.add_all([Paga2Plan(country_id=1,goal='factory:tanks',priority='offensive_army',status='DONE',steps=[]),
                            Paga2Plan(country_id=1,goal='mine:zloto',priority='trade',status='IMPOSSIBLE',steps=[])]);db.session.commit()
        self.holdings=FakeHoldings(nodes={'method':True,'mining_industry':True,'mine_surface':True},deposits={'zloto':[1]})
        starts={o['payload']['goal'] for o in self.cycle().options if o['action']=='PLAN_START'}
        self.assertIn('factory:tanks',starts)
        profile=db.session.get(Paga2Profile,1);profile.priorities=['trade'];db.session.commit()
        db.session.query(Paga2Plan).filter(Paga2Plan.status=='ACTIVE').delete();db.session.commit()
        starts={o['payload']['goal'] for o in self.cycle().options if o['action']=='PLAN_START'}
        self.assertIn('mine:zloto',starts)
        profile.priorities=['offensive_army','trade'];db.session.commit()
        db.session.query(Paga2Plan).filter(Paga2Plan.status=='ACTIVE').delete();db.session.commit()
        self.holdings=FakeHoldings(factories=('tanks',),mines=('zloto',))
        starts={o['payload']['goal'] for o in self.cycle().options if o['action']=='PLAN_START'}
        self.assertNotIn('factory:tanks',starts);self.assertNotIn('mine:zloto',starts)

    def test_destroyed_factory_is_rebuilt(self):
        # 29 Nov 2026: odbudowa — fabryka zniszczona albo zlikwidowana po zniszczeniu (cel DONE bez fabryki) wraca do kolejki z premią
        self.holdings=FakeHoldings(factories=[('chips',1,0)])
        decision=self.cycle()
        rebuild=next(o for o in decision.options if o['action']=='PLAN_START' and o['payload']['goal']=='factory:chips')
        self.assertTrue(rebuild['label'].startswith('Odbudowa'))
        db.session.query(Paga2Plan).delete()
        db.session.add(Paga2Plan(country_id=1,goal='factory:missiles:2',priority='offensive_army',status='DONE',steps=[]));db.session.commit()
        self.holdings=FakeHoldings()
        goals={o['payload']['goal']:o for o in self.cycle().options if o['action']=='PLAN_START'}
        self.assertIn('factory:missiles:2',goals);self.assertTrue(goals['factory:missiles:2']['label'].startswith('Odbudowa'))

    def test_build_step_sends_factory_level(self):
        self.holdings=FakeHoldings(nodes={'method':True,'arms_industry':True,'short_missiles':True,'medium_missiles':True},energy=(1000,0),stock={'zelazo':99,'ropa_naftowa':99,'chip_kerbit':9})
        db.session.add(Paga2Plan(country_id=1,goal='factory:missiles:2',priority='offensive_army',status='ACTIVE',steps=[]));db.session.commit()
        self.cycle()
        path,body=next(c for c in self.calls if c[0]=='/game/infrastruktura/obiekty/zmien')
        self.assertEqual((body['kind'],body['level'],body['category']),('missiles',2,'factory'))

    def test_number_of_active_plans_is_limited_by_ambition(self):
        profile=db.session.get(Paga2Profile,1);profile.traits={**profile.traits,'ambition':0};db.session.commit()
        db.session.add(Paga2Plan(country_id=1,goal='tech:radar',priority='offensive_army',status='ACTIVE',steps=[]));db.session.commit()
        decision=self.cycle()
        self.assertFalse(any(o['action']=='PLAN_START' for o in decision.options))


if __name__=='__main__':unittest.main()


class MinimalPurchaseTests(unittest.TestCase):
    """13 Nov 2026: przy małym budżecie badań PAGA2 kupuje choć 1 punkt (bez blokady rozwagi)."""
    def test_one_point_when_prudence_limit_allows_none(self):
        from types import SimpleNamespace as NS
        from game.paga2.scoring import check_resources
        ctx=NS(limits={'per_action':.5,'per_run':.8},sector_start=lambda s:4e8,available=lambda s:4e8,spent={},traits={})   # 0,6·0,5·0,4 mld < 150 mln (cena punktu)
        row=NS(id=7,goal='mine:srebro',priority=None)
        item={'key':'buy:method','kind':'buy_points','label':'Zakup 17 pkt','params':{'node':'method','count':17},'cost':17*1.5e8,'sector':'research'}
        option=planner.step_option(ctx,row,item,None)
        self.assertEqual(option.payload['count'],1);self.assertTrue(option.payload.get('minimal_purchase'))
        self.assertIsNone(check_resources(option,ctx))
