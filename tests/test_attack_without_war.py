"""28 Nov 2026: zaatakować można każde państwo — atak bez wojny automatycznie ją wypowiada (zgoda: declare_war),
relacja spada do „wrogie”; zawieszenie broni i karencja po pokoju nadal blokują. Utrata suwerenności kończy wojny;
PAGA2 nie trzyma floty przy nieistniejących celach i rozprasza ją między cele."""
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch
from extensions import db
from models import Stosunki, DictStosunkiRelacja
from game.diplomacy_models import DiplomaticAction
from game.diplomacy_service import WAR_PROMPT
from game.military_models import MilitaryOrder
from game.military_service import create_order, enemies
from game.finance_service import FinanceError
from test_game_military import MilitaryFixture, NOW


class AttackWithoutWarTests(MilitaryFixture):
    def setUp(self):
        super().setUp()
        db.session.add(DictStosunkiRelacja(relacja_id=1, relacja_nazwa='Sojusznicze'))
        db.session.add(Stosunki(PANSTWO_ID=1, PANSTWO_ID2=2, relacja_id=1, stan_id=1)); db.session.commit()   # sojusz, pokój
        base = self.base(); base.map_x = 0; base.map_y = 0; base.garrison = {'launchers': 1}; db.session.commit()
        point = patch('game.military_flights.region_point', return_value=[100, 0]); point.start(); self.addCleanup(point.stop)
        self.data = {'source_base_id': base.id, 'kind': 'missile', 'region_id': 2, 'missile_type': 'short', 'missiles': 2, 'infrastructure': 'road'}

    def order(self, **extra):
        with patch('game.military_service._country_for_user', return_value=SimpleNamespace(PANSTWO_ID=1)):
            return create_order(1, {**self.data, **extra})

    def test_attack_on_ally_asks_then_declares_war_and_breaks_alliance(self):
        with self.assertRaises(FinanceError) as error: self.order()
        self.assertEqual(str(error.exception), WAR_PROMPT)
        self.assertEqual(db.session.query(MilitaryOrder).count(), 0)
        self.order(declare_war=True)
        db.session.expire_all()
        row = db.session.query(Stosunki.stan_id, Stosunki.relacja_id).one()
        self.assertEqual(tuple(row), (8, 10))            # wojna kinetyczna, „wrogie”
        action = db.session.query(DiplomaticAction).one()
        self.assertEqual((action.kind, action.status, action.source_country_id, action.target_country_id), ('WAR', 'APPLIED', 1, 2))
        self.assertEqual(db.session.query(MilitaryOrder).count(), 1)
        self.assertEqual(enemies(db.session, 1), [2])
        self.order()                                                          # wojna trwa — bez ponownej zgody
        self.assertEqual(db.session.query(DiplomaticAction).count(), 1)

    def test_ceasefire_still_blocks_attack(self):
        with patch('game.diplomacy_service.ceasefire_until', return_value=NOW + timedelta(days=5)):
            with self.assertRaises(FinanceError) as error: self.order(declare_war=True)
        self.assertIn('zawieszenie broni', str(error.exception))
        db.session.expire_all()
        self.assertEqual((db.session.query(Stosunki.stan_id).scalar(), db.session.query(MilitaryOrder).count()), (1, 0))

    def test_own_territory_cannot_be_attacked(self):
        with self.assertRaises(FinanceError): self.order(region_id=1, declare_war=True)

    def test_war_page_and_menu_available_without_war(self):
        self.assertEqual(enemies(db.session, 1), [])
        with patch('game.military.land_targets', return_value=[]):
            html = self.client.get('/game/panel-wojenny').get_data(as_text=True)
        import json, re
        config = json.loads(re.search(r'<script type="application/json" id="military-config">(.*?)</script>', html, re.S).group(1))
        self.assertEqual((config['warPrompt'], config['enemyIds']), (WAR_PROMPT, []))   # komunikat okna ataku, bez wojny


class SovereigntyEndsWarsTests(MilitaryFixture):
    def test_lost_country_is_no_enemy_and_its_wars_end(self):
        from game.land_war_models import SovereigntyLoss
        from game.sovereignty import end_wars
        db.session.add_all([Stosunki(PANSTWO_ID=1, PANSTWO_ID2=2, relacja_id=10, stan_id=8), Stosunki(PANSTWO_ID=2, PANSTWO_ID2=3, relacja_id=10, stan_id=8)])
        db.session.commit()
        self.assertEqual(enemies(db.session, 1), [2])
        db.session.add(SovereigntyLoss(panstwo_id=2, annexed_by=3, capital_region_id=2, lost_at=NOW)); db.session.commit()
        self.assertEqual(enemies(db.session, 1), [])                         # państwo bez suwerenności nie jest przeciwnikiem
        self.assertEqual(end_wars(db.session, 2, NOW), 2); db.session.commit()
        self.assertEqual({stan for (stan,) in db.session.query(Stosunki.stan_id)}, {1})


class PagaFleetTests(MilitaryFixture):
    def fleet_ctx(self, vessels):
        from game.paga2 import war
        ctx = SimpleNamespace(country_id=1, traits={}, _vessels=vessels)
        return war, ctx

    def test_vessels_return_when_enemy_has_no_targets(self):
        from game.paga2 import war
        base = SimpleNamespace(id=5, kind='naval', health=100, map_x=0, map_y=0, garrison={'warships': 1})
        vessels = [war.NSV(9, 'warships', 'stationed', 5, [10, 10], [10, 10])]
        _, ctx = self.fleet_ctx(vessels)
        options = war.naval_options(ctx, SimpleNamespace(bases=[base]), [], {7})   # wojna z państwem bez żadnych celów
        self.assertEqual([(o.action, o.payload['vessel_id'], o.payload['base_id']) for o in options], [('VESSEL_RETURN', 9, 5)])

    def test_sailing_spreads_over_targets(self):
        from game.paga2 import war
        bases = [SimpleNamespace(id=i, kind='naval', health=100, map_x=0, map_y=0, garrison={'warships': 1, 'submarines': 0}) for i in (1, 2, 3)]
        near, far = [100, 0], [300, 0]
        targets = [('city', 1, '1', near, 7, False), ('city', 2, '2', far, 7, False)]
        at_near = [war.NSV(20 + i, 'warships', 'stationed', 9, near, near) for i in range(2)]   # przy bliższym celu już 2 okręty
        _, ctx = self.fleet_ctx(at_near)
        with patch('game.paga2.war.km', side_effect=lambda ctx, a, b: abs(a[0] - b[0]) + abs(a[1] - b[1])), \
             patch('game.paga2.war.busy', return_value=0), patch('game.paga2.war.sea_point', side_effect=lambda ctx, p: p):
            options = [o for o in war.naval_options(ctx, SimpleNamespace(bases=bases), targets, {7}) if o.action == 'VESSEL_SAIL']
        self.assertEqual([(o.payload['x'], o.payload['y']) for o in options], [(300, 0), (300, 0)])   # 2 do dalszego celu, trzeci czeka


if __name__ == '__main__':
    import unittest; unittest.main()
