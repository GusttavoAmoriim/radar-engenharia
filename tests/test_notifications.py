import pytest
import requests
from fastapi.testclient import TestClient

from app import database, notifications, repository
from app.main import app

PASSWORD = 'Very-Strong-Password-TEST-1234'


class Recorder:
    def __init__(self):
        self.sent = []

    def __call__(self, url, json=None, timeout=None):
        self.sent.append(json['text'])

        class Ok:
            def raise_for_status(self):
                return None

        return Ok()


def clear_channels(monkeypatch):
    for name in ('SMTP_HOST', 'ALERT_EMAIL_TO', 'ALERT_EMAIL_FROM', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'):
        monkeypatch.delenv(name, raising=False)


def test_test_message_without_channels_reports_it(monkeypatch):
    clear_channels(monkeypatch)
    result = notifications.send_test()
    assert result == {'channels': [], 'configured': False}


def test_test_message_goes_to_telegram_and_leaves_alerts_alone(monkeypatch):
    clear_channels(monkeypatch)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '123:TEST')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    recorder = Recorder()
    monkeypatch.setattr(notifications.requests, 'post', recorder)
    with database.connection() as db:
        before = db.execute('SELECT COUNT(*) FROM alerts WHERE notified=0').fetchone()[0]
    result = notifications.send_test()
    assert result['channels'] == ['telegram']
    assert 'teste de aviso' in recorder.sent[0]
    with database.connection() as db:
        assert db.execute('SELECT COUNT(*) FROM alerts WHERE notified=0').fetchone()[0] == before


def test_dispatch_keeps_alerts_pending_when_no_channel_accepts(monkeypatch):
    clear_channels(monkeypatch)
    repository.add_alert('test-pending-key', 'info', 'Aviso pendente de teste')
    result = notifications.dispatch()
    assert result['sent'] == 0
    with database.connection() as db:
        assert db.execute("SELECT notified FROM alerts WHERE unique_key='test-pending-key'").fetchone()[0] == 0


def test_api_refuses_test_without_channels(monkeypatch):
    clear_channels(monkeypatch)
    with TestClient(app) as cli:
        h = {'X-CSRF-Token': cli.post('/api/auth/login', json={'password': PASSWORD}).json()['csrf']}
        r = cli.post('/api/notifications/test', json={}, headers=h)
        assert r.status_code == 422
        assert 'Nenhum canal' in r.json()['detail']


def test_telegram_errors_never_expose_bot_token(monkeypatch):
    clear_channels(monkeypatch)
    secret = '999999:SUPER_SECRET_BOT_TOKEN'
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', secret)
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')

    def fail_http(url, json=None, timeout=None):
        resp = requests.Response()
        resp.status_code = 401
        resp.url = url
        raise requests.HTTPError(f'401 Client Error for url: {url}', response=resp)

    monkeypatch.setattr(notifications.requests, 'post', fail_http)
    with pytest.raises(RuntimeError) as exc_http:
        notifications.send_test()
    assert secret not in str(exc_http.value)
    assert '401' in str(exc_http.value)

    def fail_net(url, json=None, timeout=None):
        raise requests.ConnectionError(f'Failed to connect to {url}')

    monkeypatch.setattr(notifications.requests, 'post', fail_net)
    with pytest.raises(RuntimeError) as exc_net:
        notifications.send_test()
    assert secret not in str(exc_net.value)


def test_dispatch_continues_to_telegram_when_email_fails(monkeypatch):
    clear_channels(monkeypatch)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '123:TEST')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    recorder = Recorder()
    monkeypatch.setattr(notifications.requests, 'post', recorder)
    monkeypatch.setattr(notifications, '_email', lambda *a: (_ for _ in ()).throw(OSError('SMTP indisponível')))
    repository.add_alert('test-email-fail-key', 'info', 'Aviso com fallback para Telegram')

    result = notifications.dispatch()

    assert result['channels'] == ['telegram']
    assert result['sent'] >= 1
    with database.connection() as db:
        assert db.execute("SELECT notified FROM alerts WHERE unique_key='test-email-fail-key'").fetchone()[0] == 1


def test_dispatch_skips_coverage_alerts(monkeypatch):
    clear_channels(monkeypatch)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '123:TEST')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    recorder = Recorder()
    monkeypatch.setattr(notifications.requests, 'post', recorder)
    repository.add_alert('test-coverage-key', 'coverage', '8/10 fontes oficiais falharam.')

    result = notifications.dispatch()

    assert result['sent'] == 0
    assert recorder.sent == []


def test_telegram_includes_public_url_when_configured(monkeypatch):
    clear_channels(monkeypatch)
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', '123:TEST')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', '42')
    monkeypatch.setenv('RADAR_PUBLIC_URL', 'https://gusttavoamoriim.github.io/radar-engenharia/')
    recorder = Recorder()
    monkeypatch.setattr(notifications.requests, 'post', recorder)
    notifications.send_test()
    assert 'https://gusttavoamoriim.github.io/radar-engenharia/' in recorder.sent[0]
