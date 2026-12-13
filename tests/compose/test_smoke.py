"""Дымовая проверка Compose-стенда: страницы, пользователь без root, сохранение данных после пересоздания.

Пересоздаются все контейнеры (`docker compose up --force-recreate`), поэтому тесты предназначены
для тестового стека: они создают аккаунт и заказ.
"""
from collections.abc import Callable, Iterator
import os
import re
import secrets
import subprocess
import time
from typing import Any

import httpx
import pytest


@pytest.fixture(scope='module')
def site(base_url: str, browser_headers: dict[str, str],
         wait_until_ready: Callable[[httpx.Client], None]) -> Iterator[httpx.Client]:
    """Один клиент на модуль: cookie сессии живёт между тестами и переживает пересоздание контейнеров."""
    with httpx.Client(base_url=base_url, headers=browser_headers, timeout=10) as client:
        wait_until_ready(client)
        yield client


def duck_stock(client: httpx.Client) -> int:
    """Возвращает остаток товара duck; запрос с параметром обходит кэш nginx, поэтому остаток всегда актуален."""
    products = client.get('/api/products', params={'fresh': secrets.token_hex(4)}).json()
    return next(product['stock'] for product in products if product['id'] == 'duck')


@pytest.fixture(scope='module')
def account(site: httpx.Client) -> dict[str, Any]:
    """Регистрирует нового пользователя и возвращает ответ /api/auth/me (пользователь и CSRF-токен)."""
    csrf = site.get('/api/auth/me').json()['csrf']
    username = 'smoke_' + secrets.token_hex(6)
    form_token = re.search(r'name="form_token" value="([^"]+)"', site.get('/register').text).group(1)
    # Стенд отклоняет слишком быструю отправку формы (FORM_MIN_SECONDS).
    time.sleep(float(os.environ.get('FORM_MIN_SECONDS') or 2) + 0.2)
    response = site.post('/register', data={
        'username': username, 'password': secrets.token_urlsafe(20), 'csrf': csrf,
        'form_token': form_token,
    })
    assert response.status_code == 303, response.text
    identity = site.get('/api/auth/me').json()
    assert identity['user']['username'] == username
    return identity


@pytest.fixture(scope='module')
def order(site: httpx.Client, account: dict[str, Any]) -> dict[str, Any]:
    """Оформляет заказ и возвращает запрос, заголовки, созданный заказ и остаток товара после заказа."""
    payload = {'items': [{'productId': 'duck', 'quantity': 1}], 'requestId': secrets.token_hex(16)}
    headers = {'X-CSRF-Token': account['csrf']}
    created = site.post('/api/orders', json=payload, headers=headers)
    assert created.status_code == 201, created.text
    return {'payload': payload, 'headers': headers, 'created': created.json(), 'stock': duck_stock(site)}


@pytest.fixture(scope='module')
def recreated(site: httpx.Client, order: dict[str, Any],
              wait_until_ready: Callable[[httpx.Client], None]) -> None:
    """Пересоздаёт все контейнеры стенда (данные лежат в томе) и ждёт, пока сайт снова заработает."""
    subprocess.run(['docker', 'compose', 'up', '-d', '--force-recreate', '--wait', '--wait-timeout', '60'],
                   check=True, timeout=120)
    wait_until_ready(site)


@pytest.mark.parametrize('path', ['/', '/login', '/register'])
def test_pages_are_served(site: httpx.Client, path: str) -> None:
    """Главная страница, вход и регистрация отдают 200."""
    assert site.get(path).status_code == 200


def test_application_runs_as_non_root_user() -> None:
    """Приложение в контейнере работает от непривилегированного пользователя 65532."""
    uid = subprocess.check_output(['docker', 'compose', 'exec', '-T', 'web', 'python', '-c',
                                   'import os; print(os.getuid())'], text=True, timeout=15)
    assert uid.strip() == '65532'


def test_account_and_session_survive_recreation(site: httpx.Client, account: dict[str, Any],
                                                recreated: None) -> None:
    """После пересоздания контейнеров та же сессия по-прежнему принадлежит тому же пользователю."""
    assert site.get('/api/auth/me').json() == account


def test_repeated_order_returns_the_same_order(site: httpx.Client, order: dict[str, Any], recreated: None) -> None:
    """Повтор заказа с тем же requestId после пересоздания возвращает прежний заказ (200), а не создаёт новый."""
    repeated = site.post('/api/orders', json=order['payload'], headers=order['headers'])
    assert repeated.status_code == 200, repeated.text
    assert repeated.json() == order['created']


def test_stock_is_kept_after_recreation(site: httpx.Client, order: dict[str, Any], recreated: None) -> None:
    """Остаток товара после пересоздания контейнеров не изменился."""
    assert duck_stock(site) == order['stock']
