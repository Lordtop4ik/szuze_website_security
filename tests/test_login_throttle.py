"""Лимит неудачных попыток входа: по IP (в том числе из X-Forwarded-For от nginx) и по аккаунту."""
from collections.abc import Iterator
from pathlib import Path

from fastapi.testclient import TestClient
import httpx
import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import webapp


@pytest.fixture
def proxied_client(tmp_path: Path) -> Iterator[TestClient]:
    """Клиент к приложению за прокси: адрес клиента берётся из X-Forwarded-For, как за nginx."""
    app = ProxyHeadersMiddleware(
        webapp.create_app(database=tmp_path / 'shop.sqlite3', cookie_secure=False),
        trusted_hosts='*',
    )
    with TestClient(app) as client:
        yield client


def failed_login(client: TestClient, username: str, headers: dict[str, str] | None = None) -> httpx.Response:
    """Отправляет форму входа с неверным паролем и возвращает ответ."""
    csrf = client.get('/api/auth/me').json()['csrf']
    return client.post(
        '/login',
        data={'username': username, 'password': 'wrong-password-1', 'csrf': csrf},
        headers=headers,
    )


def test_limit_by_ip_blocks_new_usernames(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """После 10 неудач с одного адреса блокируется вход и под новыми именами."""
    monkeypatch.setattr(webapp, 'client_ip', lambda request: '203.0.113.7')
    for i in range(10):
        assert failed_login(client, f'nobody{i}').status_code != 429
    assert failed_login(client, 'another').status_code == 429


def test_limit_by_account_uses_one_normalized_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Попытки с разным написанием имени и с разных адресов считаются одним аккаунтом."""
    # Каждый запрос приходит с нового IP, так что срабатывать может только лимит по аккаунту.
    counter = iter(range(1000))
    monkeypatch.setattr(webapp, 'client_ip', lambda request: f'198.51.100.{next(counter) % 250}')
    spellings = ['Alice', ' alice', 'ALICE ', 'alice']
    for i in range(20):
        assert failed_login(client, spellings[i % 4]).status_code != 429
    assert failed_login(client, 'aLiCe').status_code == 429
    assert failed_login(client, 'someone_else').status_code != 429


def test_app_takes_client_ip_from_proxy_header(proxied_client: TestClient) -> None:
    """За прокси лимит считается по адресу из X-Forwarded-For: другой клиент чужими попытками не блокируется."""
    first, second = {'X-Forwarded-For': '203.0.113.10'}, {'X-Forwarded-For': '203.0.113.11'}
    for i in range(10):
        assert failed_login(proxied_client, f'nobody{i}', first).status_code != 429
    assert failed_login(proxied_client, 'another', first).status_code == 429
    assert failed_login(proxied_client, 'another', second).status_code != 429
