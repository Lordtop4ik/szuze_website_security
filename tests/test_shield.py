"""Сетевой щит в приложении (shield.py): IP дата-центров, User-Agent, лимит запросов в минуту.

IP подменяется через monkeypatch (webapp.client_ip), заголовки передаются в запросе.
"""
from collections.abc import Callable, Iterator
import ipaddress
from pathlib import Path
import re
import sqlite3
from typing import Any

from fastapi.testclient import TestClient
import pytest
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import shield
import webapp

ROOT = Path(__file__).resolve().parent.parent
BROWSER = {'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
                         'Chrome/124.0 Safari/537.36'}
DATACENTER = [ipaddress.ip_network('34.80.0.0/15'), ipaddress.ip_network('2600:1900::/35')]

# Те же строки лежат в tests/compose/test_nginx_shield.py: общего модуля у тестов нет.
BROWSER_AGENTS = {
    'chrome-windows': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/131.0.0.0 Safari/537.36',
    'chrome-macos': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/131.0.0.0 Safari/537.36',
    'chrome-android': 'Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) '
                      'Chrome/131.0.0.0 Mobile Safari/537.36',
    'firefox-windows': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0',
    'firefox-macos': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:133.0) Gecko/20100101 Firefox/133.0',
    'safari-macos': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) '
                    'Version/17.6 Safari/605.1.15',
    'safari-ios': 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 '
                  '(KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1',
    'edge-windows': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
                    'Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0',
}


class Clock:
    """Управляемые часы: время меняется только вручную, поэтому лимит в минуту проверяется без ожидания."""

    def __init__(self) -> None:
        """Начинает с произвольного момента."""
        self.now = 1000.0

    def __call__(self) -> float:
        """Возвращает текущее «время»."""
        return self.now


@pytest.fixture(autouse=True)
def isolated_shield_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Отвязывает тесты от окружения и от сгенерированного списка дата-центров в nginx/."""
    no_list = tmp_path / 'нет-списка.conf'
    monkeypatch.delenv('SHIELD_ENABLED', raising=False)
    monkeypatch.setenv('SHIELD_DATACENTER_FILE', str(no_list))
    monkeypatch.setenv('SHIELD_TRUSTED_FILE', str(no_list))


@pytest.fixture
def make_client(tmp_path: Path) -> Iterator[Callable[..., TestClient]]:
    """Фабрика клиентов к приложению с включённым щитом; параметры щита передаются именованными аргументами."""
    clients: list[TestClient] = []

    def make(**options: Any) -> TestClient:
        """Создаёт приложение и клиента; без аргументов щит работает с настройками по умолчанию."""
        app = webapp.create_app(database=tmp_path / 'shop.sqlite3', cookie_secure=False,
                                shield=options or True)
        client = TestClient(app, headers=BROWSER)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def plain_client(tmp_path: Path) -> Iterator[TestClient]:
    """Клиент к приложению без щита (настройки по умолчанию)."""
    with TestClient(webapp.create_app(database=tmp_path / 'shop.sqlite3', cookie_secure=False)) as client:
        yield client


@pytest.fixture
def proxied_client(tmp_path: Path) -> Iterator[TestClient]:
    """Клиент к приложению со щитом за прокси: адрес клиента берётся из X-Forwarded-For, как за nginx."""
    app = ProxyHeadersMiddleware(
        webapp.create_app(database=tmp_path / 'shop.sqlite3', cookie_secure=False,
                          shield={'datacenter_networks': DATACENTER}),
        trusted_hosts='*',
    )
    with TestClient(app, headers=BROWSER) as client:
        yield client


def set_ip(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    """Подменяет адрес клиента, который видит приложение."""
    monkeypatch.setattr(webapp, 'client_ip', lambda request: address)


def test_browser_request_passes(make_client: Callable[..., TestClient]) -> None:
    """Обычный браузер проходит щит."""
    assert make_client().get('/api/products').status_code == 200


def test_shield_is_off_by_default(plain_client: TestClient) -> None:
    """Без SHIELD_ENABLED щит выключен: запрос с User-Agent curl проходит."""
    assert plain_client.get('/api/products', headers={'User-Agent': 'curl/8.5.0'}).status_code == 200


@pytest.mark.parametrize('agent', [
    'curl/8.5.0', 'python-requests/2.31.0', 'Wget/1.21.4', 'Go-http-client/1.1', 'Scrapy/2.11',
    'sqlmap/1.7', 'Mozilla/5.0 HeadlessChrome/124.0', 'AhrefsBot/7.0', '',
])
def test_tools_and_empty_user_agent_are_blocked(make_client: Callable[..., TestClient], agent: str) -> None:
    """Утилиты, сканеры, сборщики контента и пустой User-Agent получают 403."""
    response = make_client().get('/api/products', headers={'User-Agent': agent})
    assert response.status_code == 403
    assert 'User-Agent' in response.json()['error']


def test_datacenter_ip_is_blocked_and_others_pass(make_client: Callable[..., TestClient],
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """Адреса из списка дата-центров (IPv4, IPv6, IPv4 в IPv6) блокируются, остальные проходят."""
    client = make_client(datacenter_networks=DATACENTER)
    for address in ('34.80.0.5', '34.81.255.255', '2600:1900::1', '::ffff:34.80.0.5'):
        set_ip(monkeypatch, address)
        response = client.get('/api/products')
        assert response.status_code == 403, address
        assert 'дата-центра' in response.json()['error']
    for address in ('34.82.0.1', '203.0.113.9', '2600:1901::1'):
        set_ip(monkeypatch, address)
        assert client.get('/api/products').status_code == 200, address


def test_trusted_ip_skips_all_checks(make_client: Callable[..., TestClient],
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """Доверенный адрес проходит даже из списка дата-центров и с User-Agent curl."""
    trusted = [ipaddress.ip_network('34.80.0.0/24')]
    client = make_client(datacenter_networks=DATACENTER, trusted_networks=trusted)
    set_ip(monkeypatch, '34.80.0.10')
    assert client.get('/api/products', headers={'User-Agent': 'curl/8.5.0'}).status_code == 200
    set_ip(monkeypatch, '34.80.1.10')
    assert client.get('/api/products').status_code == 403


def test_rate_limit_per_minute(make_client: Callable[..., TestClient], monkeypatch: pytest.MonkeyPatch) -> None:
    """Четвёртый запрос за минуту получает 429 с Retry-After; другой адрес не затронут, через минуту лимит снят."""
    clock = Clock()
    client = make_client(rate_per_minute=3, clock=clock)
    set_ip(monkeypatch, '203.0.113.20')
    assert [client.get('/api/products').status_code for _ in range(3)] == [200, 200, 200]
    blocked = client.get('/api/products')
    assert blocked.status_code == 429
    assert blocked.headers['Retry-After'] == '60'
    set_ip(monkeypatch, '203.0.113.21')            # другой адрес лимитом не затронут
    assert client.get('/api/products').status_code == 200
    set_ip(monkeypatch, '203.0.113.20')
    clock.now += 61                                # окно в минуту прошло
    assert client.get('/api/products').status_code == 200


def test_blocked_requests_do_not_use_up_the_rate_limit(make_client: Callable[..., TestClient],
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Запросы, отсеянные по User-Agent, не расходуют лимит частоты."""
    client = make_client(rate_per_minute=2, clock=Clock())
    set_ip(monkeypatch, '203.0.113.30')
    for _ in range(5):
        assert client.get('/api/products', headers={'User-Agent': 'curl/8.5.0'}).status_code == 403
    assert client.get('/api/products').status_code == 200


def test_app_takes_client_ip_from_proxy_header(proxied_client: TestClient) -> None:
    """За прокси щит видит адрес из X-Forwarded-For: дата-центр блокируется, обычный адрес проходит."""
    assert proxied_client.get('/api/products', headers={'X-Forwarded-For': '34.80.0.9'}).status_code == 403
    assert proxied_client.get('/api/products', headers={'X-Forwarded-For': '203.0.113.5'}).status_code == 200


def test_ua_patterns_match_nginx() -> None:
    """Шаблоны User-Agent в shield.py совпадают с картой $bad_ua в nginx/shield.conf."""
    config = (ROOT / 'nginx' / 'shield.conf').read_text(encoding='utf-8')
    block = re.search(r'map \$http_user_agent \$bad_ua \{(.*?)\n\}', config, re.S).group(1)
    assert tuple(re.findall(r'"~\*(.*?)"\s+1;', block, re.S)) == shield.BAD_UA_PATTERNS


def test_load_networks_reads_nginx_geo_format(tmp_path: Path) -> None:
    """Файл в формате nginx geo читается: комментарии и мусор пропускаются, одиночный адрес становится /32."""
    path = tmp_path / 'ips.conf'
    path.write_text('# комментарий\n3.5.140.0/22 1;\n198.51.100.7 1;  # один адрес\n2600:1f00::/24 1;\nмусор 1;\n',
                    encoding='utf-8')
    networks = shield.load_networks(path)
    assert [str(network) for network in networks] == ['3.5.140.0/22', '198.51.100.7/32', '2600:1f00::/24']
    assert shield.load_networks(tmp_path / 'нет-файла.conf') == []
    members = shield.NetworkSet(networks)
    assert ipaddress.ip_address('3.5.141.1') in members
    assert ipaddress.ip_address('3.5.144.1') not in members


@pytest.mark.parametrize('agent', BROWSER_AGENTS.values(), ids=BROWSER_AGENTS.keys())
def test_real_browsers_are_never_blocked(make_client: Callable[..., TestClient], agent: str) -> None:
    """Позитивная матрица: настоящие браузеры (Chrome, Firefox, Safari, Edge) не дают ложных срабатываний."""
    assert make_client().get('/api/products', headers={'User-Agent': agent}).status_code == 200


def ban(client: TestClient, ip: str, ttl_seconds: float | None = None) -> None:
    """Банит адрес через колбэк в app.state, как это сделают ловушки форм."""
    client.app.state.ban_ip(ip, 'тест', ttl_seconds)


def test_temporary_ban_expires_by_clock(make_client: Callable[..., TestClient],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Временный бан действует до конца срока и снимается по часам, без ожидания."""
    clock = Clock()
    client = make_client(clock=clock, wall_clock=clock)
    ban(client, '203.0.113.60', ttl_seconds=30)
    set_ip(monkeypatch, '203.0.113.60')
    response = client.get('/api/products')
    assert response.status_code == 403
    assert 'заблокирован' in response.json()['error']
    clock.now += 29
    assert client.get('/api/products').status_code == 403
    clock.now += 2
    assert client.get('/api/products').status_code == 200
    set_ip(monkeypatch, '203.0.113.61')            # чужие адреса баном не затронуты
    assert client.get('/api/products').status_code == 200


def test_permanent_ban_survives_app_recreation(make_client: Callable[..., TestClient],
                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """Перманентный бан сохраняется в SQLite и действует после пересоздания приложения на той же базе."""
    ban(make_client(), '203.0.113.62')
    recreated = make_client()
    assert recreated.app.state.shield.bans == {'203.0.113.62': None}
    set_ip(monkeypatch, '203.0.113.62')
    assert recreated.get('/api/products').status_code == 403


def test_trusted_address_wins_over_ban(make_client: Callable[..., TestClient],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """Доверенный адрес проходит даже при активном бане."""
    client = make_client(trusted_networks=[ipaddress.ip_network('203.0.113.70/32')])
    ban(client, '203.0.113.70')
    set_ip(monkeypatch, '203.0.113.70')
    assert client.get('/api/products').status_code == 200


def test_expired_bans_are_removed_on_start(make_client: Callable[..., TestClient], tmp_path: Path) -> None:
    """При запуске просроченные баны удаляются из таблицы и не попадают в память."""
    clock = Clock()
    ban(make_client(wall_clock=clock), '203.0.113.64', ttl_seconds=10)
    clock.now += 100
    assert make_client(wall_clock=clock).app.state.shield.bans == {}
    with sqlite3.connect(tmp_path / 'shop.sqlite3') as conn:
        assert conn.execute('SELECT COUNT(*) FROM banned_ips').fetchone()[0] == 0


def test_repeated_ban_replaces_the_previous_one(make_client: Callable[..., TestClient], tmp_path: Path) -> None:
    """Повторный бан заменяет прежний (INSERT OR REPLACE): в таблице одна строка, срок обновляется."""
    client = make_client()
    ban(client, '203.0.113.63', ttl_seconds=5)
    ban(client, '203.0.113.63')
    with sqlite3.connect(tmp_path / 'shop.sqlite3') as conn:
        rows = conn.execute('SELECT ip, banned_until FROM banned_ips').fetchall()
    assert rows == [('203.0.113.63', None)]
    assert client.app.state.shield.bans == {'203.0.113.63': None}


def test_ban_check_does_not_read_sqlite(make_client: Callable[..., TestClient],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверка бана идёт строго по памяти: даже сломанный доступ к SQLite не мешает ни блокировке, ни пропуску."""
    client = make_client()
    ban(client, '203.0.113.65')

    def broken(*args: Any, **kwargs: Any) -> None:
        """Имитирует недоступную базу: любое обращение к SQLite из щита падает."""
        raise RuntimeError('щит не должен читать SQLite на запросе')

    monkeypatch.setattr(shield, 'connect', broken)
    set_ip(monkeypatch, '203.0.113.65')
    assert client.get('/api/products').status_code == 403
    set_ip(monkeypatch, '203.0.113.66')
    assert client.get('/api/products').status_code == 200


def test_ban_callback_is_safe_when_shield_is_disabled(plain_client: TestClient) -> None:
    """Колбэк бана есть и при выключенном щите: ловушки форм вызывают его без проверок, ничего не ломается."""
    state = plain_client.app.state
    assert state.shield is None
    assert state.ban_ip('203.0.113.80', 'тест') is None
    assert state.ban_ip('203.0.113.80', 'тест', 60.0) is None
    assert plain_client.get('/api/products').status_code == 200
