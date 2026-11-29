"""Pamięć operacji odrzuconych przez grę (29 Nov 2026).

Opcja, której wykonanie gra odrzuciła (status ≥ 400), nie jest ponawiana od razu: przerwa rośnie z liczbą odrzuceń
tej samej opcji (ten sam klucz opcji, czyli ta sama operacja na tym samym celu) w ostatnich WINDOW_DAYS dniach gry.
Wcześniej silnik proponował taką operację w każdym przebiegu — np. 1848 wniosków o wspólną linię kolejową z sąsiadem
bez gracza w 3 dni — a każda próba zajmowała miejsce w limicie działań przebiegu.

Dane pochodzą z historii decyzji (game_paga2_decisions.result['próby']), więc mechanizm nie wymaga migracji.
"""
from datetime import timedelta
from sqlalchemy import select
from sqlalchemy.orm import Session

WINDOW_DAYS=30
# Przerwa po n-tym odrzuceniu w oknie (dni gry): 1 → 1 dzień, 2 → 3 dni, 3 i więcej → 10 dni.
COOLDOWN_DAYS=(1,3,10)


def cooldown(count):
    return timedelta(days=COOLDOWN_DAYS[min(count,len(COOLDOWN_DAYS))-1])


def _naive(moment):
    return moment.replace(tzinfo=None) if moment is not None and moment.tzinfo is not None else moment


def recent(session,country_id,now):
    """{klucz opcji: (liczba odrzuceń w oknie, ostatnie odrzucenie (czas gry), ostatni powód)}."""
    from game.paga2.models import Paga2Decision
    now=_naive(now)
    rows=session.execute(select(Paga2Decision.game_at,Paga2Decision.result).where(
        Paga2Decision.country_id==country_id,Paga2Decision.status.in_(['REJECTED','EXECUTED']),
        Paga2Decision.game_at>=now-timedelta(days=WINDOW_DAYS),Paga2Decision.game_at<=now)).all()
    found={}
    for moment,result in rows:
        moment=_naive(moment)
        for attempt in (result or {}).get('próby') or []:
            outcome=attempt.get('result') or {}
            try:status=int(outcome.get('status',200))
            except (TypeError,ValueError):status=500
            if status<400 or not attempt.get('key'):continue
            count,last,reason=found.get(attempt['key'],(0,None,None))
            if last is None or moment>=last:last,reason=moment,outcome.get('error')
            found[attempt['key']]=(count+1,last,reason)
    return found


def blocked(found,key,now):
    """Powód wstrzymania opcji albo None."""
    if key not in found:return None
    count,last,reason=found[key]
    until=last+cooldown(count)
    if _naive(now)>=until:return None
    return (f'Gra odrzuciła tę operację {count}× w ostatnich {WINDOW_DAYS} dniach (ostatnio: {str(reason or "błąd")[:160]}). '
            f'Kolejna próba od {until:%d.%m.%Y %H:%M} (Entenda).')


def load(country_id,now):
    from extensions import db
    with Session(db.engine) as session:
        return recent(session,country_id,now)
