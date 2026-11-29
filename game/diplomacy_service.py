"""Shared transactional diplomacy for players and autonomous governments."""
from datetime import timedelta
from sqlalchemy import select,or_,func
from sqlalchemy.orm import lazyload
from extensions import db
from models import Panstwo,Stosunki,AudytStosunki,DictStosunkiRelacja,DictStosunkiStan
from game.models import GamePlayerCountry,GameUser,utc_now
from game.diplomacy_models import DiplomaticAction
from game.forum_models import GameNotification
from game.governance import controller_id
from services.natural_resources import normalized

class DiplomacyError(ValueError):
    def __init__(self,message,status=409):super().__init__(message);self.status=status

WAR_RELATIONS={'zle','napiete','wrogie','egzystencjalniewrogie'}
PACT_RELATIONS={'sojusznicze','partnerskiestrategiczne','partnerskie'}
# From worst to best; names, rather than database IDs, define quality.
RELATION_ORDER=('egzystencjalniewrogie','wrogie','napiete','zle','chlodne','neutralne','dobre','przyjazne','partnerskie','partnerskiestrategiczne','sojusznicze')

def relation_rank(relation):
    name=normalized(relation or '')
    if name not in RELATION_ORDER:raise DiplomacyError('Nieznany poziom relacji.',400)
    return RELATION_ORDER.index(name)

def is_worsening(current,proposed):
    return relation_rank(proposed)<relation_rank(current)


def can_declare_war(relation,state,kinetic_state):
    return normalized(relation or '') in WAR_RELATIONS and state!=kinetic_state


def is_pact(relation):
    return normalized(relation or '') in PACT_RELATIONS


def npc_eligible(session,country_id):
    from flask import current_app
    if not current_app.config.get("PAGA_ENABLED",False):return False
    from game.paga import PagaConfiguration
    country=session.execute(select(Panstwo.status,Panstwo.czy_suwerenny).where(Panstwo.PANSTWO_ID==country_id)).first()
    if country is None or country.status!='aktywne' or country.czy_suwerenny!='TAK':return False
    if session.scalar(select(GamePlayerCountry.id).where(GamePlayerCountry.panstwo_id==country_id)) is not None:return False
    # PAGA2: profil państwa jest źródłem flagi autonomii; bez profilu obowiązuje dotychczasowa konfiguracja PAGA.
    from game.paga2.models import Paga2Profile,table_ready
    if table_ready(session,Paga2Profile):
        profile=session.get(Paga2Profile,country_id)
        if profile is not None:return bool(profile.autonomy_enabled)
    config=session.get(PagaConfiguration,country_id)
    return bool(config and config.approved_at and config.autonomy_enabled)


def party_valid(session,country_id,user_id):
    if user_id is None:return npc_eligible(session,country_id)
    from game.paga_ai_actor import identity_country
    if identity_country(session,user_id)==country_id:return True
    return session.scalar(select(GamePlayerCountry.id).join(GameUser,GameUser.id==GamePlayerCountry.user_id).where(GamePlayerCountry.panstwo_id==country_id,GamePlayerCountry.user_id==user_id,GameUser.is_active.is_(True))) is not None


def dictionaries(session):
    relations=dict(session.execute(select(DictStosunkiRelacja.relacja_id,DictStosunkiRelacja.relacja_nazwa)).all())
    states={normalized(name):id for id,name in session.execute(select(DictStosunkiStan.stan_id,DictStosunkiStan.stan_nazwa))}
    neutral=next((id for id,name in relations.items() if normalized(name)=='neutralne'),None)
    if neutral is None or not all(states.get(key) for key in ('pokoj','wojnakinetyczna','zawieszeniebroni')):raise DiplomacyError('Brak wymaganych słowników dyplomacji.')
    return relations,states,neutral


def lock_pair(session,a,b):
    list(session.scalars(select(Panstwo.PANSTWO_ID).where(Panstwo.PANSTWO_ID.in_([a,b])).order_by(Panstwo.PANSTWO_ID).with_for_update()))


def pair_state(session,a,b,neutral,peace):
    a,b=sorted((a,b))
    row=session.scalar(select(Stosunki).where(Stosunki.PANSTWO_ID==a,Stosunki.PANSTWO_ID2==b).options(lazyload('*')).with_for_update().execution_options(populate_existing=True))
    revision=session.scalar(select(AudytStosunki.id).where(AudytStosunki.panstwo_id==a,AudytStosunki.panstwo_id2==b).order_by(AudytStosunki.id.desc()).limit(1).with_for_update()) or 0
    return row,row.relacja_id if row and row.relacja_id is not None else neutral,row.stan_id if row and row.stan_id is not None else peace,revision


def apply_change(session,row,a,b,relation,state,now):
    if row is not None:old_relation,old_state=row.relacja_id,row.stan_id
    else:
        _,states,neutral=dictionaries(session);old_relation,old_state=neutral,states['pokoj']
    if row is None:row=Stosunki(PANSTWO_ID=a,PANSTWO_ID2=b);session.add(row)
    row.relacja_id,row.stan_id=relation,state
    audit=AudytStosunki(panstwo_id=a,panstwo_id2=b,relacja_id=relation,stan_id=state,data_zmiany_entenda=now,data_zmiany_rzeczywista=utc_now())
    session.add(audit);session.flush()
    from game.diplomacy_news import record_change
    record_change(session,audit,old_relation,old_state)
    # 17 Nov 2026: zawarcie pokoju kończy okupację między stronami (armie okupacyjne wracają do baz).
    _,states,_=dictionaries(session)
    if state==states['pokoj'] and old_state!=states['pokoj']:
        from game.land_war import end_occupations_on_peace
        end_occupations_on_peace(session,a,b,now)
    if relation!=old_relation:
        from game.base_permits import on_relation_change
        on_relation_change(session,a,b,session.scalar(select(DictStosunkiRelacja.relacja_nazwa).where(DictStosunkiRelacja.relacja_id==relation)))
    return audit.id


JOIN_RELATIONS={'sojusznicze','partnerskiestrategiczne'}   # prośba o dołączenie do wojny: sojusznik lub partner strategiczny

# 28 Nov 2026 (administrator): zaatakować można każde państwo bez względu na relacje — atak na państwo, z którym nie trwa
# wojna, automatycznie wypowiada mu wojnę (relacja spada do „wrogie”, sojusz/partnerstwo zostaje zerwane). Zawieszenie broni
# i karencja po zawarciu pokoju nadal blokują atak. Gracz potwierdza to w oknie ataku (declare_war w żądaniu).
WAR_PROMPT='Atak na państwo spowoduje automatyczne wypowiedzenie mu wojny. Czy chcesz zaatakować?'


def declare_war_for_attack(session,source,target,now,*,sender_user_id=None):
    """Wypowiedzenie wojny wymuszone atakiem (bez wymogu złych stosunków). None — wojna już trwa; inaczej akcja WAR."""
    if source==target or controller_id(session,target)!=target:raise DiplomacyError('Nieprawidłowe państwo celu.',400)
    if session.scalar(select(Panstwo.status).where(Panstwo.PANSTWO_ID==target))!='aktywne':raise DiplomacyError('Państwo celu nie jest aktywne.',400)
    a,b=sorted((source,target));lock_pair(session,a,b)
    relations,states,neutral=dictionaries(session)
    row,relation,state,revision=pair_state(session,a,b,neutral,states['pokoj'])
    if state==states['wojnakinetyczna']:return None
    if (until:=ceasefire_until(session,source,target,now)):raise DiplomacyError(ceasefire_message(until))
    if (until:=peace_grace_until(session,source,target,now)):raise DiplomacyError(grace_message(until))
    hostile=next((id for id,name in relations.items() if normalized(name)=='wrogie'),None)
    new_relation=relation if normalized(relations.get(relation) or '') in ('wrogie','egzystencjalniewrogie') or hostile is None else hostile
    pair=or_((DiplomaticAction.source_country_id==a)&(DiplomaticAction.target_country_id==b),(DiplomaticAction.source_country_id==b)&(DiplomaticAction.target_country_id==a))
    for old in session.scalars(select(DiplomaticAction).where(pair,DiplomaticAction.status=='PENDING').with_for_update()):old.status='EXPIRED';old.decided_at=utc_now()
    names=dict(session.execute(select(Panstwo.PANSTWO_ID,Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID.in_([source,target]))).all())
    recipient=session.scalar(select(GameUser.id).join(GamePlayerCountry,GamePlayerCountry.user_id==GameUser.id).where(GamePlayerCountry.panstwo_id==target,GameUser.is_active.is_(True)))
    action=DiplomaticAction(sender_user_id=sender_user_id,recipient_user_id=recipient,source_country_id=source,target_country_id=target,source_country_name=names[source],
                            target_country_name=names[target],kind='WAR',status='APPLIED',proposed_relation_id=None,params={'auto':'attack'},expected_relation_id=relation,
                            expected_state_id=state,expected_audit_id=revision,decided_at=utc_now())
    session.add(action)
    action.autonomy_audit_id=apply_change(session,row,a,b,new_relation,states['wojnakinetyczna'],now)
    session.flush()
    from flask import current_app
    if action.autonomy_audit_id and current_app.config.get('AUTONOMY_ENABLED'):
        from game.autonomy_memory import link_source
        link_source(session,'audit',action.autonomy_audit_id,source,target,{'previous_relation':relation,'previous_state':state})
    if recipient is not None:session.add(GameNotification(user_id=recipient,diplomatic_action_id=action.id,notification_type='DIPLOMACY',created_at=action.created_at))
    return action


def war_for_attack(session,source,target,data,enemy_ids,now,user_id=None):
    """Atak na `target`: trwa wojna — bez zmian; inaczej wymagana zgoda (declare_war) i automatyczne wypowiedzenie wojny.
    Zwraca uzupełnioną listę przeciwników. Błędy jako FinanceError (komunikat dla gracza)."""
    from game.finance_service import FinanceError
    from game.governance import controlled_ids
    if target is None:raise FinanceError('Nie znaleziono państwa celu.')
    if target in set(controlled_ids(session,source))|{source}:raise FinanceError('Nie można zaatakować własnego państwa.')
    if target in set(enemy_ids):return list(enemy_ids)
    if not (isinstance(data,dict) and data.get('declare_war') is True):raise FinanceError(WAR_PROMPT)
    try:declare_war_for_attack(session,source,target,now,sender_user_id=user_id)
    except DiplomacyError as error:raise FinanceError(str(error)) from None
    return [*enemy_ids,target]


def lock_countries(session,ids):
    list(session.scalars(select(Panstwo.PANSTWO_ID).where(Panstwo.PANSTWO_ID.in_(sorted(set(ids)))).order_by(Panstwo.PANSTWO_ID).with_for_update()))


def at_war(session,a,b,states=None,neutral=None):
    if states is None:_,states,neutral=dictionaries(session)
    a,b=sorted((a,b))
    row=session.scalar(select(Stosunki).where(Stosunki.PANSTWO_ID==a,Stosunki.PANSTWO_ID2==b).options(lazyload('*')).execution_options(populate_existing=True))
    return row is not None and row.stan_id==states['wojnakinetyczna']


# 16 Nov 2026: okres karencji po zawarciu pokoju — przez 30 dni Entendy żadna ze stron nie może wypowiedzieć
# drugiej wojny (dotyczy graczy i PAGA2, także dołączenia do wojny przeciw temu państwu).
PEACE_GRACE_DAYS=30
# 28 Nov 2026: karencja państw bez gracza (PAGA2 i inne AI) na propozycje poprawy stosunków — 30 dni Entendy od rozpatrzenia
# (akceptacji albo odrzucenia) poprzedniej propozycji poprawy wysłanej przez to państwo, wobec wszystkich państw.
# Jednostronne pogorszenie stosunków nie podlega tej karencji.
IMPROVE_COOLDOWN_DAYS=30


def decided_game_at(action,now):
    """Czas Entendy rozpatrzenia propozycji. Od 28 Nov 2026 zapisywany w params; dla starszych propozycji przybliżenie
    z czasu rzeczywistego przy bieżącym tempie zegara."""
    from datetime import datetime
    stamp=(action.params or {}).get('decided_game_at')
    if stamp:
        try:return datetime.fromisoformat(stamp)
        except ValueError:pass
    if action.decided_at is None:return None
    try:
        from engine.clock import get_time_multiplier
        multiplier=float(get_time_multiplier() or 1)
    except Exception:multiplier=1.0
    real=utc_now();decided=action.decided_at
    if (real.tzinfo is None)!=(decided.tzinfo is None):real,decided=real.replace(tzinfo=None),decided.replace(tzinfo=None)   # MySQL zwraca czas bez strefy
    return now-(real-decided)*multiplier


def improvement_lock_until(session,source,now):
    """Koniec karencji na propozycje poprawy stosunków państwa `source` albo None."""
    relations=dict(session.execute(select(DictStosunkiRelacja.relacja_id,DictStosunkiRelacja.relacja_nazwa)).all())
    rows=session.scalars(select(DiplomaticAction).where(DiplomaticAction.source_country_id==source,DiplomaticAction.kind=='RELATION',
        DiplomaticAction.status.in_(('ACCEPTED','REJECTED')),DiplomaticAction.decided_at.is_not(None)).order_by(DiplomaticAction.decided_at.desc()).limit(20))
    for action in rows:
        try:better=relation_rank(relations.get(action.proposed_relation_id))>relation_rank(relations.get(action.expected_relation_id))
        except DiplomacyError:continue
        if not better:continue
        at=decided_game_at(action,now)
        if at is None:continue
        until=at+timedelta(days=IMPROVE_COOLDOWN_DAYS)
        return until if until>now else None   # najnowsza rozpatrzona propozycja poprawy wyznacza karencję
    return None


def improvement_lock_message(until):
    return f'Karencja na propozycje poprawy stosunków trwa do {until:%d.%m.%Y} (Entenda): 30 dni Entendy od rozpatrzenia poprzedniej propozycji poprawy.'


def peace_grace_map(session,country_id,now):
    """{państwo: koniec karencji (czas Entendy)} dla pokojów zawartych z państwem country_id w ostatnich
    PEACE_GRACE_DAYS dniach Entendy. Zawarcie pokoju = wpis audytu ze stanem „pokój” bezpośrednio po wpisie
    ze stanem „wojna kinetyczna” albo „zawieszenie broni” dla tej samej pary państw."""
    if now is None:return {}
    _,states,_=dictionaries(session)
    since=now-timedelta(days=PEACE_GRACE_DAYS)
    rows=session.execute(select(AudytStosunki.id,AudytStosunki.panstwo_id,AudytStosunki.panstwo_id2,AudytStosunki.data_zmiany_entenda).where(
        or_(AudytStosunki.panstwo_id==country_id,AudytStosunki.panstwo_id2==country_id),AudytStosunki.stan_id==states['pokoj'],
        AudytStosunki.data_zmiany_entenda>since).order_by(AudytStosunki.id)).all()
    result={}
    for id,a,b,signed in rows:
        previous=session.scalar(select(AudytStosunki.stan_id).where(AudytStosunki.panstwo_id==a,AudytStosunki.panstwo_id2==b,AudytStosunki.id<id).order_by(AudytStosunki.id.desc()).limit(1))
        if previous not in (states['wojnakinetyczna'],states['zawieszeniebroni']):continue   # 29 Nov 2026: pokój po zawieszeniu broni też daje karencję
        other=b if a==country_id else a;until=signed+timedelta(days=PEACE_GRACE_DAYS)
        if now<until and until>result.get(other,until-timedelta(seconds=1)):result[other]=until
    return result


# 17 Nov 2026: zawieszenie broni na określony czas (1–180 dni Entendy) — proponujący podaje liczbę dni; po przyjęciu
# żadna ze stron nie może wypowiedzieć drugiej wojny (ani dołączyć do wojny przeciw niej) do końca tego okresu.
CEASEFIRE_MIN_DAYS=1
CEASEFIRE_MAX_DAYS=180


def ceasefire_days(params):
    try:days=int((params or {}).get('days'))
    except (TypeError,ValueError):days=None
    if days is None or not CEASEFIRE_MIN_DAYS<=days<=CEASEFIRE_MAX_DAYS:
        raise DiplomacyError(f'Podaj czas zawieszenia broni: od {CEASEFIRE_MIN_DAYS} do {CEASEFIRE_MAX_DAYS} dni Entendy.',400)
    return days


def ceasefire_map(session,country_id,now):
    """{państwo: koniec zawieszenia broni (czas Entendy)} dla przyjętych zawieszeń broni z państwem country_id, które jeszcze trwają."""
    if now is None:return {}
    from datetime import datetime
    rows=session.scalars(select(DiplomaticAction).where(DiplomaticAction.kind=='CEASEFIRE',DiplomaticAction.status=='ACCEPTED',
        or_(DiplomaticAction.source_country_id==country_id,DiplomaticAction.target_country_id==country_id)))
    result={}
    for action in rows:
        try:until=datetime.fromisoformat(str((action.params or {}).get('until')))
        except ValueError:continue
        other=action.target_country_id if action.source_country_id==country_id else action.source_country_id
        if now<until and until>result.get(other,until-timedelta(seconds=1)):result[other]=until
    return result


def ceasefire_until(session,a,b,now):
    return ceasefire_map(session,a,now).get(b)


def ceasefire_message(until):
    return f'Obowiązuje zawieszenie broni: wojnę temu państwu można wypowiedzieć dopiero od {until:%d.%m.%Y %H:%M} (czas Entendy).'


def war_lock_map(session,country_id,now):
    """Państwa, którym country_id nie może teraz wypowiedzieć wojny: karencja po pokoju lub trwające zawieszenie broni."""
    result=dict(peace_grace_map(session,country_id,now))
    for other,until in ceasefire_map(session,country_id,now).items():
        if until>result.get(other,until-timedelta(seconds=1)):result[other]=until
    return result


def peace_grace_until(session,a,b,now):
    """Koniec karencji po pokoju między a i b, jeśli jeszcze trwa (inaczej None)."""
    return peace_grace_map(session,a,now).get(b)


def grace_message(until):
    return f'Okres karencji po zawarciu pokoju: wojnę temu państwu można wypowiedzieć dopiero od {until:%d.%m.%Y %H:%M} (czas Entendy).'


def joinable_wars(session,source,ally,now=None):
    """Wrogowie państwa source, z którymi sojusznik jeszcze nie walczy (i nie obowiązuje go karencja po pokoju z nimi)."""
    _,states,neutral=dictionaries(session);war=states['wojnakinetyczna']
    rows=session.execute(select(Stosunki.PANSTWO_ID,Stosunki.PANSTWO_ID2).where(or_(Stosunki.PANSTWO_ID==source,Stosunki.PANSTWO_ID2==source),Stosunki.stan_id==war)).all()
    enemies={b if a==source else a for a,b in rows}-{ally}
    enemies={e for e in enemies if not at_war(session,ally,e,states,neutral)}
    if enemies:
        if now is None:
            from game.finance_service import game_now
            now=game_now()
        enemies-=set(war_lock_map(session,ally,now))   # 17 Nov 2026: także trwające zawieszenie broni
    return sorted(enemies)


def join_war_params(session,source,target,params,now=None):
    try:enemy=int((params or {}).get('enemy_id'))
    except (TypeError,ValueError):raise DiplomacyError('Wybierz wojnę, do której ma dołączyć sojusznik.',400)
    if enemy not in joinable_wars(session,source,target,now):raise DiplomacyError('Wybrana wojna nie trwa, sojusznik już w niej walczy albo obowiązuje go okres karencji po zawarciu pokoju lub zawieszenie broni z tym państwem.')
    name=session.scalar(select(Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID==enemy))
    return {'enemy_id':enemy,'enemy_name':name}


def create_action(session,source,target,kind,proposed,now,*,sender_user_id=None,npc=False,dry_run=False,params=None):
    if kind not in ('WAR','PEACE','CEASEFIRE','RELATION','JOIN_WAR','BASE_PERMIT','MINING_PERMIT') or source==target or controller_id(session,target)!=target:raise DiplomacyError('Nieprawidłowa akcja lub państwo.',400)
    if kind=='MINING_PERMIT':
        from game.foreign_mining import permit_params
        params=permit_params(session,source,target,params)
    if kind=='BASE_PERMIT':
        from game.base_permits import permit_params
        params=permit_params(session,source,target,params)
    a,b=sorted((source,target))
    if kind=='JOIN_WAR':
        try:enemy=int((params or {}).get('enemy_id'))
        except (TypeError,ValueError):raise DiplomacyError('Wybierz wojnę, do której ma dołączyć sojusznik.',400)
        lock_countries(session,[a,b,enemy])
    else:lock_pair(session,a,b)
    if not party_valid(session,source,sender_user_id) or (npc and sender_user_id is not None):raise DiplomacyError('Przypisanie państwa uległo zmianie. Odśwież stronę.')
    recipient=session.scalar(select(GameUser.id).join(GamePlayerCountry,GamePlayerCountry.user_id==GameUser.id).where(GamePlayerCountry.panstwo_id==target,GameUser.is_active.is_(True)))
    from game.paga_ai_actor import configured
    if recipient is None and configured() and npc_eligible(session,target):
        from game.paga_ai_actor import ensure_identity
        recipient=ensure_identity(session,target).user_id
    relations,states,neutral=dictionaries(session)
    row,relation,state,revision=pair_state(session,a,b,neutral,states['pokoj'])
    if kind=='WAR' and not can_declare_war(relations.get(relation),state,states['wojnakinetyczna']):raise DiplomacyError('Wojnę można wypowiedzieć tylko przy relacjach: złe, napięte, wrogie lub egzystencjalnie wrogie, jeśli wojna kinetyczna jeszcze nie trwa.')
    if kind=='WAR' and (until:=peace_grace_until(session,source,target,now)):raise DiplomacyError(grace_message(until))
    if kind=='WAR' and (until:=ceasefire_until(session,source,target,now)):raise DiplomacyError(ceasefire_message(until))
    # 29 Nov 2026: pokój można zaproponować także w stanie zawieszenia broni (trwającego lub wygasłego) — wcześniej po rozejmie
    # nie było drogi do pokoju, a tylko pokój kończy okupację (Sorchenian–Mostol od 3001). Zawieszenie broni — tylko w czasie wojny.
    if kind=='PEACE' and state not in (states['wojnakinetyczna'],states['zawieszeniebroni']):raise DiplomacyError('Pokój można zaproponować tylko w czasie wojny kinetycznej albo zawieszenia broni.')
    if kind=='CEASEFIRE' and state!=states['wojnakinetyczna']:raise DiplomacyError('Ta propozycja wymaga trwającej wojny kinetycznej.')
    if kind=='RELATION' and (proposed not in relations or proposed==relation):raise DiplomacyError('Wybierz inną, prawidłową relację.',400)
    if kind=='JOIN_WAR':
        if normalized(relations.get(relation) or '') not in JOIN_RELATIONS:raise DiplomacyError('O dołączenie do wojny można prosić tylko sojusznika lub partnera strategicznego.')
        params=join_war_params(session,source,target,params,now)
    if kind=='BASE_PERMIT':
        from game.base_permits import PERMIT_RELATIONS
        if normalized(relations.get(relation) or '') not in PERMIT_RELATIONS:raise DiplomacyError('O pozwolenie na bazę można prosić tylko sojusznika.')
    if kind=='MINING_PERMIT':
        from game.foreign_mining import eligible
        if not eligible(session,source,target):raise DiplomacyError('Relacje nie pozwalają wnioskować o wydobycie.')
    if kind=='CEASEFIRE':params={'days':ceasefire_days(params)}
    if kind not in ('JOIN_WAR','BASE_PERMIT','MINING_PERMIT','CEASEFIRE'):params=None
    breaking=kind=='RELATION' and is_worsening(relations.get(relation),relations.get(proposed))
    immediate=kind=='WAR' or breaking
    if kind=='RELATION' and not breaking and session.scalar(select(GamePlayerCountry.id).where(GamePlayerCountry.panstwo_id==source)) is None:
        if (until:=improvement_lock_until(session,source,now)):raise DiplomacyError(improvement_lock_message(until))
    if session.scalar(select(Panstwo.status).where(Panstwo.PANSTWO_ID==target))!='aktywne':raise DiplomacyError('Państwo docelowe nie jest aktywne.',400)
    if not immediate and recipient is None and not npc_eligible(session,target):raise DiplomacyError('Państwo nie ma aktywnego gracza ani aktywnej autonomii.',400)
    pair=or_((DiplomaticAction.source_country_id==a)&(DiplomaticAction.target_country_id==b),(DiplomaticAction.source_country_id==b)&(DiplomaticAction.target_country_id==a))
    pending=[row for row in session.scalars(select(DiplomaticAction).where(DiplomaticAction.kind==kind,DiplomaticAction.status=='PENDING',pair))
             if kind not in ('JOIN_WAR','BASE_PERMIT','MINING_PERMIT') or row.source_country_id==source and (row.params or {})==(params or {})]
    if pending and not immediate:raise DiplomacyError('Taka propozycja już oczekuje na rozpatrzenie.')
    if dry_run:return None
    names=dict(session.execute(select(Panstwo.PANSTWO_ID,Panstwo.panstwo_nazwa).where(Panstwo.PANSTWO_ID.in_([source,target]))).all())
    if immediate:
        for old in session.scalars(select(DiplomaticAction).where(pair,DiplomaticAction.status=='PENDING').with_for_update()):old.status='EXPIRED';old.decided_at=utc_now()
    action=DiplomaticAction(sender_user_id=sender_user_id,recipient_user_id=recipient,source_country_id=source,target_country_id=target,source_country_name=names[source],target_country_name=names[target],kind=kind,status='APPLIED' if immediate else 'PENDING',proposed_relation_id=proposed if kind=='RELATION' else None,params=params,expected_relation_id=relation,expected_state_id=state,expected_audit_id=revision,decided_at=utc_now() if immediate else None)
    session.add(action)
    action.autonomy_audit_id=apply_change(session,row,a,b,proposed if breaking else relation,states['wojnakinetyczna'] if kind=='WAR' else state,now) if immediate else None
    session.flush()
    from flask import current_app
    if action.autonomy_audit_id and current_app.config.get('AUTONOMY_ENABLED'):
        from game.autonomy_memory import link_source
        link_source(session,'audit',action.autonomy_audit_id,source,target,{'previous_relation':relation,'previous_state':state})
    if recipient is not None:session.add(GameNotification(user_id=recipient,diplomatic_action_id=action.id,notification_type='DIPLOMACY',created_at=action.created_at))
    return action


def decide_action(session,action_id,country_id,accept,now,*,user_id=None,dry_run=False):
    action=session.get(DiplomaticAction,action_id)
    from game.paga_ai_actor import identity_country
    if action and action.recipient_user_id is None and identity_country(session,user_id)==country_id:user_id=None
    if action is None or action.target_country_id!=country_id or action.recipient_user_id!=user_id:raise DiplomacyError('Nie znaleziono propozycji.',404)
    a,b=sorted((action.source_country_id,action.target_country_id))
    if action.kind=='JOIN_WAR':lock_countries(session,[a,b,(action.params or {}).get('enemy_id') or a])
    else:lock_pair(session,a,b)
    session.refresh(action,with_for_update=True)
    if action.status!='PENDING':raise DiplomacyError('Propozycja została już rozpatrzona lub jest nieaktualna.')
    _,states,neutral=dictionaries(session);row,relation,state,revision=pair_state(session,a,b,neutral,states['pokoj'])
    valid=party_valid(session,action.source_country_id,action.sender_user_id) and party_valid(session,action.target_country_id,action.recipient_user_id)
    if not valid or (relation,state,revision)!=(action.expected_relation_id,action.expected_state_id,action.expected_audit_id):
        if not dry_run:action.status='EXPIRED';action.decided_at=utc_now()
        return 'EXPIRED'
    if action.kind=='JOIN_WAR' and (action.params or {}).get('enemy_id') not in joinable_wars(session,action.source_country_id,action.target_country_id,now):
        if not dry_run:action.status='EXPIRED';action.decided_at=utc_now()
        return 'EXPIRED'
    if action.kind=='MINING_PERMIT':
        from game.foreign_mining import valid
        if not valid(session,action):
            if not dry_run:action.status='EXPIRED';action.decided_at=utc_now()
            return 'EXPIRED'
    if action.kind=='BASE_PERMIT':
        from game.base_permits import permit_valid
        if not permit_valid(session,action):
            if not dry_run:action.status='EXPIRED';action.decided_at=utc_now()
            return 'EXPIRED'
    if dry_run:return 'VALID'
    action.autonomy_audit_id=None
    if accept and action.kind=='JOIN_WAR':action.autonomy_audit_id=join_war(session,action,relations_by_name(session),states,neutral,now)
    elif accept and action.kind=='BASE_PERMIT':
        from game.base_permits import grant
        grant(session,action,now)
    elif accept and action.kind=='MINING_PERMIT':pass  # accepted action is the durable permit
    elif accept:
        # 16 Nov 2026: zawarcie pokoju ustawia relację „neutralne” i stan „pokój” (wcześniej relacja wojenna pozostawała).
        new_relation=action.proposed_relation_id if action.kind=='RELATION' else neutral if action.kind=='PEACE' else relation
        action.autonomy_audit_id=apply_change(session,row,a,b,new_relation,states['pokoj'] if action.kind=='PEACE' else states['zawieszeniebroni'] if action.kind=='CEASEFIRE' else state,now)
        if action.kind=='CEASEFIRE' and (action.params or {}).get('days'):
            action.params={**action.params,'until':(now+timedelta(days=int(action.params['days']))).isoformat()}
    from flask import current_app
    if action.autonomy_audit_id and current_app.config.get('AUTONOMY_ENABLED'):
        from game.autonomy_memory import link_source
        link_source(session,'audit',action.autonomy_audit_id,action.source_country_id,action.target_country_id,{'previous_relation':relation,'previous_state':state})
    action.status='ACCEPTED' if accept else 'REJECTED';action.decided_at=utc_now()
    if action.kind=='RELATION':action.params={**(action.params or {}),'decided_game_at':now.isoformat()}   # 28 Nov 2026: karencja poprawy stosunków
    if not accept:
        from game.diplomacy_news import record_rejection
        record_rejection(session,action,now)
    # 14 Nov 2026: nadawca zawsze dostaje powiadomienie o odpowiedzi (przyjęcie/odrzucenie) — także gdy odpowiada gracz albo PAGA z własnym kontem.
    if action.sender_user_id is not None and action.sender_user_id!=user_id:session.add(GameNotification(user_id=action.sender_user_id,diplomatic_action_id=action.id,notification_type='DIPLOMACY',created_at=utc_now()))
    return action.status


def relations_by_name(session):
    return {normalized(name):id for id,name in session.execute(select(DictStosunkiRelacja.relacja_id,DictStosunkiRelacja.relacja_nazwa))}


def join_war(session,action,by_name,states,neutral,now):
    """Zgoda sojusznika: stan wojny kinetycznej z wrogiem proszącego (relacja co najmniej wroga)."""
    ally,enemy=action.target_country_id,action.params['enemy_id']
    relations=dict(session.execute(select(DictStosunkiRelacja.relacja_id,DictStosunkiRelacja.relacja_nazwa)).all())
    a,b=sorted((ally,enemy));row,relation,state,_=pair_state(session,a,b,neutral,states['pokoj'])
    if normalized(relations.get(relation) or '') not in WAR_RELATIONS:relation=by_name['wrogie']
    audit=apply_change(session,row,a,b,relation,states['wojnakinetyczna'],now)
    from flask import current_app
    if current_app.config.get('AUTONOMY_ENABLED'):
        from game.autonomy_memory import link_source
        link_source(session,'audit',audit,ally,enemy,{'previous_relation':relation,'previous_state':state})
    enemy_user=session.scalar(select(GameUser.id).join(GamePlayerCountry,GamePlayerCountry.user_id==GameUser.id).where(GamePlayerCountry.panstwo_id==enemy,GameUser.is_active.is_(True)))
    if enemy_user is not None:
        session.add(GameNotification(user_id=enemy_user,notification_type='SYSTEM',created_at=utc_now(),
            system_text=f'Państwo {action.target_country_name} dołączyło do wojny po stronie państwa {action.source_country_name} i jest z Tobą w stanie wojny.'))
    return audit


def expire_unanswerable(session,now=None):
    """Propozycje do państw bez aktywnego gracza i bez autonomii (np. autonomię wyłączono po wysłaniu) nie mogą zostać
    rozpatrzone — wygasają, a nadawca dostaje powiadomienie (12 Nov 2026)."""
    from game.models import utc_now
    from game.diplomacy_models import DiplomaticAction
    rows=list(session.scalars(select(DiplomaticAction).where(DiplomaticAction.status=='PENDING',DiplomaticAction.kind.in_(['RELATION','PEACE','CEASEFIRE','JOIN_WAR','BASE_PERMIT','MINING_PERMIT'])).with_for_update()))
    expired=0
    for action in rows:
        human=session.scalar(select(GameUser.id).join(GamePlayerCountry,GamePlayerCountry.user_id==GameUser.id).where(GamePlayerCountry.panstwo_id==action.target_country_id,GameUser.is_active.is_(True)))
        if human is not None or npc_eligible(session,action.target_country_id):continue
        action.status='EXPIRED';action.decided_at=utc_now();expired+=1
        if action.sender_user_id:
            session.add(GameNotification(user_id=action.sender_user_id,notification_type='SYSTEM',created_at=utc_now(),
                system_text=f'Propozycja dla państwa {action.target_country_name} wygasła: państwo nie ma aktywnego gracza ani autonomicznego zarządzania.'))
    return expired
