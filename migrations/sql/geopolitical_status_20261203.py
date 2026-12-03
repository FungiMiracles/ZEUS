"""Geopolityczny status państwa (UAT / PREPROD, 3 Dec 2026 — ZEUS-GAME-0004 / WYM0024–WYM0037).

    venv/bin/python migrations/sql/geopolitical_status_20261203.py uat [--dry-run]
    venv/bin/python migrations/sql/geopolitical_status_20261203.py preprod [--dry-run]

Migracja OBOWIĄZKOWA przed wdrożeniem kodu (model StateBudget ma kolumnę status_income). Zmiany idempotentne;
każda instrukcja DDL czeka na blokadę metadanych najwyżej LOCK_WAIT sekund (lock_wait_timeout) i jest ponawiana —
3 Dec 2026 CREATE TABLE z kluczem obcym do panstwa czekał na długą transakcję serwera i wstrzymał zapytania gry na UAT.
Tabele nie mają kluczy obcych (jak inne opcjonalne tabele gry), żeby nie blokować tabel panstwa i game_users.
istniejące wiersze spełniają nowe ograniczenia bez zmiany danych:
- tabela game_geopolitical_status (bieżący status państwa, zwłoka degradacji, warunki),
- tabela game_geopolitical_changes (historia awansów i degradacji, okno awansu gracza),
- tabela game_sanctions (sankcje gospodarcze hegemonów i potęg kontynentalnych, WYM0033),
- game_state_budgets: kolumna status_income DECIMAL(30,2) NOT NULL DEFAULT 0 (premia za status do budżetu okresu);
  ograniczenia: status_income >= 0;
  budget_total = opening_reserve + tax_total + rail_income + air_income + status_income - imf_collection - COALESCE(military_upkeep, 0);
- game_state_financial_transactions: dozwolona operacja STATUS_INCOME (CREDIT, bez sektora),
- game_intelligence_missions: dozwolony rodzaj misji 'sabotage' (sabotaż obiektu, WYM0036).
"""
import sys
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

STATUS_TABLE = """CREATE TABLE game_geopolitical_status (
    panstwo_id INT NOT NULL PRIMARY KEY,
    status VARCHAR(16) NOT NULL DEFAULT 'peripheral',
    since DATETIME NOT NULL,
    qualified VARCHAR(16) NOT NULL DEFAULT 'peripheral',
    grace_since DATETIME NULL,
    grace_period INT NULL,
    details JSON NULL,
    checked_at DATETIME NULL,
    updated_at DATETIME NOT NULL,
    CONSTRAINT ck_geo_status CHECK (status IN ('peripheral','significant','regional','continental','hegemon')
        AND qualified IN ('peripheral','significant','regional','continental','hegemon'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

CHANGES_TABLE = """CREATE TABLE game_geopolitical_changes (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    panstwo_id INT NOT NULL,
    old_status VARCHAR(16) NULL,
    new_status VARCHAR(16) NOT NULL,
    kind VARCHAR(16) NOT NULL,
    game_at DATETIME NOT NULL,
    event_id INT NULL,
    user_id INT NULL,
    seen_at DATETIME NULL,
    created_at DATETIME NOT NULL,
    KEY ix_game_geopolitical_changes_panstwo_id (panstwo_id),
    KEY ix_geo_change_user_seen (user_id, seen_at),
    CONSTRAINT ck_geo_change_kind CHECK (kind IN ('initial','promotion','demotion'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

SANCTIONS_TABLE = """CREATE TABLE game_sanctions (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    imposer_id INT NOT NULL,
    target_id INT NOT NULL,
    goods JSON NOT NULL,
    months INT NOT NULL,
    starts_at DATETIME NOT NULL,
    ends_at DATETIME NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'active',
    ended_at DATETIME NULL,
    user_id INT NULL,
    request_id VARCHAR(36) NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE KEY uq_sanction_request (imposer_id, request_id),
    KEY ix_game_sanctions_imposer_id (imposer_id),
    KEY ix_game_sanctions_target_id (target_id),
    KEY ix_sanction_active (status, ends_at),
    CONSTRAINT ck_sanction_values CHECK (status IN ('active','lifted','revoked') AND months IN (3,6,9,12))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

BUDGET_AMOUNTS = ('opening_reserve >= 0 AND tax_total >= 0 AND budget_total >= 0 AND expenditure_total >= 0 '
                  'AND closing_reserve >= 0 AND imf_collection >= 0 AND rail_income >= 0 AND air_income >= 0 AND status_income >= 0 '
                  'AND (military_upkeep IS NULL OR military_upkeep >= 0)')
BUDGET_BALANCE = ('budget_total = opening_reserve + tax_total + rail_income + air_income + status_income - imf_collection - COALESCE(military_upkeep, 0) '
                  'AND budget_total = expenditure_total + closing_reserve')
OPERATION = ("(operation_type IN ('TAX_PIT', 'TAX_CIT', 'TAX_GENERAL', 'RAIL_INCOME', 'AIR_INCOME', 'STATUS_INCOME') AND direction = 'CREDIT' AND category_code IS NULL) "
             "OR (operation_type = 'BUDGET_ALLOCATION' AND direction = 'DEBIT' AND category_code IS NOT NULL AND category_code <> 'reserve') "
             "OR (operation_type IN ('IMF_COLLECTION', 'MILITARY_UPKEEP') AND direction = 'DEBIT' AND category_code IS NULL)")


MISSION_KIND = ("kind IN ('bases','defenses','nuclear','resources','infrastructure','silos','mines','cyber_energy','cyber_rail',"
                "'cyber_port','arson','rail_explosive','power','warehouses','sabotage')")


def checks(connection, table):
    return {c['name']: (c.get('sqltext') or '') for c in inspect(connection).get_check_constraints(table)}


def changes(connection):
    result = []
    inspector = inspect(connection)
    if not inspector.has_table('game_geopolitical_status'):
        result.append(STATUS_TABLE)
    if not inspector.has_table('game_geopolitical_changes'):
        result.append(CHANGES_TABLE)
    if not inspector.has_table('game_sanctions'):
        result.append(SANCTIONS_TABLE)
    columns = {c['name'] for c in inspector.get_columns('game_state_budgets')}
    assert 'military_upkeep' in columns, 'Najpierw wykonaj migrację utrzymania wojska (military_upkeep_20261123).'
    clauses = []
    if 'status_income' not in columns:
        clauses.append('ADD COLUMN status_income DECIMAL(30,2) NOT NULL DEFAULT 0 AFTER air_income')
    budget_checks = checks(connection, 'game_state_budgets')
    if 'status_income' not in budget_checks.get('ck_gsb_amounts', ''):
        clauses += ['DROP CHECK ck_gsb_amounts', f'ADD CONSTRAINT ck_gsb_amounts CHECK ({BUDGET_AMOUNTS})']
    if 'status_income' not in budget_checks.get('ck_gsb_balance', ''):
        clauses += ['DROP CHECK ck_gsb_balance', f'ADD CONSTRAINT ck_gsb_balance CHECK ({BUDGET_BALANCE})']
    if clauses:
        result.append('ALTER TABLE game_state_budgets ' + ', '.join(clauses))
    if 'STATUS_INCOME' not in checks(connection, 'game_state_financial_transactions').get('ck_gsft_operation', ''):
        result.append(f'ALTER TABLE game_state_financial_transactions DROP CHECK ck_gsft_operation, ADD CONSTRAINT ck_gsft_operation CHECK ({OPERATION})')
    if 'sabotage' not in checks(connection, 'game_intelligence_missions').get('ck_intelligence_mission_kind', ''):
        result.append(f'ALTER TABLE game_intelligence_missions DROP CHECK ck_intelligence_mission_kind, ADD CONSTRAINT ck_intelligence_mission_kind CHECK ({MISSION_KIND})')
    return result


LOCK_WAIT = 5
ATTEMPTS = 24


def main(target, dry_run=False):
    import time
    from sqlalchemy.exc import OperationalError
    env_file, database = TARGETS[target]
    url = database_url(env_file)
    assert make_url(url).database == database, 'Migracja wyłącznie dla bazy ' + database
    engine = create_engine(url, hide_parameters=True)
    with engine.connect() as connection:
        assert connection.execute(text('SELECT DATABASE()')).scalar() == database
        connection.execute(text(f'SET SESSION lock_wait_timeout = {LOCK_WAIT}'))
        pending = changes(connection)
        connection.rollback()
        if not pending:
            print(f'{database}: schemat aktualny.'); return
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
        print(f'{database}: {"--dry-run, bez zmian" if dry_run else "zmiany zastosowane"}.')


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: geopolitical_status_20261203.py uat|preprod [--dry-run]')
    main(args[0], '--dry-run' in sys.argv)
