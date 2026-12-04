"""Przymusowa spłata pożyczek między państwami (UAT / PREPROD, 4 Dec 2026).

    venv/bin/python migrations/sql/loan_collection_20261204.py uat [--dry-run]
    venv/bin/python migrations/sql/loan_collection_20261204.py preprod [--dry-run]

Migracja OBOWIĄZKOWA przed wdrożeniem kodu (modele StateBudget i StateLoan mają nowe kolumny). Zmiany idempotentne;
każda instrukcja DDL czeka na blokadę metadanych najwyżej LOCK_WAIT sekund i jest ponawiana (jak geopolitical_status_20261203):
- game_state_loans: start_year, start_period, due_year, due_period (termin spłaty — 4 okresy budżetowe od okresu wypłaty),
  collected DECIMAL(30,2) NOT NULL DEFAULT 0 (przymusowo pobrane części); ograniczenie collected >= 0 AND collected <= amount;
- tabela game_loan_collections (pobrania z budżetu dłużnika według pożyczek i wierzycieli; bez kluczy obcych);
- game_state_budgets: kolumna loan_collection DECIMAL(30,2) NOT NULL DEFAULT 0; ograniczenia: loan_collection >= 0;
  budget_total = opening_reserve + tax_total + rail_income + air_income + status_income - imf_collection - loan_collection - COALESCE(military_upkeep, 0);
- game_state_financial_transactions: dozwolona operacja LOAN_COLLECTION (DEBIT, bez sektora);
- dane: niespłacone pożyczki (status 'accepted') bez terminu dostają termin liczony od BIEŻĄCEGO okresu gry
  (decyzja administratora 4 Dec 2026: pożyczki sprzed zmiany — 4 okresy od wdrożenia). Okres z zegara wiki_simulation_clock.
"""
import sys
from datetime import datetime
from pathlib import Path
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
sys.path.insert(0, str(Path(__file__).resolve().parent))
from production_orders_20261122 import TARGETS, database_url

REPAYMENT_CYCLES = 4

COLLECTIONS_TABLE = """CREATE TABLE game_loan_collections (
    id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    loan_id INT NOT NULL,
    borrower_id INT NOT NULL,
    lender_id INT NOT NULL,
    budget_id BIGINT NOT NULL,
    lender_budget_id BIGINT NULL,
    amount DECIMAL(30,2) NOT NULL,
    game_year INT NOT NULL,
    period SMALLINT NOT NULL,
    game_at DATETIME NOT NULL,
    created_at DATETIME NOT NULL,
    UNIQUE KEY uq_loan_collection_budget (loan_id, budget_id),
    KEY ix_game_loan_collections_loan_id (loan_id),
    KEY ix_game_loan_collections_borrower_id (borrower_id),
    KEY ix_game_loan_collections_lender_id (lender_id),
    KEY ix_game_loan_collections_budget_id (budget_id),
    KEY ix_game_loan_collections_lender_budget_id (lender_budget_id),
    CONSTRAINT ck_loan_collection_amount CHECK (amount > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""

BUDGET_AMOUNTS = ('opening_reserve >= 0 AND tax_total >= 0 AND budget_total >= 0 AND expenditure_total >= 0 '
                  'AND closing_reserve >= 0 AND imf_collection >= 0 AND loan_collection >= 0 AND rail_income >= 0 AND air_income >= 0 '
                  'AND status_income >= 0 AND (military_upkeep IS NULL OR military_upkeep >= 0)')
BUDGET_BALANCE = ('budget_total = opening_reserve + tax_total + rail_income + air_income + status_income - imf_collection - loan_collection '
                  '- COALESCE(military_upkeep, 0) AND budget_total = expenditure_total + closing_reserve')
OPERATION = ("(operation_type IN ('TAX_PIT', 'TAX_CIT', 'TAX_GENERAL', 'RAIL_INCOME', 'AIR_INCOME', 'STATUS_INCOME') AND direction = 'CREDIT' AND category_code IS NULL) "
             "OR (operation_type = 'BUDGET_ALLOCATION' AND direction = 'DEBIT' AND category_code IS NOT NULL AND category_code <> 'reserve') "
             "OR (operation_type IN ('IMF_COLLECTION', 'LOAN_COLLECTION', 'MILITARY_UPKEEP') AND direction = 'DEBIT' AND category_code IS NULL)")


def checks(connection, table):
    return {c['name']: (c.get('sqltext') or '') for c in inspect(connection).get_check_constraints(table)}


def changes(connection):
    result = []
    inspector = inspect(connection)
    loan_columns = {c['name'] for c in inspector.get_columns('game_state_loans')}
    clauses = [f'ADD COLUMN {name} {kind}' for name, kind in (
        ('start_year', 'INT NULL'), ('start_period', 'SMALLINT NULL'), ('due_year', 'INT NULL'), ('due_period', 'SMALLINT NULL'),
        ('collected', 'DECIMAL(30,2) NOT NULL DEFAULT 0')) if name not in loan_columns]
    if 'ck_state_loan_collected' not in checks(connection, 'game_state_loans'):
        clauses.append('ADD CONSTRAINT ck_state_loan_collected CHECK (collected >= 0 AND collected <= amount)')
    if clauses:
        result.append('ALTER TABLE game_state_loans ' + ', '.join(clauses))
    if not inspector.has_table('game_loan_collections'):
        result.append(COLLECTIONS_TABLE)
    columns = {c['name'] for c in inspector.get_columns('game_state_budgets')}
    assert 'status_income' in columns, 'Najpierw wykonaj migrację statusów geopolitycznych (geopolitical_status_20261203).'
    clauses = []
    if 'loan_collection' not in columns:
        clauses.append('ADD COLUMN loan_collection DECIMAL(30,2) NOT NULL DEFAULT 0 AFTER imf_collection')
    budget_checks = checks(connection, 'game_state_budgets')
    if 'loan_collection' not in budget_checks.get('ck_gsb_amounts', ''):
        clauses += ['DROP CHECK ck_gsb_amounts', f'ADD CONSTRAINT ck_gsb_amounts CHECK ({BUDGET_AMOUNTS})']
    if 'loan_collection' not in budget_checks.get('ck_gsb_balance', ''):
        clauses += ['DROP CHECK ck_gsb_balance', f'ADD CONSTRAINT ck_gsb_balance CHECK ({BUDGET_BALANCE})']
    if clauses:
        result.append('ALTER TABLE game_state_budgets ' + ', '.join(clauses))
    if 'LOAN_COLLECTION' not in checks(connection, 'game_state_financial_transactions').get('ck_gsft_operation', ''):
        result.append(f'ALTER TABLE game_state_financial_transactions DROP CHECK ck_gsft_operation, ADD CONSTRAINT ck_gsft_operation CHECK ({OPERATION})')
    return result


def current_period(connection):
    """Bieżący okres gry z zegara symulacji (jak engine.clock): od 1 października 3001 kwartały."""
    row = connection.execute(text('SELECT real_anchor, entenda_anchor, multiplier FROM wiki_simulation_clock WHERE id = 1')).one()
    moment = row.entenda_anchor + (datetime.now() - row.real_anchor) * row.multiplier
    assert moment >= datetime(3001, 10, 1), 'Okresy półroczne — migracja zakłada kwartały.'
    return moment.year, (moment.month - 1) // 3 + 1


def due_from(key):
    year, period = key
    for _ in range(REPAYMENT_CYCLES):
        year, period = (year + 1, 1) if period == 4 else (year, period + 1)
    return year, period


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
        start = current_period(connection)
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
        due = due_from(start)
        if dry_run and pending:
            print(f'{database}: termin niespłaconych pożyczek bez terminu: {due} (start {start}) — --dry-run, bez zmian.')
            return
        updated = connection.execute(text(
            'UPDATE game_state_loans SET start_year = :sy, start_period = :sp, due_year = :dy, due_period = :dp '
            "WHERE status = 'accepted' AND due_year IS NULL"), dict(sy=start[0], sp=start[1], dy=due[0], dp=due[1])).rowcount
        if dry_run:
            connection.rollback()
        else:
            connection.commit()
        print(f'{database}: pożyczki z nowym terminem {due} (start {start}): {updated}{" — --dry-run, wycofane" if dry_run else ""}.')
        print(f'{database}: {"--dry-run, bez zmian" if dry_run else "zmiany zastosowane"}.')


if __name__ == '__main__':
    args = [a for a in sys.argv[1:] if a != '--dry-run']
    if len(args) != 1 or args[0] not in TARGETS:
        raise SystemExit('Użycie: loan_collection_20261204.py uat|preprod [--dry-run]')
    main(args[0], '--dry-run' in sys.argv)
