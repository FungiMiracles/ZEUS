"""Liczba sztuk zamówionych w zleceniu produkcji fabryki (UAT / PREPROD, 4 Dec 2026).

    venv/bin/python migrations/sql/production_ordered_20261204.py uat [--dry-run]
    venv/bin/python migrations/sql/production_ordered_20261204.py preprod [--dry-run]

Dodaje kolumnę game_ammunition_factories.production_ordered (INT, NULL) — liczba sztuk z bieżącego zlecenia produkcji
(production_target to liczba sztuk, które zostały do wyprodukowania). Służy do postępu „Wyprodukowano: X z Y — Z%”.
Dotychczasowe zlecenia zostają z NULL — kod przyjmuje wtedy pozostałą liczbę sztuk jako całe zlecenie.
Migracja OBOWIĄZKOWA przed wdrożeniem kodu (model AmmunitionFactory czyta kolumnę). Skrypt jest idempotentny;
DDL czeka na blokadę metadanych najwyżej LOCK_WAIT sekund i jest ponawiana (gra nie zostaje wstrzymana).
"""
import sys
import time
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

LOCK_WAIT = 5
ATTEMPTS = 6
TABLE, COLUMN, KIND = 'game_ammunition_factories', 'production_ordered', 'INT NULL'


def main(target, dry_run=False):
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        connection.execute(text(f'SET SESSION lock_wait_timeout = {LOCK_WAIT}'))
        existing = {c['name'] for c in inspect(connection).get_columns(TABLE)}
        connection.rollback()
        if COLUMN in existing:
            print(f'{database}: kolumna {TABLE}.{COLUMN} już istnieje.'); return
        statement = f'ALTER TABLE {TABLE} ADD COLUMN {COLUMN} {KIND}'
        print(f'{database}: {statement}')
        if dry_run:
            print(f'{database}: --dry-run, bez zmian.'); return
        for attempt in range(1, ATTEMPTS + 1):
            try:
                connection.execute(text(statement))
                connection.commit()
                break
            except OperationalError as exc:
                connection.rollback()
                if 'Lock wait timeout' not in str(exc) or attempt == ATTEMPTS:
                    raise
                print(f'  blokada metadanych — ponowienie {attempt}/{ATTEMPTS - 1}')
                time.sleep(2)
        print(f'{database}: dodano kolumnę {TABLE}.{COLUMN}.')


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: production_ordered_20261204.py uat|preprod [--dry-run]')
    main(args[0], '--dry-run' in sys.argv)
