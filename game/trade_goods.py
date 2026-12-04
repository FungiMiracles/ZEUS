"""Trade cargo uses the same ammunition stock as factories and missile defense."""
from sqlalchemy import select
from game.finance_service import FinanceError
from game.commerce_models import TradeOffer
from game.industry_catalog import GOODS,ARMY_GOODS

AMMUNITION='interceptor_ammunition'
AMMUNITION_LABEL='Amunicja przeciwrakietowa'
from game.trade_tech import NUCLEAR,NUCLEAR_LABEL


def label(code):
    """Nazwa towaru handlu (surowiec, wyrób, amunicja, broń nuklearna)."""
    from services.natural_resources import RESOURCES
    return dict(RESOURCES).get(code) or (GOODS.get(code) or (None,))[0] or {AMMUNITION:AMMUNITION_LABEL,NUCLEAR:NUCLEAR_LABEL}.get(code,code)


def change_goods(session,country_id,code,delta):
    if code==AMMUNITION:
        from game.research_service import account_for
        account=account_for(session,country_id)
        value=account.ammunition+delta
        if value<0:raise FinanceError('Brak dostatecznej ilości amunicji przeciwrakietowej w magazynie.')
        if value>9223372036854775807:raise FinanceError('Magazyn amunicji jest pełny.')
        account.ammunition=value
    elif code in ARMY_GOODS:
        from game.governance import army_for_country
        from game.military_service import active_counts
        from game.military_models import MilitaryBase
        from models import Wojsko
        row=army_for_country(session,country_id,lock=True)
        if row is None:
            row=Wojsko(panstwo_id=country_id);session.add(row)
        field=ARMY_GOODS[code];value=(getattr(row,field) or 0)+delta
        active=active_counts(list(session.scalars(select(MilitaryBase).where(MilitaryBase.panstwo_id==country_id))),session,country_id)
        if value<active.get(field,0):raise FinanceError('Nie można sprzedać uzbrojenia rozmieszczonego w bazach lub używanego w misji.')
        if value>2147483647:raise FinanceError('Przekroczony limit zasobów wojskowych.')
        setattr(row,field,value)
    elif code==NUCLEAR:
        # 4 Dec 2026 (WYM0042): sprzedać można tylko rakiety w magazynie — głowice w silosach są rozmieszczone
        from game.nuclear import total,loaded,change_total
        if delta<0 and total(session,country_id)-loaded(session,country_id)+delta<0:
            raise FinanceError('Brak dostatecznej liczby rakiet z głowicą nuklearną w magazynie (głowic w silosach nie można sprzedać).')
        change_total(session,country_id,delta)
    else:
        from game.mining_service import stock
        item=stock(session,country_id,code)
        if item.quantity+delta<0:raise FinanceError('Brak dostatecznej ilości surowca w magazynie. Złóż w ziemi i ładunków w drodze nie można sprzedawać.')
        item.quantity+=delta


def trade_warehouse(session,country_id):
    from game.mining_service import warehouse
    from game.research_models import ResearchAccount
    result=warehouse(session,country_id)
    account=session.get(ResearchAccount,country_id)
    available=account.ammunition if account else 0
    reserved=sum(cargo.get(AMMUNITION,0) for cargo in session.scalars(select(TradeOffer.cargo).where(TradeOffer.panstwo_id==country_id,TradeOffer.status=='open')))
    result[AMMUNITION]={'available':available,'reserved':reserved,'total':available+reserved}
    from game.governance import army_for_country
    from game.military_service import active_counts
    from game.military_models import MilitaryBase
    from game.commerce_models import ResourceStock
    army=army_for_country(session,country_id)
    active=active_counts(list(session.scalars(select(MilitaryBase).where(MilitaryBase.panstwo_id==country_id))),session,country_id)
    for code in GOODS:
        reserved=sum(cargo.get(code,0) for cargo in session.scalars(select(TradeOffer.cargo).where(TradeOffer.panstwo_id==country_id,TradeOffer.status=='open')))
        if code in ARMY_GOODS:
            field=ARMY_GOODS[code];available=max(0,(getattr(army,field) or 0)-active.get(field,0)) if army else 0
        else:
            row=session.get(ResourceStock,(country_id,code));available=int(row.quantity) if row else 0
        result[code]={'available':available,'reserved':reserved,'total':available+reserved}
    # 4 Dec 2026 (WYM0042): rakiety z głowicą nuklearną — w magazynie (bez głowic w silosach)
    from game.nuclear import total,loaded
    reserved=sum(cargo.get(NUCLEAR,0) for cargo in session.scalars(select(TradeOffer.cargo).where(TradeOffer.panstwo_id==country_id,TradeOffer.status=='open')))
    available=max(0,total(session,country_id)-loaded(session,country_id))
    result[NUCLEAR]={'available':available,'reserved':reserved,'total':available+reserved}
    return result
