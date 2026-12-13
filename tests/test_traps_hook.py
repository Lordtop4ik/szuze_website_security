"""Тесты точки стыковки для подкоманды «Ловушки для ИИ и Формы» (`traps.py` и `/api/traps/{source}`)."""
from collections.abc import Iterator, Mapping
from pathlib import Path

from fastapi import Request
from fastapi.testclient import TestClient
import pytest

from shop_api import ApiError
import traps
import webapp

BROWSER_UA = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)


@pytest.fixture
def shielded_client(db_path: Path) -> Iterator[TestClient]:
    """Открывает TestClient с включённым сетевым щитом и браузерным User-Agent."""
    app = webapp.create_app(
        db_path,
        cookie_secure=False,
        shield={'datacenter_networks': (), 'trusted_networks': (), 'rate_per_minute': 120},
    )
    with TestClient(app, follow_redirects=False, headers={'User-Agent': BROWSER_UA}) as test_client:
        yield test_client


def set_ip(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    """Подменяет определяемый приложением IP-адрес клиента."""
    monkeypatch.setattr(webapp, 'client_ip', lambda request: ip)


@pytest.mark.parametrize('method,source', [('GET', 'prompt'), ('POST', 'headless')])
def test_trap_endpoint_bans_sender_ip(
    shielded_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    source: str,
) -> None:
    """Обращение к GET/POST /api/traps/{source} возвращает 403 и банит только IP отправителя."""
    bot_ip = '203.0.113.90'
    human_ip = '203.0.113.91'
    set_ip(monkeypatch, bot_ip)

    response = shielded_client.request(method, f'/api/traps/{source}')
    assert response.status_code == 403
    assert response.headers['cache-control'] == 'no-store'
    assert bot_ip in shielded_client.app.state.shield.bans
    assert shielded_client.get('/api/products').status_code == 403

    set_ip(monkeypatch, human_ip)
    assert shielded_client.get('/api/products').status_code == 200


def test_trap_endpoint_is_safe_when_shield_disabled(client: TestClient) -> None:
    """При выключенном щите (SHIELD_ENABLED=0) маршрут ловушки всё равно безопасно возвращает 403."""
    response = client.get('/api/traps/prompt')
    assert response.status_code == 403
    assert client.get('/api/products').status_code == 200


@pytest.mark.parametrize('bad_source', ['UPPER', 'a' * 33, 'bad.name'])
def test_trap_endpoint_rejects_invalid_source(client: TestClient, bad_source: str) -> None:
    """Некорректный идентификатор ловушки возвращает 404."""
    assert client.get(f'/api/traps/{bad_source}').status_code == 404


def test_trap_endpoint_is_hidden_from_openapi(client: TestClient) -> None:
    """Маршрут /api/traps/{source} не публикуется в схеме OpenAPI."""
    paths = client.get('/openapi.json').json()['paths']
    assert '/api/traps/{source}' not in paths


@pytest.mark.parametrize('path', ['/login', '/register'])
def test_auth_form_hook_runs_after_csrf_and_can_ban(
    shielded_client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    """Хук traps.check_auth_form вызывается при отправке /login и /register и может банить бота."""
    bot_ip = '203.0.113.92'
    set_ip(monkeypatch, bot_ip)
    csrf = shielded_client.get('/api/auth/me').json()['csrf']

    def fake_honeypot(request: Request, form_data: Mapping[str, str], *, ip: str) -> None:
        """Имитирует срабатывание CSS-honeypot в форме."""
        if form_data.get('website'):
            traps.trigger_trap(request, ip=ip, source='honeypot')
            raise ApiError(403, 'Доступ запрещён.')

    monkeypatch.setattr(traps, 'check_auth_form', fake_honeypot)
    response = shielded_client.post(path, data={
        'username': 'botuser',
        'password': 'password123',
        'csrf': csrf,
        'website': 'https://spam.example',
    })
    assert response.status_code == 403
    assert bot_ip in shielded_client.app.state.shield.bans
    assert shielded_client.get('/api/products').status_code == 403


def test_form_context_hook_is_called_for_auth_pages(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Хук traps.form_context вызывается при отрисовке GET /login и GET /register."""
    called: list[str] = []

    def fake_context(request: Request) -> dict[str, str]:
        """Фиксирует путь, для которого запрошен контекст формы."""
        called.append(request.url.path)
        return {}

    monkeypatch.setattr(traps, 'form_context', fake_context)
    assert client.get('/login').status_code == 200
    assert client.get('/register').status_code == 200
    assert called == ['/login', '/register']
