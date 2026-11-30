"""ZEUS-GAME-0002 (30 Nov 2026): zgłaszanie błędów przez graczy → HELIOS."""
import io
import json
import os
import urllib.error
from unittest.mock import patch
from game_features_support import FeatureTestCase
from game.account import account_bp
from game import bug_reports
from test_game_military import NOW

ENV = {'HELIOS_BUG_URL': 'http://127.0.0.1:5011/api/bugs', 'HELIOS_BUG_TOKEN': 'tok'}


class FakeResponse(io.BytesIO):
    def __enter__(self): return self
    def __exit__(self, *a): return False


class BugReportTests(FeatureTestCase):
    def setUp(self):
        super().setUp()
        self.app.config.update(ENV_NAME='UAT')
        self.app.register_blueprint(account_bp)
        env = patch.dict(os.environ, ENV); env.start(); self.addCleanup(env.stop)
        clock = patch('game.finance_service.game_now', return_value=NOW); clock.start(); self.addCleanup(clock.stop)
        with self.client.session_transaction() as session:
            session.update(game_user_id=1, game_csrf_token='token')

    def report(self, csrf='token', **data):
        payload = {'title': 'Mapa się nie ładuje', 'description': 'Opis\r\nbłędu'}
        payload.update(data)
        return self.client.post('/game/konto/zglos-blad', json=payload, headers={'X-CSRF-Token': csrf})

    def test_report_is_sent_to_helios_with_player_and_environment(self):
        calls = []
        def urlopen(request, timeout):
            calls.append((request.full_url, dict(request.header_items()), json.loads(request.data), timeout))
            return FakeResponse(json.dumps({'number': 'BŁD0007'}).encode())
        with patch('urllib.request.urlopen', urlopen):
            response = self.report()
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json['number'], 'BŁD0007')
        self.assertIn('BŁD0007', response.json['message'])
        url, headers, body, timeout = calls[0]
        self.assertEqual(url, ENV['HELIOS_BUG_URL'])
        self.assertEqual(headers['Authorization'], 'Bearer tok')
        self.assertEqual((body['environment'], body['title'], body['description']), ('UAT', 'Mapa się nie ładuje', 'Opis\nbłędu'))
        self.assertTrue(body['player'])
        self.assertTrue(body['gameDate'])

    def test_csrf_login_and_validation(self):
        with patch('urllib.request.urlopen') as urlopen:
            self.assertEqual(self.report(csrf='zly').status_code, 403)
            self.assertEqual(self.report(title='  ').status_code, 400)
            self.assertEqual(self.report(description='').status_code, 400)
            self.assertEqual(self.report(title='x' * 201).status_code, 400)
            self.assertEqual(self.report(description='x' * 10001).status_code, 400)
            urlopen.assert_not_called()
        with self.client.session_transaction() as session:
            session.pop('game_user_id')
        self.assertEqual(self.report().status_code, 401)

    def test_disabled_outside_uat_preprod_and_without_configuration(self):
        self.app.config['ENV_NAME'] = 'PROD'
        self.assertEqual(self.report().status_code, 503)
        self.assertFalse(bug_reports.enabled('PROD'))
        self.assertTrue(bug_reports.enabled('PREPROD'))
        with patch.dict(os.environ, {'HELIOS_BUG_TOKEN': ''}):
            self.assertFalse(bug_reports.enabled('UAT'))

    def test_helios_errors_are_reported_to_player(self):
        def limited(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 429, 'limit', {}, io.BytesIO(json.dumps({'error': 'Możesz zgłosić najwyżej 5 błędów na godzinę.'}).encode()))
        with patch('urllib.request.urlopen', limited):
            response = self.report()
        self.assertEqual(response.status_code, 429); self.assertIn('5 błędów', response.json['error'])
        with patch('urllib.request.urlopen', side_effect=urllib.error.URLError('down')):
            response = self.report()
        self.assertEqual(response.status_code, 502); self.assertIn('niedostępny', response.json['error'])

    def test_context_flag(self):
        with self.app.test_request_context():
            self.assertTrue(account_bp_context()['bug_report_enabled'])
            self.app.config['ENV_NAME'] = 'PROD'
            self.assertFalse(account_bp_context()['bug_report_enabled'])


def account_bp_context():
    from game.account import bug_report_context
    return bug_report_context()
