"""Korekta wsteczna (UAT / PREPROD, 28 Nov 2026): obce bazy na terytorium przejętym przed zmianą reguły.

    ENV_NAME=UAT venv/bin/python migrations/sql/foreign_bases_20261128.py            # podgląd
    ENV_NAME=UAT venv/bin/python migrations/sql/foreign_bases_20261128.py --apply    # zapis

Od 28 Nov 2026 bazy państw trzecich na terytorium zaanektowanym (region albo całe państwo) przechodzą na zwycięzcę
(game.land_war.seize_foreign_bases). Skrypt stosuje tę regułę do przejęć sprzed zmiany: baza leży w regionie, który
przeszedł na obecnego właściciela przez aneksję lub utratę suwerenności (game_region_transfers), nie jest okupowana,
a jej właściciel nie ma od obecnego gospodarza pozwolenia na bazę w tym regionie (bazy zbudowane legalnie po przejęciu
zostają). Uruchamiać z ENV_NAME środowiska (UAT, PREPROD), w katalogu tego środowiska.
"""
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main(apply):
    from apscheduler.schedulers.background import BackgroundScheduler
    BackgroundScheduler.start = lambda *a, **k: None   # bez harmonogramów gry w procesie skryptu
    from zeus_app import app
    from extensions import db
    from sqlalchemy import select
    from sqlalchemy.orm import Session
    from models import Region, Panstwo
    from game.military_models import MilitaryBase
    from game.governance import controller_id
    from game.region_history import RegionTransfer
    from game.base_permits import BasePermit
    from game.land_war import active_occupation, seize_foreign_bases
    from game.finance_service import game_now
    assert os.environ.get('ENV_NAME') in ('UAT', 'PREPROD'), 'Ustaw ENV_NAME=UAT albo ENV_NAME=PREPROD.'
    with app.app_context(), Session(db.engine) as session, session.begin():
        print('Baza danych:', db.engine.url.database)
        names = dict(session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa)).all())
        plan = {}
        for base, owner in session.execute(select(MilitaryBase, Region.panstwo_id).join(Region, Region.region_id == MilitaryBase.region_id)
                                           .where(MilitaryBase.health > 0).order_by(MilitaryBase.id)):
            host = controller_id(session, owner)
            guest = controller_id(session, base.panstwo_id)
            if host is None or host == guest:
                continue
            transferred = session.scalar(select(RegionTransfer.id).where(RegionTransfer.region_id == base.region_id, RegionTransfer.to_country_id == host,
                                                                         RegionTransfer.kind.in_(['ANNEX', 'SOVEREIGNTY'])))
            if transferred is None or active_occupation(session, 'base', base.id) is not None:
                continue
            permitted = session.scalar(select(BasePermit.id).where(BasePermit.host_country_id == host, BasePermit.guest_country_id == guest,
                                                                   BasePermit.region_id == base.region_id, BasePermit.status.in_(['ACTIVE', 'FROZEN'])))
            if permitted is not None:
                continue
            plan.setdefault((host, base.region_id), set()).add(base.id)
            print(f'  baza #{base.id} ({base.kind}) państwa {names.get(base.panstwo_id)} w regionie {base.region_id} → {names.get(host)}; garnizon {base.garrison}')
        print('Do przeniesienia:', sum(len(ids) for ids in plan.values()))
        if not apply:
            session.rollback()
            print('Podgląd — bez zmian. Zapis: --apply')
            return
        now = game_now()
        for (host, region), ids in plan.items():
            seize_foreign_bases(session, [region], host, now, only=ids)
        print('Zapisano.')


if __name__ == '__main__':
    main('--apply' in sys.argv[1:])
