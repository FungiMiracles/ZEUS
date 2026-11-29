"""28 Nov 2026: desant z okrętu wojennego, poziomy okrętów, czas na morzu i przejęcie obcych baz po aneksji."""
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
from sqlalchemy import select
from extensions import db
from models import Region, Wojsko
from game import naval_landing
from game.military_models import MilitaryBase, MilitaryVessel, MilitaryExpense
from game.land_war_models import LandArmy
from game.military_navy import settle_vessels
from game.finance_service import FinanceError
from game.forum_models import GameNotification
from test_game_military import MilitaryFixture, NOW

COAST, SEA, TARGET = [200.0, 0.0], [210.0, 0.0], (300.0, 0.0)


class LandingFixture(MilitaryFixture):
    def setUp(self):
        super().setUp()
        for target in ('game.finance_service.game_now', 'game.land_war.game_now'):
            clock = patch(target, return_value=NOW); clock.start(); self.addCleanup(clock.stop)
        db.session.get(Region, 1).region_polozenie_id = 2; db.session.commit()
        self.port = self.base('naval'); self.port.map_x = 0; self.port.map_y = 0
        self.port.garrison = {'soldiers': 5000, 'warships': 2, 'submarines': 0}; db.session.commit()
        self.tech = patch('game.naval_landing.has_technology', return_value=True); self.tech.start(); self.addCleanup(self.tech.stop)

    def fleet(self):
        fleet = naval_landing.ensure_fleet(db.session, db.session.get(MilitaryBase, self.port.id)); db.session.commit()
        return fleet

    def world(self, enemies=(2,)):
        city = SimpleNamespace(miasto_id=7)
        return [patch('game.military_service.enemies', return_value=list(enemies)),
                patch('game.land_war.target_state', return_value=(city, 2, 2, 1, 'Port Wroga', TARGET)),
                patch('game.naval_landing.landing_site', return_value=(COAST, SEA, [COAST, list(TARGET)])),
                patch('game.land_war.march_route', return_value=[COAST, list(TARGET)]),
                patch('game.military_navy.navigation_route', return_value=[[0.0, 0.0], SEA]),
                patch('game.land_war.border_fraction', return_value=.5)]

    def launch(self, vessel_id, **cargo):
        data = {'base_id': self.port.id, 'vessel_id': vessel_id, 'target_kind': 'city', 'target_id': 7, 'request_id': str(uuid4()),
                'soldiers': 1000, 'tanks': 2, 'armored': 2, **cargo}
        self.change('landing', **data)


class TechnologyAndLevelTests(LandingFixture):
    def test_technology_bubble_cost_and_duration(self):
        from game.industry_catalog import TECHNOLOGIES
        from game.research_timing import DURATION_DAYS
        from game.research import technology_layout
        rule = TECHNOLOGIES['naval_landing']
        self.assertEqual((rule['label'], rule['cost'], rule['parent'], rule['icon']), ('Desant wojsk', 300, 'warship', 'landing'))
        self.assertEqual(DURATION_DAYS['naval_landing'], 30)   # 29 Nov 2026 (było 7)
        self.assertIn('naval_landing', technology_layout()['positions'])

    def test_levels_speed_capacity_and_months(self):
        vessel = MilitaryVessel(kind='warships', level=3)
        self.assertEqual((naval_landing.vessel_speed(vessel), naval_landing.rule(vessel)['soldiers'], naval_landing.rule(vessel)['tanks']), (200, 5000, 10))
        self.assertEqual(naval_landing.vessel_speed(MilitaryVessel(kind='submarines', level=3)), 100)   # poziomy tylko okrętów wojennych
        self.assertEqual(naval_landing.add_months(datetime(3002, 1, 31), 1), datetime(3002, 2, 28))
        self.assertEqual(naval_landing.sea_deadline(MilitaryVessel(kind='warships', level=2), NOW), datetime(2990, 3, 1))

    def test_fleet_records_match_ships_in_port_and_upgrade(self):
        fleet = self.fleet()
        self.assertEqual([v.level for v in fleet], [1, 1])
        self.change('upgrade_vessel', vessel_id=fleet[0].id)
        self.assertEqual(db.session.get(MilitaryVessel, fleet[0].id).level, 2)
        self.change('upgrade_vessel', vessel_id=fleet[0].id)
        self.assertEqual(db.session.get(MilitaryVessel, fleet[0].id).level, 3)
        self.assertEqual(sorted(e.amount for e in db.session.scalars(select(MilitaryExpense).where(MilitaryExpense.base_id.is_(None)))),
                         [Decimal('5000000000.00'), Decimal('15000000000.00')])
        with self.assertRaises(FinanceError): self.change('upgrade_vessel', vessel_id=fleet[0].id)   # najwyższy poziom
        self.assertEqual(len(self.fleet()), 2)                                                         # bez duplikatów
        self.tech.stop()
        with patch('game.naval_landing.has_technology', return_value=False):
            with self.assertRaises(FinanceError) as error: self.change('upgrade_vessel', vessel_id=fleet[1].id)
        self.tech.start()
        self.assertIn('Desant wojsk', str(error.exception))


class RenameTests(LandingFixture):
    def test_docked_vessel_can_be_renamed(self):
        vessel = self.fleet()[0]
        self.change('rename_vessel', vessel_id=vessel.id, name='  ORP Desant  ')
        self.assertEqual(db.session.get(MilitaryVessel, vessel.id).name, 'ORP Desant')
        for name in ['', 'a' * 121, 'x\ny']:
            with self.assertRaises(FinanceError): self.change('rename_vessel', vessel_id=vessel.id, name=name)
        db.session.get(MilitaryVessel, vessel.id).panstwo_id = 2; db.session.commit()
        with self.assertRaises(FinanceError): self.change('rename_vessel', vessel_id=vessel.id, name='Cudzy')


class LandingTests(LandingFixture):
    def test_launch_takes_soldiers_from_port_and_equipment_from_stock(self):
        vessel = self.fleet()[0]
        patches = self.world()
        for item in patches: item.start()
        try:
            self.launch(vessel.id)
        finally:
            for item in patches: item.stop()
        army = db.session.scalar(select(LandArmy))
        vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((army.status, army.vessel_id, army.soldiers, army.tanks, army.armored), ('EMBARKED', vessel.id, 1000, 2, 2))
        self.assertEqual((vessel.status, vessel.arrives_at, vessel.sea_until), ('sailing', NOW + timedelta(hours=2.1), datetime(2990, 2, 1)))
        self.assertEqual([vessel.landing_x, vessel.landing_y], COAST)
        self.assertEqual(db.session.get(MilitaryBase, self.port.id).garrison['soldiers'], 4000)
        army_row = db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 1))
        self.assertEqual((army_row.wojska_morskie_ilosc, army_row.wojska_ladowe_ilosc), (19000, 101000))   # żołnierze desantu → wojska lądowe

    def test_launch_validation(self):
        vessel = self.fleet()[0]
        patches = self.world()
        for item in patches: item.start()
        try:
            for cargo, text in [({'soldiers': 1001}, 'najwyżej 1000'), ({'tanks': 3}, 'najwyżej 2'), ({'soldiers': 0, 'tanks': 0, 'armored': 0}, 'Załaduj')]:
                with self.assertRaises(FinanceError) as error: self.launch(vessel.id, **cargo)
                self.assertIn(text, str(error.exception))
            with patch('game.naval_landing.free_equipment', return_value={'tanks': 1, 'armored': 5}):
                with self.assertRaises(FinanceError) as error: self.launch(vessel.id)
                self.assertIn('wolnych czołgów', str(error.exception))
            from game.diplomacy_service import WAR_PROMPT
            with patch('game.military_service.enemies', return_value=[]):   # 28 Nov 2026: bez wojny — zgoda na jej wypowiedzenie
                with self.assertRaises(FinanceError) as error: self.launch(vessel.id)
                self.assertEqual(str(error.exception), WAR_PROMPT)
            with self.assertRaises(FinanceError): self.launch(999)
        finally:
            for item in patches: item.stop()
        self.assertIsNone(db.session.scalar(select(LandArmy)))

    def test_disembark_on_arrival_then_march(self):
        vessel = self.fleet()[0]
        patches = self.world()
        for item in patches: item.start()
        try:
            self.launch(vessel.id)
            with self.assertRaises(FinanceError): self.change('redirect_vessel', vessel_id=vessel.id, x=50, y=50)   # desant na pokładzie
            settle_vessels(db.session, NOW + timedelta(hours=3), 1); db.session.commit()
        finally:
            for item in patches: item.stop()
        army = db.session.scalar(select(LandArmy)); vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((vessel.status, vessel.landing_x), ('stationed', None))
        landed = NOW + timedelta(hours=2.1)
        self.assertEqual((army.status, army.starts_at, army.arrives_at, army.speed_kmh), ('MARCHING', landed, landed + timedelta(hours=100 / 35), 35))   # 29 Nov 2026: 1000 żołnierzy i 2 wozy — 35 × (1 + 4 × 2/1000) ≈ 35 km/h (było 80)
        self.assertTrue(db.session.scalar(select(GameNotification).where(GameNotification.system_text.like('Desant:%'))))

    def test_return_with_troops_on_board_unloads_in_port(self):
        vessel = self.fleet()[0]
        patches = self.world()
        for item in patches: item.start()
        try:
            self.launch(vessel.id)
            with patch('game.military_service.game_now', return_value=NOW + timedelta(hours=1)):
                self.change('return_vessel', vessel_id=vessel.id, base_id=self.port.id)   # desant odwołany przed zejściem na ląd
            returning = db.session.get(MilitaryVessel, vessel.id)
            self.assertEqual((returning.status, returning.landing_x), ('returning', None))
            self.assertEqual(db.session.scalar(select(LandArmy.status)), 'EMBARKED')         # wojska nadal na pokładzie
            settle_vessels(db.session, NOW + timedelta(hours=5), 1); db.session.commit()
        finally:
            for item in patches: item.stop()
        army = db.session.scalar(select(LandArmy)); vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((vessel.status, army.status, army.soldiers, army.battle['toGarrison']), ('docked', 'WITHDRAWN', 0, 1000))
        self.assertEqual(db.session.get(MilitaryBase, self.port.id).garrison['soldiers'], 5000)
        row = db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 1))
        self.assertEqual((row.wojska_morskie_ilosc, row.wojska_ladowe_ilosc), (20000, 100000))       # żołnierze znów w wojskach morskich
        self.assertEqual(naval_landing.free_equipment(db.session, 1)['tanks'], 500 - db.session.get(MilitaryBase, self.port.id).garrison.get('tanks', 0))

    def test_sinking_with_troops_on_board_loses_cargo(self):
        vessel = self.fleet()[0]
        patches = self.world()
        for item in patches: item.start()
        try:
            self.launch(vessel.id)
        finally:
            for item in patches: item.stop()
        naval_landing.sink_cargo(db.session, db.session.get(MilitaryVessel, vessel.id), NOW); db.session.commit()
        army = db.session.scalar(select(LandArmy)); row = db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 1))
        self.assertEqual((army.status, army.soldiers), ('DESTROYED', 0))
        self.assertEqual((row.wojska_ladowe_ilosc, row.czolgi_ilosc, row.wozy_opancerzone_ilosc), (100000, 498, 198))


class SeaTimeTests(LandingFixture):
    def sail(self):
        vessel = self.fleet()[0]
        self.change('sail', base_id=self.port.id, vessel_kind='warships', vessel_id=vessel.id, x=100, y=0)
        return db.session.get(MilitaryVessel, vessel.id)

    def test_forced_return_after_one_month_then_docked(self):
        vessel = self.sail()
        self.assertEqual(vessel.sea_until, datetime(2990, 2, 1))
        settle_vessels(db.session, NOW + timedelta(hours=2), 1); db.session.commit()
        self.assertEqual(db.session.get(MilitaryVessel, vessel.id).status, 'stationed')
        later = datetime(2990, 2, 1, 0, 30)   # powrót trwa godzinę (100 km, 100 km/h)
        settle_vessels(db.session, later, 1); db.session.commit()
        vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((vessel.status, vessel.forced_return, vessel.return_base_id), ('returning', True, self.port.id))
        with patch('game.military_service.game_now', return_value=later):
            with self.assertRaises(FinanceError) as error: self.change('redirect_vessel', vessel_id=vessel.id, x=50, y=50)
        self.assertIn('czasu na morzu', str(error.exception))
        settle_vessels(db.session, later + timedelta(days=1), 1); db.session.commit()
        vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((vessel.status, vessel.forced_return, vessel.sea_until), ('docked', False, None))
        self.assertTrue(db.session.scalar(select(GameNotification).where(GameNotification.system_text.like('%wrócił do bazy%'))))

    def test_level_three_stays_three_months_and_sinks_without_free_base(self):
        vessel = self.fleet()[0]; vessel.level = 3; db.session.commit()
        vessel = self.sail()
        self.assertEqual(vessel.sea_until, datetime(2990, 4, 1))
        db.session.get(MilitaryBase, self.port.id).health = 0; db.session.commit()   # baza macierzysta zniszczona, innej brak
        settle_vessels(db.session, datetime(2990, 4, 2), 1); db.session.commit()   # najpierw przybycie na pozycję
        settle_vessels(db.session, datetime(2990, 4, 2), 1); db.session.commit()   # potem koniec czasu na morzu
        vessel = db.session.get(MilitaryVessel, vessel.id)
        self.assertEqual((vessel.status, vessel.health), ('sunk', 0))
        self.assertEqual(db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 1)).okrety_wojenne_ilosc, 2)


class ForeignBaseTests(MilitaryFixture):
    def test_third_country_base_passes_to_annexer_with_garrison(self):
        from game.base_permits import BasePermit
        from game.land_war import seize_foreign_bases
        BasePermit.__table__.create(db.engine, checkfirst=True)
        db.session.add_all([Wojsko(panstwo_id=3, wojska_morskie_ilosc=500, okrety_wojenne_ilosc=2, liczba_baz_morskich=1),
                            BasePermit(host_country_id=2, guest_country_id=3, region_id=2, status='ACTIVE')])
        base = MilitaryBase(panstwo_id=3, region_id=2, kind='naval', level=3, garrison={'soldiers': 300, 'warships': 2, 'submarines': 0}, map_x=5, map_y=5)
        db.session.add(base); db.session.flush()
        afloat = MilitaryVessel(panstwo_id=3, base_id=base.id, kind='warships', status='stationed', source_x=0, source_y=0, target_x=0, target_y=0, starts_at=NOW, arrives_at=NOW)
        docked = MilitaryVessel(panstwo_id=3, base_id=base.id, kind='warships', status='docked', source_x=0, source_y=0, target_x=0, target_y=0, starts_at=NOW, arrives_at=NOW)
        db.session.add_all([afloat, docked]); db.session.commit()
        seized = seize_foreign_bases(db.session, [2], 1, NOW); db.session.commit()
        self.assertEqual([item['base'] for item in seized], [base.id])
        base = db.session.get(MilitaryBase, base.id)
        self.assertEqual((base.panstwo_id, base.garrison['soldiers'], base.garrison['warships']), (1, 300, 1))   # okręt na morzu zostaje przy właścicielu
        self.assertEqual((db.session.get(MilitaryVessel, docked.id).panstwo_id, db.session.get(MilitaryVessel, afloat.id).panstwo_id,
                          db.session.get(MilitaryVessel, afloat.id).base_id), (1, 3, None))
        old = db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 3)); new = db.session.scalar(select(Wojsko).where(Wojsko.panstwo_id == 1))
        self.assertEqual((old.wojska_morskie_ilosc, old.okrety_wojenne_ilosc, old.liczba_baz_morskich), (200, 1, 0))
        self.assertEqual((new.wojska_morskie_ilosc, new.okrety_wojenne_ilosc, new.liczba_baz_morskich), (20300, 4, 2))
        self.assertEqual(db.session.scalar(select(BasePermit.status)), 'REVOKED')
        self.assertEqual(seize_foreign_bases(db.session, [2], 1, NOW), [])   # własne bazy zwycięzcy bez zmian


class PagaLandingTests(LandingFixture):
    def test_paga2_proposes_landing_on_target_unreachable_overland(self):
        from game.paga2 import war
        port = SimpleNamespace(id=self.port.id, kind='naval', health=100, map_x=0, map_y=0, operational=True, garrison={'soldiers': 5000, 'warships': 1})
        fleet = {'vessels': [{'id': 11, 'level': 1, 'health': 100, 'capacity': {'soldiers': 1000, 'tanks': 2, 'armored': 2}, 'upgradeCost': '5000000000'}],
                 'soldiers': 5000, 'equipment': {'tanks': 50, 'armored': 50}, 'levels': {str(k): v for k, v in naval_landing.LEVELS.items()},
                 'targets': [{'kind': 'city', 'id': 7, 'name': 'Port Wroga', 'countryId': 2, 'ownerId': 2, 'point': list(TARGET)}]}
        ctx = SimpleNamespace(country_id=1, traits={'loss_tolerance': 50}, now=NOW, call=lambda path, method='POST', **kw: (200, fleet))
        forces = SimpleNamespace(bases=[port], army={'wyszkolenie_ladowe': 100})
        common = [patch('game.paga2.war.busy', return_value=0), patch('game.paga2.war.land_base_for', return_value=None),
                  patch('game.paga2.war.km', return_value=300), patch('game.paga2.war.battle_intel', return_value={'targets': {}, 'marching': set()})]
        for item in common: item.start()
        try:
            with patch('game.paga2.war.battle_estimate', return_value=500):
                options = war.landing_options(ctx, forces, {}, {2})
            self.assertEqual([o.action for o in options], ['NAVAL_LANDING'])
            self.assertEqual({k: options[0].payload[k] for k in ('action', 'vessel_id', 'target_kind', 'target_id')}, {'action': 'landing', 'vessel_id': 11, 'target_kind': 'city', 'target_id': 7})
            with patch('game.paga2.war.battle_estimate', return_value=1500):   # za słaby desant — ulepszenie okrętu do poziomu 2 wystarczy
                self.assertEqual([o.action for o in war.landing_options(ctx, forces, {}, {2})], ['VESSEL_UPGRADE'])
            with patch('game.paga2.war.land_base_for', return_value=port):     # cel osiągalny lądem — zostaje najazdom
                self.assertEqual(war.landing_options(ctx, forces, {}, {2}), [])
        finally:
            for item in common: item.stop()


if __name__ == '__main__':
    import unittest; unittest.main()
