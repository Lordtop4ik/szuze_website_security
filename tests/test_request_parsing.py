"""Тесты разбора тела запросов, ограничения размера и порядка проверок."""
from fastapi.testclient import TestClient
import pytest


@pytest.mark.parametrize('content,content_type,status,error', [
    (b'{}', 'text/plain', 415, 'Требуется Content-Type: application/json.'),
    (b'{', 'application/json', 400, 'Некорректный JSON.'),
    (b'[]', 'application/json', 400, 'Требуется объект JSON.'),
    pytest.param(
        b'x' * 32769, 'application/json', 413, 'Недопустимый размер запроса.',
        id='oversized-json',
    ),
    pytest.param(
        b'x' * 32769, 'text/plain', 413, 'Недопустимый размер запроса.',
        id='oversized-text',
    ),
])
def test_order_reports_body_errors(
    shop_client: TestClient,
    content: bytes,
    content_type: str,
    status: int,
    error: str,
) -> None:
    """POST /api/orders возвращает точный статус и сообщение при ошибках формата или размера тела."""
    response = shop_client.post('/api/orders', content=content, headers={'Content-Type': content_type})
    assert response.status_code == status
    assert response.json() == {'error': error}


def test_order_checks_csrf_before_body(signed_in_client: TestClient) -> None:
    """Проверка CSRF на POST /api/orders выполняется раньше разбора JSON-тела."""
    response = signed_in_client.post('/api/orders', content=b'{')
    assert response.status_code == 403


def test_product_checks_path_before_body(client: TestClient) -> None:
    """Некорректный product_id отклоняется с 404 до чтения JSON-тела."""
    response = client.put('/api/products/INVALID', content=b'{')
    assert response.status_code == 404


def test_product_checks_body_before_admin_token(client: TestClient, admin_token: str) -> None:
    """Некорректный JSON на PUT /api/products/{id} даёт 400 до проверки X-Admin-Token."""
    response = client.put('/api/products/duck', content=b'{', headers={'Content-Type': 'application/json'})
    assert response.status_code == 400


@pytest.mark.parametrize('content_type,status,error', [
    ('application/json', 415, 'Требуется HTML-форма.'),
    ('application/x-www-form-urlencoded', 400, 'Некорректная форма.'),
])
def test_form_reports_body_errors_before_csrf(
    client: TestClient,
    content_type: str,
    status: int,
    error: str,
) -> None:
    """Ошибки Content-Type и кодировки формы на /login возвращаются до проверки CSRF."""
    response = client.post('/login', content=b'\xff', headers={'Content-Type': content_type})
    assert response.status_code == status
    assert response.json() == {'error': error}
