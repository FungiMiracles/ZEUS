"""Przymusowa spłata pożyczek między państwami (4 Dec 2026).

Zasady (administrator, 4 Dec 2026) — jak zaległy dług w MFW (game.imf):
- termin spłaty: 4 okresy budżetowe od okresu wypłaty (pożyczki udzielone przed zmianą: od okresu wdrożenia — migracja
  loan_collection_20261204); dobrowolna spłata przed terminem działa jak dotąd (game.loans.settle_loan);
- przy zatwierdzeniu budżetu dłużnika za okres terminu (i każdy następny, dopóki dług zostaje) niespłacona część jest
  pobierana PRZED podziałem środków — po zaległości w MFW, razem z nią najwyżej 65% środków budżetu; resztę pobiera
  kolejny budżet; od pożyczki z najwcześniejszym terminem;
- pobrana kwota trafia do rezerwy wierzyciela; ekran zatwierdzania i historia budżetu pokazują ją według wierzycieli;
- dotyczy graczy i państw PAGA2 (wspólna ścieżka zatwierdzania budżetu: finance_service.approve_in_transaction);
- PAGA2 jako wierzyciel: każda pożyczka przymusowo ściągnięta od dłużnika w ostatnich 4 okresach obniża zaufanie
  wierzyciela o 20% (gotowość pożyczenia × 0,8 za każdą — game.paga2.finance.loan_decision).
"""
from decimal import Decimal, ROUND_DOWN
from sqlalchemy import select, func, or_, and_
from models import Panstwo
from game.models import utc_now
from game.budget_transfers import precise
from game.loan_models import StateLoan, LoanCollection

REPAYMENT_CYCLES = 4
COLLECTION_SHARE = Decimal('0.65')   # MFW i pożyczki razem: najwyżej 65% środków budżetu
TRUST_FACTOR = 0.8                   # zaufanie wierzyciela PAGA2: × 0,8 za każdą ściągniętą pożyczkę
TRUST_PERIODS = 4                    # … ściągniętą w ostatnich 4 okresach budżetowych
CENT = Decimal('0.01')
ZERO = Decimal('0.00')
_READY = set()


def ready(session):
    """Czy tabela pobrań istnieje (przed migracją pożyczki i budżety działają jak dotąd)."""
    from sqlalchemy import inspect
    key = id(session.get_bind())
    if key in _READY:
        return True
    if inspect(session.connection()).has_table(LoanCollection.__tablename__):
        if session.get_bind().dialect.name == 'mysql':   # w testach (SQLite) id silnika może się powtórzyć
            _READY.add(key)
        return True
    return False


def due_key(key):
    from game.finance_service import next_period_key
    for _ in range(REPAYMENT_CYCLES):
        key = next_period_key(key)
    return key


def set_terms(loan, moment):
    """Termin spłaty przy udzieleniu pożyczki: 4 okresy budżetowe od bieżącego okresu gry."""
    from game.finance_service import period_key
    start = period_key(moment)
    loan.start_year, loan.start_period = start
    loan.due_year, loan.due_period = due_key(start)


def _due_filter(key):
    year, period = key
    return and_(StateLoan.due_year.is_not(None),
                or_(StateLoan.due_year < year, and_(StateLoan.due_year == year, StateLoan.due_period <= period)))


def due_loans(session, country_id, key, lock=False):
    """Niespłacone pożyczki dłużnika `country_id`, których termin minął przy zatwierdzeniu budżetu okresu `key`."""
    if not ready(session):
        return []
    statement = (select(StateLoan).where(StateLoan.borrower_id == country_id, StateLoan.status == 'accepted', _due_filter(key))
                 .order_by(StateLoan.due_year, StateLoan.due_period, StateLoan.id))
    if lock:
        statement = statement.with_for_update()
    return list(session.scalars(statement))


@precise
def due_amount(session, country_id, key):
    return sum((loan.outstanding for loan in due_loans(session, country_id, key)), ZERO)


def collection_amount(due, available, imf_collection=ZERO):
    """Ile pobrać z budżetu na pożyczki po terminie: zaległość, a razem z pobraniem MFW najwyżej 65% środków budżetu."""
    if due <= 0 or available <= 0:
        return ZERO
    limit = (available * COLLECTION_SHARE).quantize(CENT, rounding=ROUND_DOWN) - imf_collection
    return max(ZERO, min(due, limit))


def _split(loans, amount):
    """[(pożyczka, część)] — kwota rozdzielona od najwcześniejszego terminu."""
    parts, left = [], amount
    for loan in loans:
        if left <= 0:
            break
        part = min(loan.outstanding, left)
        if part > 0:
            parts.append((loan, part))
            left -= part
    if left != 0:
        from game.finance_service import FinanceError
        raise FinanceError('Niezgodność rozliczenia pożyczek po terminie.')
    return parts


def _names(session, ids):
    return dict(session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID.in_(ids))).all()) if ids else {}


def _by_lender(session, rows):
    """[(id wierzyciela, kwota)] → [{'lender_id', 'lender', 'amount'}] zsumowane według wierzycieli, w kolejności pobrania."""
    totals = {}
    for lender_id, amount in rows:
        totals[lender_id] = totals.get(lender_id, ZERO) + amount
    names = _names(session, list(totals))
    return [{'lender_id': lender_id, 'lender': names.get(lender_id, f'#{lender_id}'), 'amount': amount} for lender_id, amount in totals.items()]


@precise
def preview(session, country_id, key, amount):
    """Podział kwoty pobieranej z budżetu na wierzycieli — do ekranu zatwierdzania (bez zapisu)."""
    if amount <= 0:
        return []
    return _by_lender(session, [(loan.lender_id, part) for loan, part in _split(due_loans(session, country_id, key), amount)])


def budget_details(session, budget_id):
    """Pobrania z zatwierdzonego budżetu według wierzycieli — do historii budżetów."""
    if not ready(session):
        return []
    rows = session.execute(select(LoanCollection.lender_id, LoanCollection.amount).where(LoanCollection.budget_id == budget_id)
                           .order_by(LoanCollection.id)).all()
    return _by_lender(session, rows)


def _notify(session, country_id, text):
    from game.loans import notify
    notify(session, country_id, text)


@precise
def record(session, country_id, budget, amount, now):
    """Rozdziela pobraną z budżetu kwotę na pożyczki po terminie, przekazuje ją do rezerw wierzycieli i zapisuje pobrania."""
    if amount <= 0:
        return []
    from game.trade_service import account_for
    from game.finance_service import money, period_label
    key = (budget.game_year, budget.period)
    parts = _split(due_loans(session, country_id, key, lock=True), amount)
    names = _names(session, {country_id} | {loan.lender_id for loan, _ in parts})
    for loan, part in parts:
        loan.collected = money(loan.collected + part)
        if loan.outstanding == 0:
            loan.status, loan.resolved_at = 'repaid', utc_now()
        lender = account_for(session, loan.lender_id)
        lender.reserve_balance = money(lender.reserve_balance + part)
        lender.updated_at = utc_now()
        session.add(LoanCollection(loan_id=loan.id, borrower_id=country_id, lender_id=loan.lender_id, budget_id=budget.id,
                                   lender_budget_id=lender.last_budget_id, amount=part, game_year=key[0], period=key[1], game_at=now))
        left = loan.outstanding
        tail = ' — pożyczka spłacona.' if left == 0 else f'. Pozostało do pobrania z kolejnego budżetu: {left} ROI.'
        _notify(session, country_id, f'#{loan.id}: przy zatwierdzeniu budżetu za {period_label(*key)} minął termin spłaty — '
                                     f'pobrano {part} ROI na rzecz wierzyciela {names.get(loan.lender_id)}{tail}')
        _notify(session, loan.lender_id, f'#{loan.id}: {names.get(country_id)} nie spłacił pożyczki w terminie — z jego budżetu '
                                         f'za {period_label(*key)} pobrano {part} ROI do naszej rezerwy{tail}')
    session.flush()
    return parts


def reserve_delta(session, country_id, budget_id):
    """Kwoty pobrane od dłużników do rezerwy wierzyciela `country_id` w czasie jego budżetu `budget_id` (None = przed pierwszym)."""
    if not ready(session):
        return ZERO
    condition = LoanCollection.lender_budget_id.is_(None) if budget_id is None else LoanCollection.lender_budget_id == budget_id
    return session.scalar(select(func.coalesce(func.sum(LoanCollection.amount), 0)).where(
        LoanCollection.lender_id == country_id, condition)) or ZERO


def periods_back(key, count):
    """Okres `count` okresów budżetowych przed `key` (kwartały; półrocza sprzed 1 października 3001 traktowane jak kwartały)."""
    year, period = key
    for _ in range(count):
        year, period = (year - 1, 4) if period == 1 else (year, period - 1)
    return year, period


def forced_counts(session, lender_id, key):
    """{dłużnik: liczba pożyczek przymusowo ściągniętych na rzecz `lender_id` w ostatnich 4 okresach (z bieżącym)}."""
    if not ready(session):
        return {}
    year, period = periods_back(key, TRUST_PERIODS - 1)
    rows = session.execute(select(LoanCollection.borrower_id, func.count(func.distinct(LoanCollection.loan_id))).where(
        LoanCollection.lender_id == lender_id,
        or_(LoanCollection.game_year > year, and_(LoanCollection.game_year == year, LoanCollection.period >= period)))
        .group_by(LoanCollection.borrower_id)).all()
    return {borrower: int(count) for borrower, count in rows}


def trust_factor(count):
    return TRUST_FACTOR ** max(0, int(count or 0))
