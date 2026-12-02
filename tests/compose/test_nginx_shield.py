"""Что отсекает nginx: боты с «плохим» User-Agent, закрытые пути, чужой Host, лишние методы, большие тела."""
from collections.abc import Callable
import socket

import httpx
import pytest

BOTS = {
    'python-requests': 'python-requests/2.31.0',
    'curl': 'curl/8.5.0',
    'wget': 'Wget/1.21.4',
    'go-http-client': 'Go-http-client/1.1',
    'scrapy': 'Scrapy/2.11.0 (+https://scrapy.org)',
    'sqlmap': 'sqlmap/1.7.2#stable (https://sqlmap.org)',
    'headless-chrome': 'Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/124.0 Safari/537.36',
    'ahrefsbot': 'Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)',
}


def test_browser_is_served(browser: httpx.Client) -> None:
    """Обычный браузер получает главную страницу."""
    assert browser.get('/').status_code == 200


@pytest.mark.parametrize('agent', BOTS.values(), ids=BOTS.keys())
def test_bots_are_blocked_by_user_agent(make_client: Callable[..., httpx.Client], agent: str) -> None:
    """Утилиты, библиотеки, сканеры, headless-браузеры и сборщики контента получают 403."""
    assert make_client({'User-Agent': agent}).get('/').status_code == 403


def test_request_without_user_agent_is_blocked(make_client: Callable[..., httpx.Client]) -> None:
    """Запрос с пустым User-Agent получает 403."""
    assert make_client({'User-Agent': ''}).get('/').status_code == 403


@pytest.mark.parametrize('path', ['/docs', '/redoc', '/openapi.json'])
def test_api_documentation_is_closed(browser: httpx.Client, path: str) -> None:
    """Swagger и схема API снаружи закрыты и отдают 404."""
    assert browser.get(path).status_code == 404


def test_foreign_host_gets_no_response(browser: httpx.Client) -> None:
    """Запрос с чужим Host nginx закрывает без ответа (код 444)."""
    with pytest.raises(httpx.TransportError):
        browser.get('/', headers={'Host': 'evil.example'})


def test_disallowed_method_is_rejected(browser: httpx.Client) -> None:
    """Метод DELETE запрещён (405)."""
    assert browser.request('DELETE', '/').status_code == 405


def test_oversized_body_is_rejected(browser: httpx.Client) -> None:
    """Тело запроса больше 32 КБ отклоняется (413) до приложения."""
    response = browser.post('/api/orders', content=b'x' * 40_000, headers={'Content-Type': 'application/json'})
    assert response.status_code == 413


def test_application_port_is_not_published() -> None:
    """Порт приложения 8000 наружу не опубликован: подключиться в обход nginx нельзя."""
    with pytest.raises(OSError):
        socket.create_connection(('127.0.0.1', 8000), timeout=2).close()
