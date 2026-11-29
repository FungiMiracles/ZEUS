"""29 Nov 2026: PAGA2 rozbudowuje infrastrukturę regionów do progów efektów (energia, kolej, port)."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from game.paga2 import region_infra
from test_paga2_planner import FakeHoldings


def holdings():
    h=FakeHoldings(regions=(1,2,3),coastal=(3,),energy=(100,200))
    h.plants=[{'kind':'coal','level':1,'health':3,'ready':True,'region':1,'x':0,'y':0}]
    h.mines=[{'resource':'zelazo','level':1,'ready':True,'region':2,'x':0,'y':0}]
    return h


ROWS={1:{'name':'Alfa','energy':55,'rail':90,'port':0,'coastal':False,'population':10_000_000},
      2:{'name':'Beta','energy':90,'rail':5,'port':0,'coastal':False,'population':5_000_000},
      3:{'name':'Gamma','energy':90,'rail':90,'port':25,'coastal':True,'population':10_000_000}}


class RegionInfraTests(unittest.TestCase):
    def ctx(self,budget=1e12):
        return SimpleNamespace(limits={'per_action':.5,'per_run':.8},sector_start=lambda sector:budget,country_id=1)

    def propose(self,ctx,busy=()):
        with patch('game.paga2.planner._holdings',lambda c:holdings()),patch.object(region_infra,'regions',lambda c,h:(ROWS,set(busy),{3:1})):
            return {o.key:o for o in region_infra.propose(ctx)}

    def test_thresholds(self):
        self.assertEqual([region_infra.next_threshold(v) for v in (0,9,10,29,55,79,80,100)],[10,10,30,30,60,80,None,None])

    def test_options_raise_to_next_threshold(self):
        options=self.propose(self.ctx())
        energy=options['infra:energy:1'];rail=options['infra:rail:2'];port=options['infra:port:3']
        self.assertEqual((energy.payload['metric'],energy.payload['levels']),('energy',5))          # 55 → 60
        self.assertEqual(rail.payload['levels'],5)                                                  # 5 → 10: kopalnia zaczyna wydobywać
        self.assertGreater(rail.base,energy.base-4)                                                 # brak wydobycia — wysoka ocena
        self.assertEqual(port.payload['levels'],5)                                                  # 25 → 30
        self.assertEqual(energy.cost,5*2_000_000_000);self.assertEqual(port.cost,5*2_500_000_000)  # 2 / 2,5 mld za poziom przy 10 mln mieszkańców
        self.assertEqual({o.payload['group'] for o in options.values()},{'infra:region'})          # najwyżej jedna rozbudowa na przebieg
        self.assertNotIn('infra:energy:2',options)                                                  # 90 — pełny efekt, bez elektrowni

    def test_budget_limit_and_running_project(self):
        options=self.propose(self.ctx(budget=12e9))                 # limit akcji 6 mld → 3 poziomy energii (2 mld/poziom)
        self.assertEqual(options['infra:energy:1'].payload['levels'],3)
        self.assertTrue(any('częściowa' in n for n in options['infra:energy:1'].notes))
        self.assertNotIn('infra:energy:1',self.propose(self.ctx(),busy={(1,'energy')}))
        self.assertFalse(self.propose(self.ctx(budget=1e9)))         # nie stać nawet na 1 poziom

    def test_execute_calls_player_endpoint(self):
        calls=[]
        ctx=SimpleNamespace(call=lambda path,json=None,**k:(calls.append((path,json)),(200,{'ok':True}))[1])
        option=SimpleNamespace(payload={'region_id':1,'metric':'energy','levels':5,'use_reserve':False,'group':'infra:region'})
        self.assertEqual(region_infra.execute(ctx,option)['status'],200)
        self.assertEqual(calls,[('/game/infrastruktura/rozbuduj',{'region_id':1,'metric':'energy','levels':5,'use_reserve':False})])


if __name__=='__main__':unittest.main()
