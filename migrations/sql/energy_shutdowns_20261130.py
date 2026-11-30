"""Wyłączenia obiektów przy deficycie energii (UAT / PREPROD, 30 Nov 2026 — ZEUS-GAME-0001 / WYM0007).

    venv/bin/python migrations/sql/energy_shutdowns_20261130.py uat
    venv/bin/python migrations/sql/energy_shutdowns_20261130.py preprod

Tworzy tabelę game_energy_shutdowns (państwo, rodzaj obiektu: factory / airport / rail, id obiektu, czas gry wyłączenia).
Tabela jest opcjonalna — bez niej kod działa jak wcześniej (bez wyłączania lotnisk i kolei przy deficycie).
Skrypt jest idempotentny i nie zmienia istniejących danych.
"""
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

DDL = """CREATE TABLE game_energy_shutdowns (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    panstwo_id INT NOT NULL,
    kind VARCHAR(16) NOT NULL,
    object_id INT NOT NULL,
    since DATETIME NOT NULL,
    UNIQUE KEY uq_energy_shutdown (panstwo_id, kind, object_id),
    KEY ix_game_energy_shutdowns_panstwo_id (panstwo_id),
    KEY ix_energy_shutdown_kind_object (kind, object_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""


def main(target):
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url)
    with engine.begin() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        if inspect(connection).has_table('game_energy_shutdowns'):
            print(f'{database}: tabela game_energy_shutdowns już istnieje.')
        else:
            connection.execute(text(DDL))
            print(f'{database}: utworzono tabelę game_energy_shutdowns.')


if __name__ == '__main__':
    args = sys.argv[1:]
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: energy_shutdowns_20261130.py uat|preprod')
    main(args[0])
