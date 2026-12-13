"""Тесты JSON API магазина: каталог, админ-токен, заказы, остатки и транзакции."""
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
import json
from typing import Any

from fastapi.testclient import TestClient
import pytest

CATALOG_FILTER = {'q': 'УТКА', 'category': 'Отладка'}


def order(product_id: str = 'duck', quantity: int | float = 1, **fields: Any) -> dict[str, Any]:
    """Собирает JSON-тело заказа для тестовых запросов."""
    return {'items': [{'productId': product_id, 'quantity': quantity, 'price': 1}], **fields}


def stock(client: TestClient, product_id: str) -> int:
    """Возвращает текущий остаток указанного товара через GET /api/products."""
    products = client.get('/api/products').json()
    return next(product['stock'] for product in products if product['id'] == product_id)


@pytest.fixture
def product_data() -> dict[str, Any]:
    """Возвращает валидные поля товара для административного PUT /api/products/{id}."""
    return {
        'name': 'Последний товар', 'category': 'Тест', 'description': 'Описание',
        'price': 301, 'stock': 1, 'image': 'duck.svg',
    }


@pytest.fixture
def admin_headers(admin_token: str) -> dict[str, str]:
    """Возвращает заголовки с действующим административным токеном."""
    return {'X-Admin-Token': admin_token}


@pytest.fixture
def last_product(
    shop_client: TestClient,
    admin_headers: dict[str, str],
    product_data: dict[str, Any],
) -> str:
    """Создаёт товар с остатком 1 и возвращает его идентификатор."""
    response = shop_client.put('/api/products/last', json=product_data, headers=admin_headers)
    assert response.status_code == 200
    return 'last'


@pytest.fixture
def discounted_order() -> dict[str, Any]:
    """Возвращает заказ из 3 уток со скидочным промокодом DEBUG10 и requestId."""
    return order(quantity=3, promo='DEBUG10', requestId='unique-test-id')


def test_catalog_filters_by_category_and_case_insensitive_name(client: TestClient) -> None:
    """Каталог фильтруется по категории и подстроке названия без учёта регистра."""
    response = client.get('/api/products', params=CATALOG_FILTER)
    assert response.status_code == 200
    assert [product['id'] for product in response.json()] == ['duck']


def test_initial_catalog_stock_is_in_seed_range(client: TestClient) -> None:
    """Начальный остаток товара при инициализации БД лежит в диапазоне 5..20."""
    assert 5 <= stock(client, 'duck') <= 20


def test_admin_token_is_required(
    client: TestClient,
    admin_token: str,
    product_data: dict[str, Any],
) -> None:
    """Изменение товара без заголовка X-Admin-Token возвращает 403."""
    assert client.put('/api/products/last', json=product_data).status_code == 403


def test_catalog_changes_are_disabled_without_configured_token(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    product_data: dict[str, Any],
) -> None:
    """При не заданном SHOP_ADMIN_TOKEN изменение каталога отключено (403)."""
    monkeypatch.delenv('SHOP_ADMIN_TOKEN', raising=False)
    response = client.put('/api/products/last', json=product_data)
    assert response.status_code == 403
    assert response.json() == {'error': 'Изменение каталога отключено.'}


def test_admin_can_save_product(
    client: TestClient,
    admin_headers: dict[str, str],
    product_data: dict[str, Any],
) -> None:
    """С корректным X-Admin-Token товар сохраняется и возвращается в ответе 200."""
    response = client.put('/api/products/last', json=product_data, headers=admin_headers)
    assert response.status_code == 200
    assert response.json() == {'id': 'last', **product_data}


def test_admin_product_name_must_be_utf8(
    client: TestClient,
    admin_headers: dict[str, str],
    product_data: dict[str, Any],
) -> None:
    """Одиночный UTF-16 суррогат в названии товара отклоняется со статусом 400."""
    # Send the escaped surrogate directly so the test client need not encode it as UTF-8.
    body = json.dumps(dict(product_data, name=chr(0xD800)))
    response = client.put(
        '/api/products/last', content=body,
        headers={**admin_headers, 'Content-Type': 'application/json'},
    )
    assert response.status_code == 400


@pytest.mark.parametrize('body', [
    order('missing'),
    order(quantity=1.5),
    {'items': []},
])
def test_order_rejects_invalid_items(shop_client: TestClient, body: dict[str, Any]) -> None:
    """Некорректный состав заказа отклоняется с кодом 400."""
    assert shop_client.post('/api/orders', json=body).status_code == 400


def test_failed_order_rolls_back_stock(shop_client: TestClient, last_product: str) -> None:
    """При нехватке одной из позиций списание остальных товаров откатывается."""
    before = stock(shop_client, 'duck')
    body = order()
    body['items'].extend(order(last_product, 2)['items'])
    assert shop_client.post('/api/orders', json=body).status_code == 409
    assert stock(shop_client, 'duck') == before


def test_only_one_concurrent_order_can_buy_last_item(shop_client: TestClient, last_product: str) -> None:
    """При параллельной покупке последнего экземпляра проходит ровно один заказ (201 и 409)."""
    body = order(last_product)

    def place_order(_: int) -> int:
        """Отправляет запрос на создание заказа и возвращает HTTP-статус."""
        return shop_client.post('/api/orders', json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(place_order, range(2)))
    assert sorted(statuses) == [201, 409]


def test_order_uses_catalog_price_and_applies_promo(
    shop_client: TestClient,
    discounted_order: dict[str, Any],
) -> None:
    """Итоговая сумма берётся из каталога, а не из клиента, и учитывает скидку 10% по DEBUG10."""
    response = shop_client.post('/api/orders', json=discounted_order)
    assert response.status_code == 201
    assert response.json()['totalKopecks'] == 27000


def test_order_can_be_repeated_without_changing_stock(
    shop_client: TestClient,
    discounted_order: dict[str, Any],
) -> None:
    """Повторный заказ с тем же requestId возвращает 200 и не списывает остаток повторно."""
    created = shop_client.post('/api/orders', json=discounted_order)
    assert created.status_code == 201
    before_repeat = stock(shop_client, 'duck')
    repeated = shop_client.post('/api/orders', json=discounted_order)
    assert repeated.status_code == 200
    assert repeated.json() == created.json()
    assert stock(shop_client, 'duck') == before_repeat


def test_stock_persists_after_restart(
    shop_client: TestClient,
    reopen_shop: Callable[[], AbstractContextManager[TestClient]],
    last_product: str,
    discounted_order: dict[str, Any],
) -> None:
    """Остатки товаров сохраняются в SQLite после перезапуска приложения."""
    before = stock(shop_client, 'duck')
    assert shop_client.post('/api/orders', json=discounted_order).status_code == 201
    assert shop_client.post('/api/orders', json=order(last_product)).status_code == 201
    with reopen_shop() as client:
        assert stock(client, 'duck') == before - 3
        assert stock(client, last_product) == 0


def test_order_can_be_repeated_after_restart(
    shop_client: TestClient,
    reopen_shop: Callable[[], AbstractContextManager[TestClient]],
    discounted_order: dict[str, Any],
) -> None:
    """Идемпотентность по requestId сохраняется после перезапуска приложения."""
    created = shop_client.post('/api/orders', json=discounted_order)
    assert created.status_code == 201
    with reopen_shop() as client:
        repeated = client.post('/api/orders', json=discounted_order)
    assert repeated.status_code == 200
    assert repeated.json() == created.json()
