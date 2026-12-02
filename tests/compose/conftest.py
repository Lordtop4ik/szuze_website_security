"""Фикстуры для проверки работающего стенда Compose (nginx + приложение).

Тесты в этой папке ходят по сети в уже запущенный стек и без COMPOSE_STACK=1 пропускаются:

    docker compose up --build -d --wait
    COMPOSE_STACK=1 pytest tests/compose

Адрес стека задают HOST_PORT (по умолчанию 80) и SMOKE_HOST (заголовок Host, по умолчанию localhost).
"""
from collections.abc import Callable, Iterator
import os
import secrets
import time

import httpx
import pytest

BROWSER_UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/124.0 Safari/537.36 compose-tests')


def pytest_configure(config: pytest.Config) -> None:
    """Регистрирует метку rate_limited для тестов, которые расходуют лимиты nginx."""
    config.addinivalue_line('markers', 'rate_limited: исчерпывает лимиты nginx для адреса клиента, запускается последним')


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Переносит тесты с меткой rate_limited в конец, чтобы исчерпанные лимиты не мешали остальным."""
    items.sort(key=lambda item: item.get_closest_marker('rate_limited') is not None)


@pytest.fixture(scope='session', autouse=True)
def require_stack() -> None:
    """Пропускает все тесты папки, если стенд не запущен и не разрешён переменной COMPOSE_STACK=1."""
    if os.environ.get('COMPOSE_STACK') != '1':
        pytest.skip('нужен запущенный стенд: docker compose up -d --wait и COMPOSE_STACK=1')


@pytest.fixture(scope='session')
def port() -> str:
    """Порт nginx на хосте."""
    return os.environ.get('HOST_PORT', '80')


@pytest.fixture(scope='session')
def base_url(port: str) -> str:
    """Адрес стенда. Заходим по 127.0.0.1, а имя сайта передаём заголовком Host."""
    return f'http://127.0.0.1:{port}'


@pytest.fixture(scope='session')
def browser_headers() -> dict[str, str]:
    """Заголовки обычного браузера: nginx отвечает только на известный Host и блокирует «не браузерные» User-Agent."""
    return {'Host': os.environ.get('SMOKE_HOST', 'localhost'), 'User-Agent': BROWSER_UA}


@pytest.fixture
def make_client(base_url: str, browser_headers: dict[str, str]) -> Iterator[Callable[..., httpx.Client]]:
    """Фабрика HTTP-клиентов к стенду; все созданные клиенты закрываются в конце теста."""
    clients: list[httpx.Client] = []

    def make(headers: dict[str, str] | None = None) -> httpx.Client:
        """Создаёт клиента; переданные заголовки заменяют заголовки браузера (например, User-Agent)."""
        client = httpx.Client(base_url=base_url, headers={**browser_headers, **(headers or {})}, timeout=10)
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.close()


@pytest.fixture
def browser(make_client: Callable[..., httpx.Client]) -> httpx.Client:
    """Клиент, который выглядит как обычный браузер."""
    return make_client()


@pytest.fixture(scope='session')
def wait_until_ready() -> Callable[[httpx.Client], None]:
    """Возвращает функцию ожидания: опрашивает сайт, пока nginx и приложение не начнут отвечать."""

    def wait(client: httpx.Client, seconds: int = 60) -> None:
        """Опрашивает каталог (с параметром, чтобы обойти кэш nginx) до первого ответа 200 или до тайм-аута."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                if client.get('/api/products', params={'ready': secrets.token_hex(4)}).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                raise AssertionError('Стенд не ответил за отведённое время')
            time.sleep(1)

    return wait
