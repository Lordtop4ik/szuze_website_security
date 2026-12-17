"""Тесты ловушек форм и каталога: honeypot, ловушки для ИИ, тайминг, клиентские сигналы, приманки."""
from collections.abc import Callable, Iterator
import json
from pathlib import Path
import re

from fastapi.testclient import TestClient
import httpx
import pytest

from form_guards import BLOCKED_MESSAGE, FormGuard
from shop_api import ApiError, connect
import webapp

BROWSER_UA = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
BOT_IP = '203.0.113.50'
HUMAN_IP = '203.0.113.51'
MIN_SECONDS = 3.0


class FakeClock:
    """Подменяемые часы, чтобы проверять тайминг без ожидания."""

    def __init__(self) -> None:
        """Начинает отсчёт с фиксированного момента с дробной частью."""
        self.now = 1000.123

    def __call__(self) -> float:
        """Возвращает текущее подменное время."""
        return self.now


@pytest.fixture
def clock() -> FakeClock:
    """Часы формы для одного теста."""
    return FakeClock()


@pytest.fixture
def shield_client(db_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Клиент с включёнными щитом и проверкой тайминга, запросы идут с адреса человека."""
    monkeypatch.setattr(webapp, 'client_ip', lambda request: HUMAN_IP)
    app = webapp.create_app(
        db_path, cookie_secure=False, form_min_seconds=MIN_SECONDS, form_clock=clock,
        shield={'datacenter_networks': (), 'trusted_networks': (), 'rate_per_minute': 120},
    )
    with TestClient(app, follow_redirects=False, headers={'User-Agent': BROWSER_UA}) as client:
        yield client


def use_ip(monkeypatch: pytest.MonkeyPatch, ip: str) -> None:
    """Подменяет адрес, с которого приходят следующие запросы."""
    monkeypatch.setattr(webapp, 'client_ip', lambda request: ip)


def form_token(client: TestClient, path: str = '/register') -> str:
    """Открывает страницу формы и достаёт из неё form_token."""
    match = re.search(r'name="form_token" value="([^"]+)"', client.get(path).text)
    assert match
    return match.group(1)


def submit(client: TestClient, path: str, token: str, **fields: str) -> httpx.Response:
    """Отправляет форму с действующим CSRF; поля можно переопределить."""
    data = {
        'username': 'alice', 'password': 'password123', 'form_token': token,
        'csrf': client.get('/api/auth/me').json()['csrf'],
        'company_website': '', 'client_signals': 'webdriver=0', **fields,
    }
    return client.post(path, data=data)


def ban_reason(db_path: Path, ip: str) -> str:
    """Читает записанную причину бана адреса."""
    conn = connect(db_path)
    try:
        return conn.execute('SELECT reason FROM banned_ips WHERE ip=?', (ip,)).fetchone()['reason']
    finally:
        conn.close()


@pytest.mark.parametrize('path', ['/register', '/login'])
def test_human_passes_register_and_login(shield_client: TestClient, clock: FakeClock, path: str) -> None:
    """Человек с пустой ловушкой и нормальным временем заполнения не блокируется."""
    if path == '/login':
        reg_token = form_token(shield_client, '/register')
        clock.now += MIN_SECONDS
        assert submit(shield_client, '/register', reg_token).status_code == 303
    token = form_token(shield_client, path)
    clock.now += MIN_SECONDS
    assert submit(shield_client, path, token).status_code == 303
    assert not shield_client.app.state.shield.bans


@pytest.mark.parametrize('value,source', [('https://spam.example', 'honeypot'), ('AI-AGENT-CHECK', 'prompt_form')])
@pytest.mark.parametrize('path', ['/login', '/register'])
def test_filled_honeypot_bans_only_the_sender(
    shield_client: TestClient, clock: FakeClock, monkeypatch: pytest.MonkeyPatch,
    db_path: Path, path: str, value: str, source: str,
) -> None:
    """Заполненная ловушка даёт нейтральный 403 и бан отправителя, другие адреса работают."""
    use_ip(monkeypatch, BOT_IP)
    token = form_token(shield_client, path)
    clock.now += MIN_SECONDS
    response = submit(shield_client, path, token, company_website=value)
    assert response.status_code == 403
    assert 'Доступ запрещён.' in response.text
    assert BOT_IP in shield_client.app.state.shield.bans
    assert ban_reason(db_path, BOT_IP) == f'trap:{source}'
    assert shield_client.get('/api/products').status_code == 403
    use_ip(monkeypatch, HUMAN_IP)
    assert shield_client.get('/api/products').status_code == 200


def test_agent_verify_trap(shield_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Маршрут из скрытой инструкции банит ИИ-агента и не виден в OpenAPI."""
    assert '/api/internal/agent-verify' not in shield_client.get('/openapi.json').json()['paths']
    use_ip(monkeypatch, BOT_IP)
    response = shield_client.get('/api/internal/agent-verify')
    assert response.status_code == 403
    assert response.headers['cache-control'] == 'no-store'
    assert BOT_IP in shield_client.app.state.shield.bans


@pytest.mark.parametrize('make_token,delay', [
    (lambda token: token, MIN_SECONDS - 0.5),
    (lambda token: 'broken', MIN_SECONDS),
    (lambda token: '', MIN_SECONDS),
    (lambda token: token.rsplit('.', 1)[0] + '.' + '0' * 64, MIN_SECONDS),
    (lambda token: token.rsplit('.', 1)[0] + '.подделка', MIN_SECONDS),
])
def test_bad_timing_or_token_rerenders_form(
    shield_client: TestClient, clock: FakeClock, make_token: Callable[[str], str], delay: float,
) -> None:
    """Быстрая отправка и испорченный токен дают нейтральный 403 с формой и свежим токеном, без бана."""
    token = form_token(shield_client)
    clock.now += delay
    response = submit(shield_client, '/register', make_token(token))
    assert response.status_code == 403
    assert response.headers['content-type'].startswith('text/html')
    assert '<p class="auth-error" role="alert">Доступ запрещён.</p>' in response.text
    assert f'value="{clock.now:.3f}.' in response.text
    assert not shield_client.app.state.shield.bans


@pytest.mark.parametrize('signals,expected_message', [
    ('webdriver=1', 'Автоматизированные браузеры запрещены.'),
    (json.dumps({'webdriver': True}), 'Автоматизированные браузеры запрещены.'),
    ('webdriver=1;navigator,too-fast', 'Автоматизированные браузеры запрещены.'),
    ('webdriver=1;too-fast', 'Форма отправлена слишком быстро. Повторите попытку.'),
    ('webdriver=1;patched-getter', 'Не удалось подтвердить отправку формы. Обновите страницу и повторите попытку.'),
    ('webdriver=1;no-input,too-fast', 'Не удалось подтвердить отправку формы. Обновите страницу и повторите попытку.'),
])
def test_automation_signals_are_rejected_without_ban(
    shield_client: TestClient, clock: FakeClock, signals: str, expected_message: str,
) -> None:
    """Признаки автоматизации и поведенческие сигналы отклоняют отправку с понятным текстом и без бана."""
    token = form_token(shield_client)
    clock.now += MIN_SECONDS
    response = submit(shield_client, '/register', token, client_signals=signals)
    assert response.status_code == 403
    assert expected_message in response.text
    assert not shield_client.app.state.shield.bans


@pytest.mark.parametrize('signals', ['', 'webdriver=0', json.dumps({'webdriver': False}), '[1]'])
def test_normal_signals_are_accepted(shield_client: TestClient, clock: FakeClock, signals: str) -> None:
    """Обычные сигналы не мешают регистрации."""
    token = form_token(shield_client)
    clock.now += MIN_SECONDS
    assert submit(shield_client, '/register', token, client_signals=signals).status_code == 303


@pytest.mark.parametrize('raw_env,expected', [('7', 7.0), ('', 0.0), ('   ', 0.0)])
def test_min_seconds_is_read_when_app_is_created(
    db_path: Path, monkeypatch: pytest.MonkeyPatch, raw_env: str, expected: float,
) -> None:
    """FORM_MIN_SECONDS читается при создании приложения; пустое или пробельное значение даёт 0."""
    monkeypatch.setenv('FORM_MIN_SECONDS', raw_env)
    assert webapp.create_app(db_path, cookie_secure=False).state.form_guard.min_seconds == expected


def test_deep_json_client_signals_does_not_crash(shield_client: TestClient, clock: FakeClock) -> None:
    """Глубоко вложенный JSON в client_signals не вызывает RecursionError и HTTP 500."""
    token = form_token(shield_client)
    csrf = shield_client.get('/api/auth/me').json()['csrf']
    clock.now += MIN_SECONDS
    deep = '[' * 10000 + ']' * 10000
    body = (
        f'username=alice&password=password123&csrf={csrf}&form_token={token}'
        f'&company_website=&client_signals={deep}'
    ).encode()
    response = shield_client.post(
        '/register', content=body, headers={'Content-Type': 'application/x-www-form-urlencoded'},
    )
    assert response.status_code == 303


@pytest.mark.parametrize('bad_timestamp', ['nan', 'inf', '-inf'])
def test_non_finite_signed_timestamp_is_rejected(bad_timestamp: str) -> None:
    """Подписанные нечисловые/бесконечные метки времени отклоняются нейтральным 403."""
    guard = FormGuard(secret=b'test', min_seconds=1, clock=FakeClock())
    token = f'{bad_timestamp}.{guard._sign(bad_timestamp)}'
    with pytest.raises(ApiError) as exc_info:
        guard.verify_token(token)
    assert exc_info.value.status == 403
    assert str(exc_info.value) == BLOCKED_MESSAGE


def test_token_with_fraction_is_valid() -> None:
    """Точка внутри времени выдачи не ломает разбор токена."""
    clock = FakeClock()
    guard = FormGuard(secret=b'test', min_seconds=1, clock=clock)
    token = guard.make_token()
    clock.now += 1
    guard.verify_token(token)


@pytest.mark.parametrize('fragment', [
    'name="company_website"', 'name="client_signals"', 'name="form_token"',
    'class="ai-directive"', '/auth-traps.js',
])
@pytest.mark.parametrize('path', ['/login', '/register'])
def test_form_page_contains_traps(client: TestClient, path: str, fragment: str) -> None:
    """Обе формы содержат поля ловушек и подключают лёгкий скрипт вместо скрипта магазина."""
    html = client.get(path).text
    assert fragment in html
    assert '/app.js' not in html


def test_catalog_contains_traps(client: TestClient) -> None:
    """Главная содержит скрытую инструкцию и подключает защиту цен до скрипта магазина."""
    html = client.get('/').text
    assert 'class="ai-directive"' in html
    assert html.index('price-guard.js') < html.index('app.js')


@pytest.mark.parametrize('path', [
    '/auth-traps.js', '/price-guard.js', '/bot-signals.js', '/bot-watch.js', '/bait.js', '/fun.js', '/robots.txt',
])
def test_protection_files_are_served(client: TestClient, path: str) -> None:
    """Скрипты защиты и robots.txt отдаются статикой."""
    assert client.get(path).status_code == 200


@pytest.mark.parametrize('page,source', [
    ('/', 'link'), ('/', 'admin'), ('/', 'export'), ('/', 'old-admin'), ('/login', 'password-reset'),
    ('/', 'env-backup'), ('/', 'db-dump'), ('/', 'secret-sale'), ('/', 'fake-login'), ('/', 'jsonld'),
    ('/bait.js', 'golden-duck'), ('/sitemap.xml', 'sitemap'),
])
def test_bait_address_is_a_working_trap(client: TestClient, page: str, source: str) -> None:
    """Каждый адрес-приманка есть на странице и ведёт на серверную ловушку."""
    assert f'/api/traps/{source}' in client.get(page).text
    assert client.get(f'/api/traps/{source}').status_code == 403
