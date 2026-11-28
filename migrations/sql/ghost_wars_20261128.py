"""Korekta wsteczna (UAT / PREPROD, 28 Nov 2026): wojny z państwami, które utraciły suwerenność.

    ENV_NAME=UAT venv/bin/python migrations/sql/ghost_wars_20261128.py            # podgląd
    ENV_NAME=UAT venv/bin/python migrations/sql/ghost_wars_20261128.py --apply    # zapis

Od 28 Nov 2026 utrata suwerenności kończy wojny pokonanego (game.sovereignty.end_wars). Wcześniej wojny trwały dalej,
a państwa PAGA2 w takiej „wojnie” trzymały flotę na morzu bez celu. Skrypt kończy te wojny (stan „pokój”, wpis w historii
stosunków). Uruchamiać z ENV_NAME środowiska, w jego katalogu.
"""
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main(apply):
    from apscheduler.schedulers.background import BackgroundScheduler
    BackgroundScheduler.start = lambda *a, **k: None
    from zeus_app import app
    from extensions import db
    from sqlalchemy import select, or_
    from sqlalchemy.orm import Session, lazyload
    from models import Stosunki, Panstwo
    from game.land_war_models import SovereigntyLoss
    from game.diplomacy_service import dictionaries
    from game.sovereignty import end_wars
    from game.finance_service import game_now
    assert os.environ.get('ENV_NAME') in ('UAT', 'PREPROD'), 'Ustaw ENV_NAME=UAT albo ENV_NAME=PREPROD.'
    with app.app_context(), Session(db.engine) as session, session.begin():
        print('Baza danych:', db.engine.url.database)
        names = dict(session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa)).all())
        _, states, _ = dictionaries(session)
        hostile = {sid for key, sid in states.items() if key.startswith('wojna') or key == 'zawieszeniebroni'}
        total = 0
        for lost in sorted(set(session.scalars(select(SovereigntyLoss.panstwo_id)))):
            rows = session.execute(select(Stosunki.PANSTWO_ID, Stosunki.PANSTWO_ID2).options(lazyload('*')).where(
                or_(Stosunki.PANSTWO_ID == lost, Stosunki.PANSTWO_ID2 == lost), Stosunki.stan_id.in_(hostile))).all()
            if rows:
                others = [names.get(b if a == lost else a) for a, b in rows]
                print(f'  {names.get(lost)}: {len(rows)} — {", ".join(others)}')
                total += len(rows)
        print('Wojen do zakończenia:', total)
        if not apply:
            session.rollback(); print('Podgląd — bez zmian. Zapis: --apply'); return
        now = game_now()
        for lost in sorted(set(session.scalars(select(SovereigntyLoss.panstwo_id)))):
            end_wars(session, lost, now)
        print('Zapisano.')


if __name__ == '__main__':
    main('--apply' in sys.argv[1:])
