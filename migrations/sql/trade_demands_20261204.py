"""Zapotrzebowania handlowe (ZEUS-GAME-0005, 4 Dec 2026) — UAT.

    venv/bin/python migrations/sql/trade_demands_20261204.py uat [--dry-run]

Migracja OBOWIĄZKOWA przed wdrożeniem kodu (model TradeOffer ma nową kolumnę). Zmiany idempotentne; DDL czeka na blokadę
metadanych najwyżej LOCK_WAIT sekund i jest ponawiany (jak loan_collection_20261204):
- tabela game_trade_demands (zapotrzebowanie państwa na jeden towar; bez kluczy obcych);
- game_trade_offers.demand_id INT NULL (oferta złożona w odpowiedzi na zapotrzebowanie — poza rynkiem ogólnym).
"""
import sys
import time
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

DEMANDS_TABLE = """CREATE TABLE game_trade_demands (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    panstwo_id INT NOT NULL,
    user_id INT NOT NULL,
    code VARCHAR(40) NOT NULL,
    quantity BIGINT NOT NULL,
    remaining BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'open',
    request_id VARCHAR(36) NOT NULL,
    created_game_at DATETIME NOT NULL,
    closed_game_at DATETIME NULL,
    created_at DATETIME NOT NULL,
    UNIQUE KEY uq_trade_demand_request (panstwo_id, request_id),
    KEY ix_game_trade_demands_panstwo_id (panstwo_id),
    KEY ix_game_trade_demands_status (status),
    CONSTRAINT ck_trade_demand_values CHECK (quantity > 0 AND remaining >= 0 AND remaining <= quantity
        AND status IN ('open','fulfilled','expired','cancelled'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

LOCK_WAIT = 5
ATTEMPTS = 24


def changes(connection):
    inspector = inspect(connection)
    result = []
    if not inspector.has_table('game_trade_demands'):
        result.append(DEMANDS_TABLE)
    if 'demand_id' not in {c['name'] for c in inspector.get_columns('game_trade_offers')}:
        result.append('ALTER TABLE game_trade_offers ADD COLUMN demand_id INT NULL, ADD KEY ix_game_trade_offers_demand_id (demand_id)')
    return result


def main(target, dry_run=False):
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        connection.execute(text(f'SET SESSION lock_wait_timeout = {LOCK_WAIT}'))
        pending = changes(connection)
        connection.rollback()
        for statement in pending:
            print(f'{database}: {" ".join(statement.split())[:160]}…')
            if dry_run:
                continue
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
        print(f'{database}: {"brak zmian" if not pending else "--dry-run, bez zmian" if dry_run else "zmiany zastosowane"}.')


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: trade_demands_20261204.py uat|preprod [--dry-run]')
    main(args[0], '--dry-run' in sys.argv)
