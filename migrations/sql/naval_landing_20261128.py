"""Desant wojsk z okrętów (UAT / PREPROD, 28 Nov 2026).

    venv/bin/python migrations/sql/naval_landing_20261128.py uat
    venv/bin/python migrations/sql/naval_landing_20261128.py preprod

game_military_vessels: poziom okrętu (prędkość, ładowność, czas na morzu), termin powrotu z morza, przymusowy powrót
i miejsce zejścia wojsk na ląd. game_land_armies: okręt przewożący armię desantu (status EMBARKED).
Migracja jest obowiązkowa przed wdrożeniem kodu (model odczytuje nowe kolumny). Skrypt jest idempotentny.
"""
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

VESSEL_COLUMNS = {
    'level': 'ALTER TABLE game_military_vessels ADD COLUMN level INTEGER NOT NULL DEFAULT 1',
    'sea_until': 'ALTER TABLE game_military_vessels ADD COLUMN sea_until DATETIME NULL',
    'forced_return': 'ALTER TABLE game_military_vessels ADD COLUMN forced_return TINYINT(1) NOT NULL DEFAULT 0',
    'landing_x': 'ALTER TABLE game_military_vessels ADD COLUMN landing_x DOUBLE NULL',
    'landing_y': 'ALTER TABLE game_military_vessels ADD COLUMN landing_y DOUBLE NULL',
}
ARMY_COLUMN = ('ALTER TABLE game_land_armies ADD COLUMN vessel_id INTEGER NULL, ADD INDEX ix_game_land_armies_vessel_id (vessel_id), '
               'ADD CONSTRAINT fk_land_army_vessel FOREIGN KEY (vessel_id) REFERENCES game_military_vessels (id) ON DELETE SET NULL')


def main(target):
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url)
    inspector = inspect(engine)
    vessel = {c['name'] for c in inspector.get_columns('game_military_vessels')}
    army = {c['name'] for c in inspector.get_columns('game_land_armies')}
    with engine.begin() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        for name, sql in VESSEL_COLUMNS.items():
            if name in vessel:
                print(f'{database}: game_military_vessels.{name} już istnieje.')
            else:
                connection.execute(text(sql)); print(f'{database}: dodano game_military_vessels.{name}.')
        if 'vessel_id' in army:
            print(f'{database}: game_land_armies.vessel_id już istnieje.')
        else:
            connection.execute(text(ARMY_COLUMN)); print(f'{database}: dodano game_land_armies.vessel_id.')


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in TARGETS:
        raise SystemExit('Użycie: naval_landing_20261128.py uat|preprod')
    main(sys.argv[1])
