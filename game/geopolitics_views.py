"""Trasy statusu geopolitycznego (ZEUS-GAME-0004, 3 Dec 2026): stan ścieżki do hegemonii i zamknięcie okna awansu."""
from flask import Blueprint, jsonify
from extensions import db
from game.forum import player

geopolitics_bp = Blueprint('game_geopolitics', __name__, url_prefix='/game/status-geopolityczny')


@geopolitics_bp.get('/stan')
def state():
    from game.geopolitics import view, pending_promotion
    user, country = player()
    if user is None or country is None:
        return jsonify(error='Zaloguj się ponownie.'), 401
    try:
        data = view(db.session, country.PANSTWO_ID)
        data['promotion'] = pending_promotion(db.session, user.id)
    finally:
        db.session.rollback()
    response = jsonify(data)
    response.headers['Cache-Control'] = 'no-store'
    return response


@geopolitics_bp.post('/widziane')
def seen():
    from game.military import csrf_valid
    from game.geopolitics import mark_seen
    user, country = player()
    if user is None:
        return jsonify(error='Zaloguj się ponownie.'), 401
    if not csrf_valid():
        return jsonify(error='Sesja formularza wygasła. Odśwież stronę.'), 403
    user_id = user.id
    db.session.rollback()
    from sqlalchemy.orm import Session
    with Session(db.engine) as session, session.begin():
        count = mark_seen(session, user_id)
    return jsonify(ok=True, closed=count)


def _action(handler):
    from game.military import csrf_valid
    from flask import request
    from game.finance_service import FinanceError
    user, country = player()
    if user is None:
        return jsonify(error='Zaloguj się ponownie.'), 401
    if not csrf_valid():
        return jsonify(error='Sesja formularza wygasła. Odśwież stronę.'), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error='Nieprawidłowe dane formularza.'), 400
    user_id = user.id
    db.session.rollback()
    try:
        return jsonify(ok=True, **handler(user_id, data))
    except FinanceError as exc:
        return jsonify(error=str(exc)), 400


@geopolitics_bp.post('/sankcje')
def impose_sanctions():
    """WYM0033: nałożenie sankcji gospodarczych (hegemon, potęga kontynentalna)."""
    from game.sanctions import impose
    return _action(lambda user_id, data: {'id': impose(user_id, data), 'message': 'Sankcje gospodarcze zostały nałożone.'})


@geopolitics_bp.post('/sankcje/znies')
def lift_sanctions():
    from game.sanctions import lift
    return _action(lambda user_id, data: {'id': lift(user_id, data), 'message': 'Sankcje gospodarcze zostały zniesione.'})
