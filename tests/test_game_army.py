from decimal import Decimal
import unittest
"""Wojsko gracza: odczyt jego kraju, brak danych i kontrola dostępu."""
from flask import template_rendered
from game_features_support import FeatureTestCase
from extensions import db
from game.army import army_bp
from game.models import GameUser
from models import Wojsko


class GameArmyTests(FeatureTestCase):
    def setUp(self):
        FeatureTestCase.setUp(self)
        self.app.register_blueprint(army_bp)
        db.metadata.create_all(db.engine, tables=[Wojsko.__table__])
        db.session.add_all([
            Wojsko(panstwo_id=1, wojska_ladowe_ilosc=12345, wojska_morskie_ilosc=0,
                   wojska_powietrzne_ilosc=200, czolgi_ilosc=123, procent_PKB=2.5),
            Wojsko(panstwo_id=2, wojska_ladowe_ilosc=999999),
        ])
        db.session.commit()

    def test_own_country_and_shared_icons(self):
        contexts = []
        def capture(sender, template, context, **extra):
            contexts.append(context)
        with template_rendered.connected_to(capture, self.app):
            response = self.client.get('/game/sily-zbrojne?country_id=2')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(contexts[-1]['army'].panstwo_id, 1)
        html = response.get_data(as_text=True)
        self.assertIn('12 345', html)
        self.assertIn('Budżet sił zbrojnych na bieżący okres', html)   # 16 Nov 2026: nazwa okresu z game_period (w teście bez niej — „okres”)
        self.assertIn('W służbie czynnej',html)
        self.assertNotIn('2.5 %',html)
        self.assertNotIn('999 999', html)
        self.assertIn('CZ%C5%81OWIEK.svg', html)
        self.assertEqual(html.count('icons/BAZA.svg'), 3)
        self.assertIn('aria-current="page"', html)
        with self.app.test_request_context():
            module = self.app.jinja_env.get_template('macros/army.html').module
        for field, label, icon_key in module.army_fields:
            if field != 'procent_PKB':
                self.assertIn(label, html)
        # 12 Nov 2026: karty w grupach tematycznych, budżet w grupie budżetowej (nie między jednostkami)
        self.assertIn('class="game-sidebar"',html);self.assertIn('Średni poziom infrastruktury',html)   # stały lewy pasek (13 Nov 2026)
        order=[html.index(text) for text in ('Budżet i zaopatrzenie','Budżet sił zbrojnych','Wojska lądowe','Czołgi','Marynarka wojenna','Lotniskowce','Siły powietrzne','Myśliwce','Rakiety i broń strategiczna','Broń atomowa')]
        self.assertEqual(order,sorted(order))

    def test_missing_data(self):
        self.login(3)
        response = self.client.get('/game/sily-zbrojne')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Brak danych wojskowych', response.get_data(as_text=True))

    def test_authentication_and_assignment(self):
        self.login(4)
        self.assertEqual(self.client.get('/game/sily-zbrojne').status_code, 403)
        self.login(1)
        db.session.get(GameUser, 1).is_active = False
        db.session.commit()
        self.assertEqual(self.client.get('/game/sily-zbrojne').status_code, 302)
        with self.client.session_transaction() as browser:
            browser.clear()
        self.assertEqual(self.client.get('/game/sily-zbrojne').status_code, 302)


class SidebarTests(unittest.TestCase):
    """23 Nov 2026: wycinki wykresu budżetu proporcjonalne do środków pozostałych do wydania (suma = kwota w środku)."""
    def test_budget_pie_segments(self):
        from game.sidebar import budget_pie
        items=[{'code':'administration','label':'Administracja','allocated':Decimal(300),'remaining':Decimal(100),'spent':Decimal(200)},
               {'code':'armed_forces','label':'Siły zbrojne','allocated':Decimal(100),'remaining':Decimal(300),'spent':Decimal(0)},
               {'code':'research','label':'Badania','allocated':Decimal(500),'remaining':Decimal(0),'spent':Decimal(500)}]
        segments=budget_pie(items)
        self.assertEqual([s['code'] for s in segments],['administration','armed_forces'])   # sektor bez środków do wydania pominięty
        self.assertEqual([s['share'] for s in segments],[25.0,75.0])
        self.assertTrue(all(s['path'].startswith('M') and s['path'].endswith('Z') for s in segments))
        self.assertEqual(budget_pie([{'code':'x','label':'x','allocated':0,'remaining':0}]),[])


class ArmyBaseCountTests(FeatureTestCase):
    """13 Nov 2026: panel „Siły zbrojne” pokazuje faktycznie postawione bazy państwa, nie liczby z tabeli „wojsko”."""
    def setUp(self):
        super().setUp()
        self.app.register_blueprint(army_bp)
        db.metadata.create_all(db.engine, tables=[Wojsko.__table__])
        db.session.add(Wojsko(panstwo_id=1, wojska_ladowe_ilosc=1000, liczba_baz_ladowych=9, liczba_baz_morskich=7, liczba_baz_powietrznych=5))
        from game.military_models import MilitaryBase
        db.session.add_all([MilitaryBase(panstwo_id=1,region_id=1,kind='land',level=1,garrison={}),MilitaryBase(panstwo_id=1,region_id=1,kind='land',level=1,garrison={}),
                            MilitaryBase(panstwo_id=1,region_id=1,kind='air',level=1,garrison={}),MilitaryBase(panstwo_id=2,region_id=2,kind='naval',level=1,garrison={})])
        db.session.commit()

    def test_real_base_counts(self):
        import re
        html = self.client.get('/game/sily-zbrojne').get_data(as_text=True)
        value = lambda label: re.search(label + r'</span></dt>\s*<dd>([^<]*)</dd>', html).group(1).strip()
        self.assertEqual((value('Liczba baz lądowych'), value('Liczba baz morskich'), value('Liczba baz powietrznych')), ('2', '0', '1'))


class SidebarArmamentTests(FeatureTestCase):
    """29 Nov 2026: skrzynie z uzbrojeniem pod surowcami w magazynie paska bocznego (cztery rzędy po trzy)."""
    def setUp(self):GameArmyTests.setUp(self)
    def test_armament_items_order_and_free_quantities(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from game import sidebar
        army=SimpleNamespace(rakiety_krotkiego_zasiegu=30,rakiety_sredniego_zasiegu=0,rakiety_dalekiego_zasiegu=2,okrety_wojenne_ilosc=4,lotniskowce_ilosc=1,
                             okrety_podwodne_ilosc=0,czolgi_ilosc=120,wozy_opancerzone_ilosc=10,wyrzutnie_rakiet_ilosc=7,mysliwce_ilosc=50,drony_ilosc=3)
        with self.app.test_request_context(),patch('game.governance.army_for_country',return_value=army),\
             patch('game.military_service.active_counts',return_value={'czolgi_ilosc':100,'wyrzutnie_rakiet_ilosc':5,'okrety_wojenne_ilosc':1}),\
             patch('game.nuclear.total',return_value=3),patch('game.nuclear.loaded',return_value=2),patch('game.military_navy.carriers_at_sea',return_value=1),\
             patch('sqlalchemy.orm.Session.scalars',return_value=[]):
            items=sidebar.armament_items(db.session,1)
        self.assertEqual([i['code'] for i in items],['short_missiles','medium_missiles','long_missiles','warships','carriers','submarines',
                                                     'tanks','armored','launchers','fighters','drones','warheads'])
        by={i['code']:i for i in items}
        self.assertEqual((by['tanks']['quantity'],by['tanks']['total']),(20,120))        # czołgi w bazach nie leżą w magazynie
        self.assertEqual(by['launchers']['quantity'],2);self.assertEqual(by['carriers']['quantity'],0)
        self.assertEqual((by['warheads']['quantity'],by['warheads']['used']),(1,2))      # głowice w silosach
        self.assertIn('RAKIETA%20KR%C3%93TKIEGO%20ZASI%C4%98GU.svg',by['short_missiles']['icon'])
        self.assertIn('WYRZUTNIA%20RAKIET.svg',by['launchers']['icon'])

    def test_sidebar_renders_armament_shelf_under_resources(self):
        items=[{'code':'tanks','label':'Czołgi','icon':'/static/icons/CZOŁG.svg','quantity':20,'total':120,'used':100}]
        self.app.context_processor(lambda:{'game_sidebar_warehouse':[{'code':'zelazo','label':'Żelazo','icon':'/static/icons/ŻELAZO.svg','quantity':5,'depletion_date':None}],
                                           'game_sidebar_armament':items})
        html=self.client.get('/game/sily-zbrojne').get_data(as_text=True)
        self.assertIn('sidebar-armament',html);self.assertLess(html.index('Żelazo: 5'),html.index('Uzbrojenie'))
        self.assertIn('W bazach, misjach i armiach: 100',html);self.assertIn('Łącznie: 120',html)

    def test_army_screen_uses_missile_icons_by_range(self):
        html=self.client.get('/game/sily-zbrojne').get_data(as_text=True)
        for name in ('RAKIETA%20KR%C3%93TKIEGO%20ZASI%C4%98GU.svg','RAKIETA%20%C5%9AREDNIEGO%20ZASI%C4%98GU.svg','RAKIETA%20DALEKIEGO%20ZASI%C4%98GU.svg','WYRZUTNIA%20RAKIET.svg'):
            self.assertIn(name,html)
