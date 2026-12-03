"""Sankcje gospodarcze (ZEUS-GAME-0004 / WYM0033, 3 Dec 2026).

- Nakładać sankcje może hegemon (na dowolne państwo) i potęga kontynentalna (na państwa własnego kontynentu).
- Nakładający wybiera towary (wszystkie lub część) i czas: 3, 6, 9 albo 12 miesięcy Entendy (decyzja użytkownika 3 Dec 2026).
  Sankcje wygasają po tym czasie albo wcześniej — gdy nakładający straci status uprawniający do sankcji.
- Sankcje obejmują sprzedaż i zakup wybranych towarów: ofert z tymi towarami nie widzi i nie kupi państwo objęte sankcjami,
  jeśli sprzedający jest z nakładającym w stosunkach sojuszniczych, partnerskich strategicznych, partnerskich, przyjaznych,
  dobrych lub neutralnych (albo jest nakładającym); tak samo oferty państwa objętego sankcjami są niedostępne dla takich państw.
- Na hegemona sankcje nie działają (może sprzedawać i kupować od kogo chce).
- Gracz wystawiający ofertę ma państwa objęte sankcjami zaznaczone na liście „Państwa wykluczone z oferty” (bez możliwości
  odznaczenia) z dopiskiem „(sankcje gospodarcze - {państwo nakładające})”; serwer i tak dopisuje je do wykluczeń.

Tabela game_sanctions (migracja sanctions_20261203) jest opcjonalna — bez niej sankcji nie ma.
"""
from calendar import monthrange
from sqlalchemy import select, inspect, or_
from extensions import db
from game.models import utc_now

MONTHS = (3, 6, 9, 12)
BOUND = {'sojusznicze', 'partnerskiestrategiczne', 'partnerskie', 'przyjazne', 'dobre', 'neutralne'}


class Sanction(db.Model):
    __tablename__ = 'game_sanctions'
    id = db.Column(db.Integer, primary_key=True)
    imposer_id = db.Column(db.Integer, db.ForeignKey('panstwa.PANSTWO_ID'), nullable=False, index=True)
    target_id = db.Column(db.Integer, db.ForeignKey('panstwa.PANSTWO_ID'), nullable=False, index=True)
    goods = db.Column(db.JSON, nullable=False)
    months = db.Column(db.Integer, nullable=False)
    starts_at = db.Column(db.DateTime, nullable=False)            # czas gry
    ends_at = db.Column(db.DateTime, nullable=False)              # czas gry
    status = db.Column(db.String(16), nullable=False, default='active')   # active / lifted / revoked
    ended_at = db.Column(db.DateTime)                             # czas gry zniesienia / utraty statusu
    user_id = db.Column(db.Integer, db.ForeignKey('game_users.id'))
    request_id = db.Column(db.String(36), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)
    __table_args__ = (db.UniqueConstraint('imposer_id', 'request_id', name='uq_sanction_request'),
                      db.CheckConstraint("status IN ('active','lifted','revoked') AND months IN (3,6,9,12)", name='ck_sanction_values'),
                      {'mysql_engine': 'InnoDB'})


def ready(session):
    try:
        return inspect(session.connection()).has_table(Sanction.__tablename__)
    except Exception:
        return False


def add_months(moment, months):
    month = moment.month - 1 + months
    year = moment.year + month // 12
    month = month % 12 + 1
    return moment.replace(year=year, month=month, day=min(moment.day, monthrange(year, month)[1]))


def _continent(session, country_id):
    from models import Panstwo
    return session.scalar(select(Panstwo.kontynent_id).where(Panstwo.PANSTWO_ID == country_id))


def entitled(session, imposer, target, statuses=None):
    """Czy `imposer` może (nadal) nakładać sankcje na `target`: hegemon — na każde państwo, potęga kontynentalna — na swój kontynent."""
    from game.geopolitics import status_of
    status = (statuses or {}).get(imposer) if statuses is not None else status_of(session, imposer)
    if status == 'hegemon':
        return True
    if status == 'continental':
        continent = _continent(session, imposer)
        return continent is not None and continent == _continent(session, target)
    return False


def _alive(session, sanction, now, statuses):
    return sanction.status == 'active' and sanction.starts_at <= now < sanction.ends_at and entitled(session, sanction.imposer_id, sanction.target_id, statuses)


def active(session, now=None):
    """Obowiązujące sankcje (bez państw-hegemonów jako celu — WYM0033 f)."""
    if not ready(session):
        return []
    from game.finance_service import game_now
    from game.geopolitics import all_statuses
    now = now or game_now()
    actual = session() if callable(session) else session          # db.session (scoped_session) lub zwykła sesja
    cache = actual.info.get('game_sanctions_active')
    token = actual.get_transaction()
    if token is not None and cache and cache[0] is token and cache[1] == now:
        return cache[2]
    statuses = all_statuses(session)
    rows = [s for s in session.scalars(select(Sanction).where(Sanction.status == 'active', Sanction.ends_at > now))
            if _alive(session, s, now, statuses) and statuses.get(s.target_id) != 'hegemon']
    actual.info['game_sanctions_active'] = (token, now, rows)
    return rows


def bound(session, party, imposer):
    """Czy państwo `party` przestrzega sankcji `imposer` (sam nakładający albo stosunki od neutralnych w górę)."""
    if party == imposer:
        return True
    from game.trade_diplomacy import pair_labels
    labels = pair_labels(session, party, imposer)
    return not labels or any(relation in BOUND for relation, _ in labels)


def blocking(session, seller, buyer, cargo, now=None):
    """Sankcja blokująca transakcję `seller` → `buyer` z ładunkiem `cargo` (None — brak blokady)."""
    from game.governance import controller_id
    seller, buyer = controller_id(session, seller) or seller, controller_id(session, buyer) or buyer
    codes = set(cargo or {})
    for sanction in active(session, now):
        if not codes & set(sanction.goods or []):
            continue
        if sanction.target_id == buyer and bound(session, seller, sanction.imposer_id):
            return sanction
        if sanction.target_id == seller and bound(session, buyer, sanction.imposer_id):
            return sanction
    return None


def forced_exclusions(session, seller, now=None):
    """WYM0033 e.i: {państwo objęte sankcjami: {'imposer': nazwa, 'goods': [kody]}} dla oferty państwa `seller`."""
    from models import Panstwo
    result = {}
    for sanction in active(session, now):
        if sanction.target_id == seller or not bound(session, seller, sanction.imposer_id):
            continue
        name = session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID == sanction.imposer_id)) or ''
        item = result.setdefault(sanction.target_id, {'imposers': [], 'goods': set()})
        if name not in item['imposers']:
            item['imposers'].append(name)
        item['goods'] |= set(sanction.goods or [])
    return {target: {'imposer': ', '.join(item['imposers']), 'goods': sorted(item['goods'])} for target, item in result.items()}


def exclusions_for(session, seller, cargo, now=None):
    """Państwa, które serwer dopisuje do wykluczeń oferty (sankcje na towary z ładunku)."""
    codes = set(cargo or {})
    return {target for target, item in forced_exclusions(session, seller, now).items() if codes & set(item['goods'])}


# ───────────────────────────── nakładanie i znoszenie ─────────────────────────────

def impose(user_id, data):
    from uuid import UUID
    from sqlalchemy.orm import Session
    from models import Panstwo
    from game.finance_service import FinanceError, FinanceConflict, _country_for_user, game_now
    from game.trade_service import CODES
    from game.governance import controller_id
    try:
        key = str(UUID(str(data.get('request_id'))))
    except (ValueError, TypeError):
        raise FinanceError('Nieprawidłowy identyfikator operacji.') from None
    goods = data.get('goods')
    if not isinstance(goods, list) or not goods or len(goods) > 100 or any(not isinstance(code, str) or code not in CODES for code in goods):
        raise FinanceError('Zaznacz co najmniej jeden towar objęty sankcjami.')
    goods = sorted(set(goods))
    months = data.get('months')
    if type(months) is not int or months not in MONTHS:
        raise FinanceError('Wybierz czas trwania sankcji: 3, 6, 9 albo 12 miesięcy.')
    target = data.get('target_id')
    if type(target) is not int or target < 1:
        raise FinanceError('Wybierz państwo.')
    with Session(db.engine) as session, session.begin():
        if not ready(session):
            raise FinanceError('Sankcje gospodarcze nie są jeszcze dostępne.')
        country = _country_for_user(session, user_id, lock=True)
        imposer = country.PANSTWO_ID
        existing = session.scalar(select(Sanction).where(Sanction.imposer_id == imposer, Sanction.request_id == key))
        if existing is not None:
            if (existing.target_id, existing.goods, existing.months) != (target, goods, months):
                raise FinanceConflict('Identyfikator operacji został już wykorzystany.')
            return existing.id
        target = controller_id(session, target) or target
        name = session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID == target, Panstwo.status == 'aktywne'))
        if name is None or target == imposer:
            raise FinanceError('Wybierz inne istniejące państwo.')
        if not entitled(session, imposer, target):
            raise FinanceError('Sankcje może nakładać hegemon (na każde państwo) albo potęga kontynentalna (na państwa swojego kontynentu).')
        now = game_now()
        current = session.scalar(select(Sanction).where(Sanction.imposer_id == imposer, Sanction.target_id == target,
                                                       Sanction.status == 'active', Sanction.ends_at > now).with_for_update())
        if current is not None:
            raise FinanceError(f'Sankcje wobec państwa {name} już obowiązują (do {current.ends_at:%d.%m.%Y}). Znieś je, aby nałożyć nowe.')
        sanction = Sanction(imposer_id=imposer, target_id=target, goods=goods, months=months, starts_at=now, ends_at=add_months(now, months),
                            status='active', user_id=user_id, request_id=key)
        session.add(sanction)
        session.flush()
        _announce(session, sanction, country.panstwo_nazwa, name, now)
        return sanction.id


def lift(user_id, data):
    from sqlalchemy.orm import Session
    from game.finance_service import FinanceError, _country_for_user, game_now
    sanction_id = data.get('sanction_id')
    if type(sanction_id) is not int:
        raise FinanceError('Wybierz sankcje.')
    with Session(db.engine) as session, session.begin():
        country = _country_for_user(session, user_id, lock=True)
        sanction = session.scalar(select(Sanction).where(Sanction.id == sanction_id).with_for_update())
        if sanction is None or sanction.imposer_id != country.PANSTWO_ID:
            raise FinanceError('Nie znaleziono własnych sankcji.')
        if sanction.status != 'active':
            return sanction.id
        sanction.status = 'lifted'
        sanction.ended_at = game_now()
        _notify(session, sanction.target_id, f'Sankcje gospodarcze: państwo {country.panstwo_nazwa} zniosło sankcje wobec Twojego państwa.')
        return sanction.id


def revoke_lost(session, now):
    """Sankcje państw, które straciły status uprawniający do sankcji, wygasają (wywoływane po przeliczeniu statusów)."""
    if not ready(session):
        return 0
    from game.geopolitics import all_statuses
    statuses = all_statuses(session)
    count = 0
    for sanction in session.scalars(select(Sanction).where(Sanction.status == 'active', Sanction.ends_at > now).with_for_update()):
        if not entitled(session, sanction.imposer_id, sanction.target_id, statuses):
            sanction.status = 'revoked'
            sanction.ended_at = now
            _notify(session, sanction.target_id, 'Sankcje gospodarcze nałożone na Twoje państwo wygasły — państwo nakładające utraciło status geopolityczny.')
            count += 1
    (session() if callable(session) else session).info.pop('game_sanctions_active', None)
    return count


def _notify(session, country_id, text):
    from game.forum_models import GameNotification
    from game.paga_ai_actor import country_user_id
    try:
        user = country_user_id(session, country_id)
    except Exception:
        user = None
    if user is not None:
        session.add(GameNotification(user_id=user, notification_type='SYSTEM', system_text=text[:1000], created_at=utc_now()))


def _announce(session, sanction, imposer_name, target_name, now):
    from datetime import datetime
    from models import Zdarzenie
    from game.commerce import goods_label
    goods = ', '.join(goods_label(code) for code in sanction.goods[:6]) + (' i inne' if len(sanction.goods) > 6 else '')
    session.add(Zdarzenie(zdarzenie_typ='SANKCJE_GOSPODARCZE', zdarzenie_kategoria='polityczne', panstwo_id=sanction.target_id,
                          opis_wygenerowany=f'{imposer_name} nakłada sankcje gospodarcze na {target_name} na {sanction.months} miesięcy ({goods}).',
                          data_entenda=now, data_rzeczywista=datetime.now(), skala=2, status='aktywne', effect_applied=True, ilosc_ofiar=0))
    _notify(session, sanction.target_id, f'Sankcje gospodarcze: państwo {imposer_name} nałożyło sankcje na Twoje państwo do {sanction.ends_at:%d.%m.%Y} ({goods}).')


# ───────────────────────────── widok ─────────────────────────────

def summary(session, country_id, now=None):
    """Sankcje nałożone przez państwo i wobec niego (ekran Dyplomacji)."""
    if not ready(session):
        return {'imposed': [], 'against': []}
    from models import Panstwo
    from game.finance_service import game_now
    now = now or game_now()
    names = dict(session.execute(select(Panstwo.PANSTWO_ID, Panstwo.panstwo_nazwa)).all())
    live = {s.id for s in active(session, now)}
    rows = session.scalars(select(Sanction).where(Sanction.status == 'active', Sanction.ends_at > now,
                                                  or_(Sanction.imposer_id == country_id, Sanction.target_id == country_id)).order_by(Sanction.ends_at))
    result = {'imposed': [], 'against': []}
    for s in rows:
        item = {'id': s.id, 'imposer': names.get(s.imposer_id, ''), 'target': names.get(s.target_id, ''), 'targetId': s.target_id,
                'goods': s.goods, 'months': s.months, 'endsAt': s.ends_at.strftime('%d.%m.%Y'), 'effective': s.id in live}
        result['imposed' if s.imposer_id == country_id else 'against'].append(item)
    return result
