"""Czas budowy i rozbudowy elektrowni oraz kopalń (UAT / PREPROD, 29 Nov 2026).

    venv/bin/python migrations/sql/build_times_20261129.py uat
    venv/bin/python migrations/sql/build_times_20261129.py preprod

Dodaje kolumny:
- game_power_plants.ready_at (DATETIME, NULL) — koniec budowy elektrowni; NULL = elektrownia gotowa (wszystkie dotychczasowe),
- game_power_plants.upgrade_ready_at (DATETIME, NULL) — koniec rozbudowy na kolejny poziom (w trakcie: praca na starym poziomie),
- game_mines.upgrade_ready_at (DATETIME, NULL) — jak wyżej dla kopalni.
Migracja OBOWIĄZKOWA przed wdrożeniem kodu (modele PowerPlant i Mine czytają te kolumny). Skrypt jest idempotentny.
"""
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

COLUMNS = (('game_power_plants', 'ready_at', 'DATETIME NULL'), ('game_power_plants', 'upgrade_ready_at', 'DATETIME NULL'),
           ('game_mines', 'upgrade_ready_at', 'DATETIME NULL'))


def main(target):
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url)
    with engine.begin() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        for table, column, kind in COLUMNS:
            existing = {c['name'] for c in inspect(connection).get_columns(table)}
            if column in existing:
                print(f'{database}: kolumna {table}.{column} już istnieje.')
            else:
                connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {kind}'))
                print(f'{database}: dodano kolumnę {table}.{column}.')


if __name__ == '__main__':
    args = sys.argv[1:]
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: build_times_20261129.py uat|preprod')
    main(args[0])
