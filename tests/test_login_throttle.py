"""Лимит неудачных попыток входа: по IP (в том числе из X-Forwarded-For от nginx) и по аккаунту."""
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import webapp


def failed_login(client, username, headers=None):
    csrf = client.get('/api/auth/me').json()['csrf']
    return client.post(
        '/login',
        data={'username': username, 'password': 'wrong-password-1', 'csrf': csrf},
        headers=headers,
    )


def test_limit_by_ip_blocks_new_usernames(client, monkeypatch):
    monkeypatch.setattr(webapp, 'client_ip', lambda request: '203.0.113.7')
    for i in range(10):
        assert failed_login(client, f'nobody{i}').status_code != 429
    assert failed_login(client, 'another').status_code == 429


def test_limit_by_account_uses_one_normalized_key(client, monkeypatch):
    # Каждый запрос приходит с нового IP, так что срабатывать может только лимит по аккаунту.
    counter = iter(range(1000))
    monkeypatch.setattr(webapp, 'client_ip', lambda request: f'198.51.100.{next(counter) % 250}')
    spellings = ['Alice', ' alice', 'ALICE ', 'alice']
    for i in range(20):
        assert failed_login(client, spellings[i % 4]).status_code != 429
    assert failed_login(client, 'aLiCe').status_code == 429
    assert failed_login(client, 'someone_else').status_code != 429


def test_app_takes_client_ip_from_proxy_header(tmp_path):
    # Так приложение видит запросы за nginx: uvicorn с proxy_headers подменяет client.host.
    app = ProxyHeadersMiddleware(
        webapp.create_app(database=tmp_path / 'shop.sqlite3', cookie_secure=False),
        trusted_hosts='*',
    )
    first, second = {'X-Forwarded-For': '203.0.113.10'}, {'X-Forwarded-For': '203.0.113.11'}
    with TestClient(app) as client:
        for i in range(10):
            assert failed_login(client, f'nobody{i}', first).status_code != 429
        assert failed_login(client, 'another', first).status_code == 429
        # Другой клиент за тем же nginx не блокируется чужими попытками.
        assert failed_login(client, 'another', second).status_code != 429
