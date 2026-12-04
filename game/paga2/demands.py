"""PAGA2 — zapotrzebowania handlowe (4 Dec 2026, ZEUS-GAME-0005 / WYM0040).

a) Państwo PAGA2 zgłasza zapotrzebowania i odpowiada na zapotrzebowania innych państw.
b) Zgłoszenie: towar potrzebny fabrykom i elektrowniom (zużycie ponad zapas) albo krokom aktywnych planów strategicznych
   (zakup surowca bez własnych złóż), gdy rynek nie ma odpowiedniej oferty; ilość ograniczona budżetem (rezerwą): koszt liczony
   co najmniej po cenie minimalnej gry, rezerwa pomniejszona o własne otwarte zapotrzebowania.
   Tylko towary, które państwo może kupić (technologie — game.trade_tech; ekran: 'acquirable').
c) Odpowiedź: sprzedaż towaru, którego państwo nie potrzebuje (nadwyżka ponad zapas operacyjny), albo — gdy plany
   strategiczne potrzebują pieniędzy (koszt otwartych kroków przekracza rezerwę) — także części zapasu towarów niepotrzebnych
   planom. Uzbrojenie jak w ofertach sprzedaży: najwyżej 5% i tylko państwo mało zmilitaryzowane w pokoju.
   Oferty otrzymane na własne zapotrzebowanie: przyjęcie (zakup z drogą dostawy 'auto'), gdy cena z zapasem na dostawę
   mieści się w wartości towaru z tolerancją i w rezerwie; w przeciwnym razie odrzucenie.
"""
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import select
from sqlalchemy.orm import Session
from extensions import db
from game.paga2.scoring import Option
from game.paga2 import pricing

MAX_OWN_DEMANDS = 3
MAX_RESPONSES = 2
DELIVERY_MARGIN = 1.12        # cena + opłaty dostawy, MFW i cła (jak trade.buy_options)
BUDGET_SHARE = .5             # zapotrzebowanie najwyżej za połowę rezerwy
MILITARY = ('tanks', 'fighters', 'armored', 'drones', 'warships', 'submarines', 'carriers', 'launchers', pricing.AMMUNITION)


def _label(code):
    from game.trade_goods import label
    return label(code).lower()


def military(code):
    return code.endswith('_missiles') or code in MILITARY


def needs(ctx):
    """{towar: brakująca ilość} — zużycie fabryk i elektrowni ponad zapas oraz zakupy planów strategicznych."""
    from game.paga2.planner import _holdings
    from game.paga2.trade import planned_acquisitions
    h = _holdings(ctx)
    need = {code: max(0, amount - h.stock.get(code, 0)) for code, amount in pricing.consumption(h).items()}
    planned = planned_acquisitions(ctx)
    for resource in planned:
        need[resource] = max(need.get(resource, 0), 10)
    from game.paga2.planner import planned_quantities   # 4 Dec 2026: ilość z etapu planu (np. materiały portu lotniczego)
    for resource, quantity in planned_quantities(ctx).items():
        need[resource] = max(need.get(resource, 0), quantity)
    return {k: v for k, v in need.items() if v > 0}, planned


def plan_money_gap(ctx, reserve):
    """Koszt otwartych kroków aktywnych planów ponad rezerwę (0 — plany nie potrzebują pieniędzy z handlu)."""
    from game.paga2.models import Paga2Plan, table_ready
    total = 0.0
    try:
        with Session(db.engine) as session:
            if table_ready(session, Paga2Plan):
                for row in session.scalars(select(Paga2Plan).where(Paga2Plan.country_id == ctx.country_id, Paga2Plan.status == 'ACTIVE')):
                    total += sum(float(s.get('cost') or 0) for s in row.steps or [] if s.get('status') in ('ready', 'blocked'))
    except Exception:
        return 0.0
    return max(0.0, total - reserve)


def demand_unit_cost(code, factors):
    """Szacowany koszt 1 jednostki z dostawą — co najmniej cena minimalna gry (4 Dec 2026: wycena PAGA2 przy niskim
    mnożniku rynku spadała poniżej minimum, więc zgłaszana ilość mogła przekraczać środki nawet po najniższej cenie)."""
    from game.trade_prices import unit_limits
    limits = unit_limits(code)
    return max(pricing.reference(code, factors), float(limits[0]) if limits else 0.0) * DELIVERY_MARGIN


def demand_options(ctx, screen, factors, need, planned):
    demands = screen.get('demands') or []
    own = [d for d in demands if d.get('own')]
    if len(own) >= MAX_OWN_DEMANDS:
        return []
    listed = {d['code'] for d in own}
    offered = {code for offer in screen.get('offers') or [] if not offer.get('own') and offer.get('usable', True) for code in (offer.get('cargo') or {})}
    lacking = screen.get('acquirable') or {}
    # 4 Dec 2026: rezerwa pomniejszona o koszt (co najmniej po cenie minimalnej) pozostałych ilości własnych otwartych zapotrzebowań
    committed = sum(demand_unit_cost(d['code'], factors) * int(d.get('remaining') or 0) for d in own)
    reserve = max(0.0, float(screen.get('reserve') or 0) - committed)
    best = None
    for code, quantity in need.items():
        if code in listed or code in offered or lacking.get(code, '') is not None:
            continue   # już zgłoszone, rynek ma ofertę (trade.buy_options) albo brak technologii / nieznany towar
        unit = demand_unit_cost(code, factors)
        if unit <= 0:
            continue
        quantity = min(int(quantity), int(reserve * BUDGET_SHARE // unit))
        if quantity < 1:
            continue
        weight = (2.0 if code in planned else 1.0) * unit * quantity
        if best is None or weight > best[0]:
            best = (weight, code, quantity, unit * quantity)
    if best is None:
        return []
    _, code, quantity, cost = best
    reason = 'krok aktywnego planu strategicznego' if code in planned else 'zużycie fabryk i elektrowni ponad zapas'
    return [Option(key=f'trade:demand:{code}', domain='trade', action='TRADE_DEMAND', label=f'Zapotrzebowanie: {quantity} {_label(code)}',
                   effects={'production': 1.0, 'trade': .5}, traits={'trade_propensity': .8, 'isolationism': -.4},
                   base=3.5 + (2.0 if code in planned else 0),
                   notes=[f'Brak oferty na rynku; powód: {reason}. Szacowany koszt z dostawą {cost / 1e9:.2f} MLD (co najmniej po cenie minimalnej; najwyżej {int(BUDGET_SHARE * 100)}% wolnej rezerwy).'],
                   payload={'action': 'demand', 'code': code, 'quantity': quantity, 'group': 'trade:demand'})]


def respond_options(ctx, screen, factors, need, planned):
    from game.paga2.planner import _holdings
    from game.paga2.trade import unfriendly
    from game.trade_prices import clamp
    t = ctx.traits
    warehouse = screen.get('warehouse') or {}
    reserve = float(screen.get('reserve') or 0)
    keep = pricing.consumption(_holdings(ctx), days=60 + int(60 * t.get('isolationism', 50) / 100))
    gap = plan_money_gap(ctx, reserve)
    peaceful = ctx.situation.get('level') == 'peace' and t.get('militarism', 50) < 20 and 'defensive_army' not in ctx.priorities[:3]
    avoid = unfriendly(ctx)
    from game.paga2.planner import plan_reservations
    reserved = plan_reservations(ctx)
    options = []
    for demand in screen.get('demands') or []:
        if demand.get('own') or demand.get('myResponse') or demand.get('problem') or demand.get('countryId') in avoid:
            continue
        code = demand['code']
        # 4 Dec 2026: bez ilości potrzebnej do realizacji aktywnych planów (game.paga2.planner.plan_reservations)
        available = int((warehouse.get(code) or {}).get('available') or 0) - reserved.get(code, 0)
        if available <= 0 or code in planned:
            continue
        if military(code):
            if not peaceful or (code == 'nuclear_missiles' and not screen.get('hegemon')):
                continue
            sellable, why = int(available * .05), 'uzbrojenie — najwyżej 5% (pokój, niska militaryzacja)'
        elif code not in need:
            sellable, why = available - keep.get(code, 0), 'towar niepotrzebny — nadwyżka ponad zapas operacyjny'
            if gap > 0:
                sellable, why = max(sellable, int(available * .3)), f'plany strategiczne potrzebują {gap / 1e9:.2f} MLD ponad rezerwę'
        else:
            continue   # towar potrzebny własnym fabrykom i elektrowniom
        quantity = min(int(demand.get('remaining') or 0), sellable)
        if quantity < 1:
            continue
        value = pricing.cargo_value({code: quantity}, factors)
        markup = (1.0 if gap > 0 else 1.05) + .25 * (100 - t.get('trade_propensity', 50)) / 100 + .15 * t.get('ambition', 50) / 100
        price = clamp(code, quantity, Decimal(str(value * markup))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        options.append(Option(key=f'trade:demand-offer:{demand["id"]}', domain='trade', action='TRADE_DEMAND_OFFER',
                              label=f'Oferta na zapotrzebowanie #{demand["id"]} ({demand.get("country")}): {quantity} {_label(code)}',
                              target=demand.get('countryId'), stance='friendly',
                              effects={'trade': 1.0, 'financial_stability': .5 if gap > 0 else .3}, traits={'trade_propensity': 1.0, 'isolationism': -.5},
                              base=3.0 + (1.5 if gap > 0 else 0),
                              notes=[f'Powód: {why}; cena {float(price) / 1e9:.2f} MLD (wartość {value / 1e9:.2f} MLD × {markup:.2f}, w granicach cen gry).'],
                              payload={'action': 'demand_offer', 'demand_id': demand['id'], 'quantity': quantity, 'price': str(price),
                                       'group': f'trade:demand-offer:{demand["id"]}'}))
    return sorted(options, key=lambda o: -o.base)[:MAX_RESPONSES]


def decision_options(ctx, screen, factors, need, planned):
    """Oferty otrzymane na własne zapotrzebowania — przyjęcie najlepszej opłacalnej, odrzucenie nieopłacalnych."""
    from game.paga2.trade import deliverable
    t = ctx.traits
    reserve = float(screen.get('reserve') or 0)
    options = []
    for demand in screen.get('demands') or []:
        if not demand.get('own'):
            continue
        tolerance = 1.0 + .5 * t.get('trade_propensity', 50) / 100 + (.3 if demand['code'] in planned else 0) \
            + (.3 if ctx.situation.get('level') == 'war' else 0)
        for response in demand.get('responses') or []:
            cargo = response.get('cargo') or {}
            value = pricing.cargo_value(cargo, factors)
            total = float(response.get('price') or 0) * DELIVERY_MARGIN
            fits = not response.get('problem') and total <= value * tolerance and total <= reserve
            if fits and deliverable(ctx, response['id']):
                options.append(Option(key=f'trade:demand-accept:{response["id"]}', domain='trade', action='TRADE_BUY',
                                      label=f'Przyjęcie oferty #{response["id"]} ({response.get("seller")}) na zapotrzebowanie #{demand["id"]}',
                                      target=response.get('sellerId'), stance='friendly', cost=total, sector='reserve',
                                      effects={'production': 1.0, 'trade': .5}, traits={'trade_propensity': .8},
                                      base=5.0 + min(5.0, 10 * (value * tolerance - total) / max(1.0, total)),
                                      notes=[f'Cena z zapasem na dostawę {total / 1e9:.2f} MLD, wartość {value / 1e9:.2f} MLD (tolerancja {tolerance:.2f}).'],
                                      payload={'action': 'buy', 'offer_id': response['id'], 'delivery': 'auto', 'required': True,
                                               'group': f'trade:demand-decision:{demand["id"]}'}))
            else:
                why = response.get('problem') or ('za mało środków w rezerwie' if total > reserve and total <= value * tolerance
                                                  else 'brak drogi dostawy' if fits else 'cena za wysoka względem wartości towaru')
                options.append(Option(key=f'trade:demand-reject:{response["id"]}', domain='trade', action='TRADE_DEMAND_REJECT',
                                      label=f'Odrzucenie oferty #{response["id"]} ({response.get("seller")}) na zapotrzebowanie #{demand["id"]}',
                                      target=response.get('sellerId'), effects={'financial_stability': .2}, traits={}, base=2.0,
                                      notes=[f'Powód: {why} (cena z dostawą {total / 1e9:.2f} MLD, wartość {value / 1e9:.2f} MLD).'],
                                      payload={'action': 'demand_reject', 'offer_id': response['id'], 'required': True,
                                               'group': f'trade:demand-reject:{response["id"]}'}))
    return options


def propose(ctx, screen, factors):
    if 'demands' not in screen:
        return []
    need, planned = needs(ctx)
    # 4 Dec 2026: państwo bez drogi dostawy nie zgłasza zapotrzebowań (gra i tak je odrzuci — game.trade_routes.trade_route_problem)
    own = [] if screen.get('tradeProblem') else demand_options(ctx, screen, factors, need, planned)
    return decision_options(ctx, screen, factors, need, planned) + own + respond_options(ctx, screen, factors, need, planned)
