"""Cena punktu rozwoju zależna od PKB państwa (administrator, 29 Nov 2026).

Cena 1 punktu = PKB państwa × 0,00005, nie mniej niż 20 mln ROI i nie więcej niż 400 mln ROI (zaokrąglona do pełnych ROI).
Obowiązuje przez cały kwartał rozliczeniowy (okres finansowy państwa; bez okresu — kwartał kalendarzowy Entendy):
liczona z PKB na początek kwartału, więc zmiana PKB w trakcie kwartału (aneksja) wpływa na cenę dopiero od następnego.

PKB na początek kwartału: wartość sprzed pierwszej zmiany zapisanej w historii PKB (pkb_state_history) w tym kwartale albo
później; bez takiej zmiany — bieżące PKB (roczne przeliczenie PKB odbywa się 30 grudnia, przed kwartałem 1.).
Wcześniej cena była stała: 150 mln ROI (game.research_service.POINT_PRICE — nadal cena referencyjna granic cen w handlu).
"""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select, inspect

RATE = Decimal('0.00005')
MIN_PRICE = 20_000_000
MAX_PRICE = 400_000_000


def price_for_gdp(gdp):
    value = (Decimal(int(gdp or 0)) * RATE).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    return int(min(MAX_PRICE, max(MIN_PRICE, value)))


def _has(session, table):
    return inspect(session.connection()).has_table(table)


def quarter_bounds(session, country, now):
    """(początek, koniec) kwartału rozliczeniowego obejmującego `now`."""
    from game.finance_models import StateFinancialPeriod
    period = None if not _has(session, StateFinancialPeriod.__tablename__) else session.scalar(select(StateFinancialPeriod).where(
        StateFinancialPeriod.panstwo_id == country, StateFinancialPeriod.starts_at_game <= now,
        StateFinancialPeriod.ends_at_game > now).order_by(StateFinancialPeriod.starts_at_game.desc()).limit(1))
    if period is not None:
        return period.starts_at_game, period.ends_at_game
    month = (now.month - 1) // 3 * 3 + 1
    start = datetime(now.year, month, 1)
    end = datetime(now.year + 1, 1, 1) if month == 10 else datetime(now.year, month + 3, 1)
    return start, end


def gdp_at(session, country, moment):
    """PKB państwa na chwilę `moment` (historia zmian PKB; bez zmian od tej chwili — bieżące PKB)."""
    from models import Panstwo, PKBStateHistory
    later = None if not _has(session, PKBStateHistory.__tablename__) else session.execute(select(PKBStateHistory.old_pkb).where(
        PKBStateHistory.panstwo_id == country, PKBStateHistory.data_entenda >= moment.date(),
        PKBStateHistory.old_pkb.is_not(None)).order_by(PKBStateHistory.data_entenda, PKBStateHistory.id).limit(1)).first()
    if later is not None:
        return int(later[0])
    return int(session.scalar(select(Panstwo.panstwo_PKB).where(Panstwo.PANSTWO_ID == country)) or 0)


def quote(session, country, now=None):
    """{'price', 'gdp', 'from', 'until'} — cena punktu w bieżącym kwartale."""
    from game.finance_service import game_now
    now = now or game_now()
    start, end = quarter_bounds(session, country, now)
    gdp = gdp_at(session, country, start)
    return {'price': price_for_gdp(gdp), 'gdp': gdp, 'from': start, 'until': end}


def point_price(session, country, now=None):
    return quote(session, country, now)['price']
