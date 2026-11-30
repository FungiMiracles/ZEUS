"""Zgłaszanie błędów przez graczy (ZEUS-GAME-0002 / WYM0011–WYM0012, 30 Nov 2026).

Okno „Zgłoś błąd” (menu pod nazwą gracza) wysyła tytuł i opis do tej trasy; serwer gry przekazuje zgłoszenie do HELIOS
(POST {HELIOS_BUG_URL}, nagłówek Authorization: Bearer {HELIOS_BUG_TOKEN}). HELIOS tworzy obiekt „Błąd” z nazwą
„[UAT] Tytuł”, statusem „otwarty”, priorytetem „normalny”, „Zarejestrowano przez: Gracz” i treścią ze zgłaszającym i datą.
Dostępne na UAT i PREPROD (ENV_NAME); bez konfiguracji HELIOS przycisk jest ukryty, a trasa zwraca 503.
"""
import json
import os
import urllib.error
import urllib.request

ENVIRONMENTS = ('UAT', 'PREPROD')
MAX_TITLE = 200
MAX_DESCRIPTION = 10000


class BugReportError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def configured():
    return bool(os.environ.get('HELIOS_BUG_URL') and os.environ.get('HELIOS_BUG_TOKEN'))


def enabled(env_name):
    return env_name in ENVIRONMENTS and configured()


def clean(data):
    """Tytuł (1–200 znaków) i opis (1–10 000 znaków; podział wiersza liczony jako jeden znak)."""
    if not isinstance(data, dict):
        raise BugReportError('Nieprawidłowe zgłoszenie.')
    title = data.get('title') if isinstance(data.get('title'), str) else ''
    description = data.get('description') if isinstance(data.get('description'), str) else ''
    title = ' '.join(title.split())
    description = description.replace('\r\n', '\n').replace('\r', '\n')
    if not title:
        raise BugReportError('Podaj tytuł błędu.')
    if len(title) > MAX_TITLE:
        raise BugReportError(f'Tytuł może mieć najwyżej {MAX_TITLE} znaków.')
    if not description.strip():
        raise BugReportError('Opisz błąd.')
    if len(description) > MAX_DESCRIPTION:
        raise BugReportError(f'Opis może mieć najwyżej {MAX_DESCRIPTION} znaków.')
    return title, description


def send(env_name, title, description, player, country, game_date=None, timeout=8):
    """Wysyła zgłoszenie do HELIOS; zwraca numer błędu (np. BŁD0007)."""
    if not enabled(env_name):
        raise BugReportError('Zgłaszanie błędów jest niedostępne w tym środowisku.', 503)
    body = json.dumps({'environment': env_name, 'title': title, 'description': description, 'player': player,
                       'country': country or '', 'gameDate': game_date or ''}).encode()
    request = urllib.request.Request(os.environ['HELIOS_BUG_URL'], data=body, method='POST', headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ['HELIOS_BUG_TOKEN']})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode() or '{}').get('number') or ''
    except urllib.error.HTTPError as error:
        try:
            message = json.loads(error.read().decode() or '{}').get('error')
        except ValueError:
            message = None
        if error.code == 429:
            raise BugReportError(message or 'Za dużo zgłoszeń. Spróbuj później.', 429)
        raise BugReportError('System zgłoszeń odrzucił zgłoszenie. Spróbuj później.', 502)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        raise BugReportError('System zgłoszeń jest chwilowo niedostępny. Spróbuj później.', 502)
