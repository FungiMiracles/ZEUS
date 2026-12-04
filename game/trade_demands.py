"""Zapotrzebowania handlowe (4 Dec 2026, ZEUS-GAME-0005 / WYM0038–WYM0040).

- WYM0038: państwo zgłasza zapotrzebowanie na jeden towar (tylko taki, który może kupić — game.trade_tech) i ilość;
  zapotrzebowanie widzą wszystkie państwa na liście ofert (przed ofertami sprzedaży); bez pełnej realizacji zamyka się
  po 30 dniach Entendy (DEMAND_LIFETIME_DAYS).
- WYM0039: inne państwo składa ofertę (ilość ≤ pozostała, cena całego pakietu w granicach cen gry). Towar trafia do
  depozytu jak przy ofercie sprzedaży (TradeOffer z demand_id — poza rynkiem ogólnym, bez 14-dniowego wygasania).
  Zgłaszający dostaje powiadomienie; przyjęcie = zakup tej oferty istniejącą ścieżką (wybór drogi dostawy, opłaty,
  dostawa — trade_service.buy_offer); odrzucenie zwraca towar oferującemu i powiadamia go, zapotrzebowanie bez zmian.
  Częściowa realizacja zmniejsza zapotrzebowanie, pełna je zamyka (pozostałe oferty wracają do oferujących).
  Sankcje gospodarcze obowiązują obie strony; oferujący może wycofać ofertę (trade_service.cancel_offer).
"""
from datetime import timedelta
from decimal import Decimal
from sqlalchemy import select, func
from sqlalchemy.orm import Session
from extensions import db
from models import Panstwo
from game.finance_service import FinanceError, FinanceConflict, _country_for_user, game_now, money, utc_now
from game.mining_service import request_key
from game.commerce_models import TradeDemand, TradeOffer
from game.trade_goods import AMMUNITION, change_goods, label

DEMAND_LIFETIME_DAYS = 30
MAX_OPEN_DEMANDS = 10          # otwarte zapotrzebowania jednego państwa
MAX_QUANTITY = 10 ** 12
PREFIX = 'Zapotrzebowanie #'   # początek powiadomień — kliknięcie otwiera ekran handlu z oknem zapotrzebowania (game.forum)


def expires_at(demand):
    return demand.created_game_at + timedelta(days=DEMAND_LIFETIME_DAYS)


def roi(value):
    return format(Decimal(value), ',.2f').replace(',', ' ').replace('.', ',') + ' ROI'


def _name(session, country_id):
    return session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID == country_id)) or f'#{country_id}'


def notify(session, country_id, text):
    from game.paga_ai_actor import country_user_id
    from game.forum_models import GameNotification
    user = country_user_id(session, country_id)
    if user is not None:
        session.add(GameNotification(user_id=user, notification_type='SYSTEM', system_text=text[:1000], created_at=utc_now()))


def _quantity(value, name='Ilość'):
    from game.military_service import natural
    quantity = natural(value, name, 1)
    if quantity > MAX_QUANTITY:
        raise FinanceError(f'{name}: zbyt duża wartość.')
    return quantity


def _code(value):
    from game.trade_service import CODES
    if not isinstance(value, str) or value not in CODES:
        raise FinanceError('Wybierz towar.')
    return value


def _offer_quantity(offer):
    return sum(int(q) for q in (offer.cargo or {}).values())


def _settle(session, country_id, code):
    if code == AMMUNITION:
        from game.research_service import settle_production
        settle_production(session, country_id, game_now())


# ───────────────────────────── zapotrzebowanie ─────────────────────────────

def create_demand(user_id, data):
    key = request_key(data.get('request_id'))
    code = _code(data.get('code'))
    quantity = _quantity(data.get('quantity'))
    with Session(db.engine) as session, session.begin():
        country = _country_for_user(session, user_id, lock=True)
        country_id = country.PANSTWO_ID
        existing = session.scalar(select(TradeDemand).where(TradeDemand.panstwo_id == country_id, TradeDemand.request_id == key))
        if existing:
            if (existing.code, existing.quantity) != (code, quantity):
                raise FinanceConflict('Identyfikator żądania został już wykorzystany.')
            return existing.id
        from game.trade_tech import purchase_problem   # WYM0038 b.i: tylko towary dostępne dzięki technologiom
        problem = purchase_problem(session, country_id, {code: quantity})
        if problem:
            raise FinanceError(problem.replace('nie może go kupić', 'nie może zgłosić na niego zapotrzebowania'))
        expire_demands(session)
        count = session.scalar(select(func.count(TradeDemand.id)).where(TradeDemand.panstwo_id == country_id, TradeDemand.status == 'open'))
        if count >= MAX_OPEN_DEMANDS:
            raise FinanceError(f'Państwo może mieć najwyżej {MAX_OPEN_DEMANDS} otwartych zapotrzebowań.')
        from game.trade_routes import trade_route_problem   # 4 Dec 2026: bez żadnej drogi dostawy nie ma handlu
        problem = trade_route_problem(session, country_id)
        if problem:
            raise FinanceError(problem)
        now = game_now()
        demand = TradeDemand(panstwo_id=country_id, user_id=user_id, code=code, quantity=quantity, remaining=quantity, status='open',
                             request_id=key, created_game_at=now, created_at=utc_now())
        session.add(demand)
        session.flush()
        return demand.id


def _own_demand(session, country_id, demand_id, lock=True):
    from game.military_service import natural
    statement = select(TradeDemand).where(TradeDemand.id == natural(demand_id, 'Zapotrzebowanie', 1))
    demand = session.scalar(statement.with_for_update() if lock else statement)
    if demand is None or demand.panstwo_id != country_id:
        raise FinanceError('Zapotrzebowanie nie należy do państwa.')
    return demand


def cancel_demand(user_id, data):
    with Session(db.engine) as session, session.begin():
        country = _country_for_user(session, user_id, lock=True)
        demand = _own_demand(session, country.PANSTWO_ID, data.get('demand_id'))
        if demand.status != 'open':
            return demand.id
        close(session, demand, 'cancelled', game_now(), 'zgłaszający wycofał zapotrzebowanie')
        return demand.id


def close(session, demand, status, now, reason):
    """Zamyka zapotrzebowanie; otwarte oferty na nie wracają do magazynów oferujących (z powiadomieniem)."""
    demand.status, demand.closed_game_at = status, now
    requester = _name(session, demand.panstwo_id)
    for offer in session.scalars(select(TradeOffer).where(TradeOffer.demand_id == demand.id, TradeOffer.status == 'open')
                                 .order_by(TradeOffer.id).with_for_update()):
        for code, quantity in sorted(offer.cargo.items()):
            _settle(session, offer.panstwo_id, code)
            change_goods(session, offer.panstwo_id, code, quantity)
        offer.status = 'cancelled'
        notify(session, offer.panstwo_id, f'{PREFIX}{demand.id} ({requester}, {label(demand.code)}) zostało zamknięte — {reason}. '
                                          f'Twoja oferta #{offer.id} wygasła, towar wrócił do magazynu.')
    session.flush()


def expire_demands(session, now=None):
    """WYM0038 e: zapotrzebowania bez pełnej realizacji zamykają się po 30 dniach Entendy. Zwraca liczbę zamkniętych."""
    moment = now or game_now()
    limit = moment - timedelta(days=DEMAND_LIFETIME_DAYS)
    rows = list(session.scalars(select(TradeDemand).where(TradeDemand.status == 'open', TradeDemand.created_game_at <= limit)
                                .order_by(TradeDemand.id).with_for_update()))
    for demand in rows:
        close(session, demand, 'expired', moment, f'minęło {DEMAND_LIFETIME_DAYS} dni Entendy')
        done = demand.quantity - demand.remaining
        notify(session, demand.panstwo_id, f'{PREFIX}{demand.id} ({demand.quantity} {label(demand.code)}) wygasło po {DEMAND_LIFETIME_DAYS} dniach Entendy'
                                           + (f' — zrealizowano {done} z {demand.quantity}.' if done else ' bez realizacji.'))
    if rows:
        session.flush()
    return len(rows)


# ───────────────────────────── oferty na zapotrzebowanie ─────────────────────────────

def response_problem(session, demand, seller_id, net=None):
    """Powód, dla którego `seller_id` nie może złożyć oferty na zapotrzebowanie (None — może). WYM0039 c, WYM0042.
    4 Dec 2026: także brak drogi dostawy z magazynu oferującego do magazynu zgłaszającego (game.trade_routes.can_deliver)."""
    from game.governance import controller_id
    if controller_id(session, seller_id) == controller_id(session, demand.panstwo_id):
        return 'To zapotrzebowanie Twojego państwa.'
    cargo = {demand.code: 1}
    from game.sanctions import blocking
    sanction = blocking(session, seller_id, demand.panstwo_id, cargo)
    if sanction is not None:
        imposer = _name(session, sanction.imposer_id)
        return f'Nie możesz złożyć oferty — sankcje gospodarcze ({imposer}) obejmują ten towar w handlu między tymi państwami.'
    if demand.code == AMMUNITION:
        from game.trade_diplomacy import ammunition_allowed
        if not ammunition_allowed(session, seller_id, demand.panstwo_id):
            return 'Relacje lub stan dyplomatyczny państw nie pozwalają na handel amunicją przeciwrakietową.'
    from game.trade_tech import sale_problem
    problem = sale_problem(session, seller_id, cargo)
    if problem:
        return problem
    from game.trade_routes import can_deliver
    if not can_deliver(session, seller_id, demand.panstwo_id, cargo, net=net):
        return (f'Brak drogi dostawy do magazynu państwa {_name(session, demand.panstwo_id)} (kolej, port, lotnisko) — '
                'nie możesz złożyć oferty na to zapotrzebowanie.')
    return None


def respond(user_id, data):
    """WYM0039 a: oferta na zapotrzebowanie — ilość i cena całego pakietu (granice cen jak w ofertach sprzedaży)."""
    from game import trade_prices
    from game.military_service import natural
    key = request_key(data.get('request_id'))
    demand_id = natural(data.get('demand_id'), 'Zapotrzebowanie', 1)
    quantity = _quantity(data.get('quantity'))
    price = money(data.get('price'))
    if price <= 0:
        raise FinanceError('Łączna cena oferty musi być dodatnia.')
    with Session(db.engine) as session, session.begin():
        country = _country_for_user(session, user_id, lock=True)
        seller_id = country.PANSTWO_ID
        existing = session.scalar(select(TradeOffer).where(TradeOffer.panstwo_id == seller_id, TradeOffer.request_id == key))
        if existing:
            if existing.demand_id != demand_id:
                raise FinanceConflict('Identyfikator żądania został już wykorzystany.')
            return existing.id
        demand = session.scalar(select(TradeDemand).where(TradeDemand.id == demand_id).with_for_update())
        if demand is None or demand.status != 'open' or expires_at(demand) <= game_now():
            raise FinanceError('Zapotrzebowanie jest już zamknięte.')
        problem = response_problem(session, demand, seller_id)
        if problem:
            raise FinanceError(problem)
        if quantity > demand.remaining:
            raise FinanceError(f'Ilość przekracza pozostałe zapotrzebowanie ({demand.remaining}).')
        problem = trade_prices.check_price(demand.code, quantity, price)
        if problem:
            raise FinanceError(problem)
        if session.scalar(select(TradeOffer.id).where(TradeOffer.demand_id == demand.id, TradeOffer.panstwo_id == seller_id, TradeOffer.status == 'open')):
            raise FinanceError('Twoja oferta na to zapotrzebowanie czeka już na decyzję. Wycofaj ją, aby złożyć nową.')
        from game.warehouse import warehouse_city
        origin = warehouse_city(session, seller_id)
        if origin is None:
            raise FinanceError('Państwo nie ma na mapie miasta, w którym mógłby znajdować się magazyn.')
        from game.research_service import settle_production
        settle_production(session, seller_id, game_now())
        change_goods(session, seller_id, demand.code, -quantity)
        offer = TradeOffer(panstwo_id=seller_id, user_id=user_id, cargo={demand.code: quantity}, price=price, excluded=[], port_id=origin,
                           port_country_id=seller_id, departure_rate=Decimal(0), request_id=key, status='open', created_game_at=game_now(),
                           transport='sea', demand_id=demand.id)
        session.add(offer)
        session.flush()
        notify(session, demand.panstwo_id, f'{PREFIX}{demand.id}: {_name(session, seller_id)} składa ofertę #{offer.id} — {quantity} {label(demand.code)} '
                                           f'za {roi(price)}. Kliknij, aby przyjąć albo odrzucić ofertę.')
        return offer.id


def _own_response(session, country_id, offer_id):
    from game.military_service import natural
    offer = session.scalar(select(TradeOffer).where(TradeOffer.id == natural(offer_id, 'Oferta', 1)).with_for_update())
    if offer is None or offer.demand_id is None:
        raise FinanceError('To nie jest oferta na zapotrzebowanie.')
    demand = session.scalar(select(TradeDemand).where(TradeDemand.id == offer.demand_id).with_for_update())
    if demand is None or demand.panstwo_id != country_id:
        raise FinanceError('Oferta dotyczy zapotrzebowania innego państwa.')
    return offer, demand


def reject_response(user_id, data):
    """WYM0039 b.i.i: odrzucenie — towar wraca do oferującego, oferujący dostaje powiadomienie, zapotrzebowanie bez zmian."""
    with Session(db.engine) as session, session.begin():
        country = _country_for_user(session, user_id, lock=True)
        offer, demand = _own_response(session, country.PANSTWO_ID, data.get('offer_id'))
        if offer.status == 'cancelled':
            return offer.id
        if offer.status != 'open':
            raise FinanceConflict('Oferta została już przyjęta.')
        for code, quantity in sorted(offer.cargo.items()):
            _settle(session, offer.panstwo_id, code)
            change_goods(session, offer.panstwo_id, code, quantity)
        offer.status = 'cancelled'
        notify(session, offer.panstwo_id, f'{PREFIX}{demand.id}: {_name(session, demand.panstwo_id)} odrzucił/a Twoją ofertę #{offer.id} '
                                          f'({_offer_quantity(offer)} {label(demand.code)} za {roi(offer.price)}). Towar wrócił do magazynu.')
        return offer.id


def response_withdrawn(session, offer):
    """WYM0039 e: oferujący wycofał ofertę (trade_service.cancel_offer) — powiadomienie zgłaszającego."""
    demand = session.get(TradeDemand, offer.demand_id)
    if demand is not None:
        notify(session, demand.panstwo_id, f'{PREFIX}{demand.id}: {_name(session, offer.panstwo_id)} wycofał/a ofertę #{offer.id}.')


def buyer_problem(session, offer, buyer_id, lock=False):
    """Przy zakupie: oferta na zapotrzebowanie jest dostępna tylko dla zgłaszającego, gdy zapotrzebowanie jest otwarte."""
    if offer.demand_id is None:
        return None
    statement = select(TradeDemand).where(TradeDemand.id == offer.demand_id)
    demand = session.scalar(statement.with_for_update() if lock else statement)
    if demand is None or demand.panstwo_id != buyer_id:
        return 'Oferta złożona na zapotrzebowanie innego państwa.'
    if demand.status != 'open':
        return 'Zapotrzebowanie jest już zamknięte.'
    if _offer_quantity(offer) > demand.remaining:
        return f'Oferta przekracza pozostałe zapotrzebowanie ({demand.remaining}). Odrzuć ją albo poczekaj na nową ofertę.'
    return None


def response_sold(session, offer, buyer_id):
    """WYM0039 b.i.ii.i: przyjęta oferta zmniejsza zapotrzebowanie; pełna realizacja je zamyka."""
    demand = session.scalar(select(TradeDemand).where(TradeDemand.id == offer.demand_id).with_for_update())
    demand.remaining = max(0, demand.remaining - _offer_quantity(offer))
    if demand.remaining == 0:
        close(session, demand, 'fulfilled', game_now(), 'zapotrzebowanie zostało w pełni zrealizowane')
    session.flush()


# ───────────────────────────── stan ekranu handlu ─────────────────────────────

def state(session, country_id, names, flag):
    """Otwarte zapotrzebowania dla ekranu handlu (WYM0038 d, WYM0039 d–e)."""
    demands = list(session.scalars(select(TradeDemand).where(TradeDemand.status == 'open').order_by(TradeDemand.id.desc())))
    if not demands:
        return []
    responses = {}
    for offer in session.scalars(select(TradeOffer).where(TradeOffer.demand_id.in_([d.id for d in demands]), TradeOffer.status == 'open')
                                 .order_by(TradeOffer.id)):
        responses.setdefault(offer.demand_id, []).append(offer)
    stamp = lambda value: value.isoformat() + 'Z' if value else None
    from game.trade_routes import RailNetwork
    net = RailNetwork(session)   # 4 Dec 2026: jedna sieć kolejowa dla sprawdzenia dróg dostawy wszystkich zapotrzebowań
    result = []
    for demand in demands:
        own = demand.panstwo_id == country_id
        item = {'id': demand.id, 'countryId': demand.panstwo_id, 'country': names.get(demand.panstwo_id, ''), 'flag': flag(demand.panstwo_id),
                'code': demand.code, 'quantity': demand.quantity, 'remaining': demand.remaining, 'own': own,
                'createdAt': stamp(demand.created_game_at), 'expiresAt': stamp(expires_at(demand))}
        offers = responses.get(demand.id, [])
        if own:
            item['responses'] = [{'id': o.id, 'sellerId': o.panstwo_id, 'seller': names.get(o.panstwo_id, ''), 'flag': flag(o.panstwo_id),
                                  'cargo': o.cargo, 'quantity': _offer_quantity(o), 'price': str(o.price),
                                  'problem': (f'Oferta przekracza pozostałe zapotrzebowanie ({demand.remaining}).'
                                              if _offer_quantity(o) > demand.remaining else None)} for o in offers]
        else:
            mine = next((o for o in offers if o.panstwo_id == country_id), None)
            item['myResponse'] = {'id': mine.id, 'quantity': _offer_quantity(mine), 'price': str(mine.price)} if mine else None
            item['problem'] = response_problem(session, demand, country_id, net)
        result.append(item)
    return result
