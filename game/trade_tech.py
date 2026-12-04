"""Technologie w handlu (4 Dec 2026, ZEUS-GAME-0005 / WYM0041–WYM0042).

- WYM0041: państwo może kupić (oferta, zapotrzebowanie, odpowiedź na zapotrzebowanie) tylko towar, którego wydobycie
  albo produkcję umożliwiają jego rozwinięte technologie: surowiec — technologia kopalni (MINE_RULES), wyrób — technologia
  fabryki, która go wytwarza (FACTORIES; np. wyrzutnie — rakiety krótkiego zasięgu), amunicja przeciwrakietowa —
  technologia amunicji, rakiety z głowicą nuklearną — technologia „Rakieta z głowicą nuklearną”. Dotyczy graczy i PAGA2.
- WYM0042: rakiety z głowicą nuklearną są towarem; wystawić je (oferta lub odpowiedź na zapotrzebowanie) może wyłącznie
  hegemon (game.geopolitics), kupić — tylko państwo z technologią broni nuklearnej (reguła WYM0041).
"""
from functools import lru_cache
from game.industry_catalog import MINE_RULES,FACTORIES,TECHNOLOGIES

NUCLEAR='nuclear_missiles'
NUCLEAR_LABEL='Rakiety z głowicą nuklearną'
NUCLEAR_ICON='BROŃ ATOMOWA.svg'


@lru_cache(maxsize=None)
def required_technology(code):
    """Klucz technologii potrzebnej do zakupu towaru `code` (None — towar bez wymagań)."""
    if code in MINE_RULES:return MINE_RULES[code][1]
    for factory in FACTORIES.values():
        for level in factory['levels']:
            if level['product']==code and level['technologies']:return level['technologies'][0]
    return None


def technology_label(key):
    return TECHNOLOGIES.get(key,{}).get('label',key)


def missing_technology(session,country_id,code):
    """Nazwa brakującej technologii, bez której państwo nie może kupić towaru (None — zakup dozwolony)."""
    key=required_technology(code)
    if key is None:return None
    from game.industry_service import researched
    return None if researched(session,country_id,key) else technology_label(key)


def purchase_problem(session,country_id,cargo):
    """Tekst błędu albo None — zakup ładunku przez państwo `country_id` (WYM0041)."""
    for code in sorted(cargo or {}):
        missing=missing_technology(session,country_id,code)
        if missing:return f'Państwo nie rozwinęło technologii „{missing}” potrzebnej do wydobycia lub produkcji tego towaru — nie może go kupić.'
    return None


def acquirable(session,country_id,codes):
    """{kod: None (można kupić) albo nazwa brakującej technologii}."""
    from game.industry_service import researched
    cache={}
    result={}
    for code in codes:
        key=required_technology(code)
        if key is None:result[code]=None;continue
        if key not in cache:cache[key]=researched(session,country_id,key)
        result[code]=None if cache[key] else technology_label(key)
    return result


def is_hegemon(session,country_id):
    from game.geopolitics import status_of
    from game.governance import controller_id
    return status_of(session,controller_id(session,country_id) or country_id)=='hegemon'


def sale_problem(session,country_id,cargo):
    """Tekst błędu albo None — wystawienie ładunku na sprzedaż (WYM0042 b: broń nuklearną oferuje tylko hegemon)."""
    if NUCLEAR in (cargo or {}) and not is_hegemon(session,country_id):
        return 'Rakiety z głowicą nuklearną może oferować wyłącznie państwo o statusie hegemona.'
    return None
