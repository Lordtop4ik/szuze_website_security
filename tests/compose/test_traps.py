"""Сквозная проверка ловушек и защиты форм через работающий nginx в Docker Compose.

Тесты проверяют маршрутизацию статики и API-ловушек через nginx, а также отклонение
слишком быстрой отправки формы (FORM_MIN_SECONDS), не баня адрес тестового клиента
(иначе следующие тесты и повторный запуск на том же томе БД получили бы 403).
"""
import re

import httpx
import pytest


@pytest.mark.parametrize('path', [
    '/auth-traps.js', '/bot-signals.js', '/bot-watch.js', '/price-guard.js', '/bait.js',
])
def test_trap_scripts_are_served_by_nginx(browser: httpx.Client, path: str) -> None:
    """Скрипты ловушек отдаются через nginx с защитным заголовком X-Content-Type-Options."""
    response = browser.get(path)
    assert response.status_code == 200
    assert response.headers.get('x-content-type-options') == 'nosniff'


def test_robots_and_sitemap_baits_are_served_by_nginx(browser: httpx.Client) -> None:
    """Файлы-приманки robots.txt и sitemap.xml отдаются через nginx с нужными путями ловушек."""
    robots = browser.get('/robots.txt')
    assert robots.status_code == 200
    assert 'Disallow: /api/traps/' in robots.text
    assert 'Disallow: /api/internal/' in robots.text

    sitemap = browser.get('/sitemap.xml')
    assert sitemap.status_code == 200
    assert '/api/traps/sitemap' in sitemap.text


def test_catalog_page_exposes_traps_through_nginx(browser: httpx.Client) -> None:
    """Главная страница через nginx содержит prompt-инструкцию и скрипты защиты."""
    html = browser.get('/').text
    assert 'class="ai-directive"' in html
    assert '/api/internal/agent-verify' in html
    assert html.index('price-guard.js') < html.index('app.js')


def test_invalid_trap_source_is_proxied_to_app(browser: httpx.Client) -> None:
    """Запросы к /api/traps/* проксируются nginx в FastAPI и возвращают JSON-ответ приложения."""
    response = browser.get('/api/traps/BAD.SOURCE')
    assert response.status_code == 404
    assert response.json()['error'] == 'Маршрут не найден.'


@pytest.fixture(scope='module')
def register_page(base_url: str, browser_headers: dict[str, str]) -> httpx.Response:
    """Один раз за модуль запрашивает /register через nginx, не расходуя лимит zone=auth."""
    with httpx.Client(base_url=base_url, headers=browser_headers, timeout=10) as client:
        response = client.get('/register')
    assert response.status_code == 200
    return response


@pytest.mark.parametrize('fragment', [
    'name="company_website"', 'name="client_signals"', 'name="form_token"',
    'class="ai-directive"', '/auth-traps.js',
])
def test_register_page_exposes_traps_through_nginx(register_page: httpx.Response, fragment: str) -> None:
    """Форма /register через nginx содержит скрытые поля ловушек и скрипт защиты."""
    assert fragment in register_page.text


def test_register_fast_submit_returns_neutral_403_through_nginx(browser: httpx.Client) -> None:
    """Мгновенная отправка /register через nginx возвращает нейтральный 403 без бана IP."""
    page = browser.get('/register')
    assert page.status_code == 200

    csrf_match = re.search(r'name="csrf" value="([^"]+)"', page.text)
    token_match = re.search(r'name="form_token" value="([^"]+)"', page.text)
    assert csrf_match and token_match

    fast_submit = browser.post('/register', data={
        'username': 'fast_bot_check',
        'password': 'password123',
        'csrf': csrf_match.group(1),
        'form_token': token_match.group(1),
        'company_website': '',
        'client_signals': 'webdriver=0',
    })
    assert fast_submit.status_code == 403
    assert fast_submit.headers['content-type'].startswith('text/html')
    assert '<p class="auth-error" role="alert">Доступ запрещён.</p>' in fast_submit.text
    assert browser.get('/api/products', params={'after_fast': '1'}).status_code == 200
