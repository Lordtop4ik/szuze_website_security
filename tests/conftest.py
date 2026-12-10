"""Общие фикстуры pytest для БД, приложения, HTTP-клиентов, live-сервера и упаковки ZIP."""
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
from typing import IO, Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest

from shop_api import connect
from webapp import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Возвращает путь к изолированной временной SQLite-базе для одного теста."""
    return tmp_path / 'shop.sqlite3'


@pytest.fixture
def app(db_path: Path) -> FastAPI:
    """Создаёт экземпляр FastAPI-приложения с временной БД и HTTP-cookie."""
    return create_app(db_path, cookie_secure=False)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    """Открывает TestClient без автоперехода по редиректам и запускает lifespan приложения."""
    # Startup initializes the isolated database and its catalog.
    with TestClient(app, follow_redirects=False) as client:
        yield client


@pytest.fixture
def register_account() -> Callable[..., httpx.Response]:
    """Возвращает вспомогательную функцию регистрации аккаунта с получением CSRF-токена."""
    def register(
        client: TestClient,
        username: str = 'alice',
        password: str = 'password123',
        **fields: str,
    ) -> httpx.Response:
        """Регистрирует пользователя через форму /register с актуальным CSRF."""
        csrf = client.get('/api/auth/me').json()['csrf']
        return client.post('/register', data={
            'username': username, 'password': password, 'csrf': csrf, **fields,
        })

    return register


@pytest.fixture
def signed_in_client(client: TestClient, register_account: Callable[..., httpx.Response]) -> TestClient:
    """Возвращает HTTP-клиент с зарегистрированной и авторизованной сессией."""
    assert register_account(client).status_code == 303
    return client


@pytest.fixture
def signed_in_csrf(signed_in_client: TestClient) -> str:
    """Возвращает действующий CSRF-токен авторизованного клиента."""
    return signed_in_client.get('/api/auth/me').json()['csrf']


@pytest.fixture
def db_connection(client: TestClient, db_path: Path) -> Iterator[sqlite3.Connection]:
    """Открывает прямое соединение с тестовой SQLite-базой после инициализации приложения."""
    with closing(connect(db_path)) as conn:
        yield conn


@pytest.fixture
def expired_client(
    signed_in_client: TestClient,
    signed_in_csrf: str,
    db_connection: sqlite3.Connection,
) -> TestClient:
    """Возвращает авторизованного клиента, у которого срок сессии в БД искусственно истёк."""
    with db_connection:
        db_connection.execute('UPDATE sessions SET expires=0')
    return signed_in_client


@pytest.fixture
def admin_token(monkeypatch: pytest.MonkeyPatch) -> str:
    """Настраивает временный SHOP_ADMIN_TOKEN в окружении теста и возвращает его."""
    token = 'test-only'
    monkeypatch.setenv('SHOP_ADMIN_TOKEN', token)
    return token


@pytest.fixture
def shop_client(signed_in_client: TestClient, signed_in_csrf: str, admin_token: str) -> TestClient:
    """Возвращает авторизованного клиента с настроенным заголовком X-CSRF-Token и админ-токеном."""
    signed_in_client.headers['X-CSRF-Token'] = signed_in_csrf
    return signed_in_client


@pytest.fixture
def reopen_shop(db_path: Path) -> Callable[[], AbstractContextManager[TestClient]]:
    """Возвращает контекстный менеджер для имитации перезапуска приложения на той же БД."""
    @contextmanager
    def reopen() -> Iterator[TestClient]:
        """Поднимает новое приложение на прежней БД, выполняет вход и отдаёт клиента с CSRF."""
        with TestClient(create_app(db_path, cookie_secure=False), follow_redirects=False) as client:
            data = client.get('/api/auth/me').json()
            response = client.post('/login', data={
                'username': 'alice', 'password': 'password123', 'csrf': data['csrf'],
            })
            assert response.status_code == 303
            client.headers['X-CSRF-Token'] = client.get('/api/auth/me').json()['csrf']
            yield client

    return reopen


def free_port() -> int:
    """Выделяет свободный локальный TCP-порт для запуска тестового Uvicorn."""
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def wait_for_server(process: subprocess.Popen[Any], url: str, log: IO[str]) -> None:
    """Ждёт готовности процесса Uvicorn по HTTP или валит тест с логом сервера."""
    for _ in range(100):
        if process.poll() is not None:
            break
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.1)
    log.seek(0)
    pytest.fail(f'Uvicorn did not become ready (exit code {process.poll()}):\n{log.read()}')


def stop_server(process: subprocess.Popen[Any]) -> None:
    """Корректно завершает дочерний процесс Uvicorn (при зависании отправляет kill)."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


@pytest.fixture(scope='session')
def live_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Собирает изолированную копию проекта (все корневые .py, site/, templates/) для live-сервера."""
    project = tmp_path_factory.mktemp('live-project')
    for module in sorted(ROOT.glob('*.py')):
        shutil.copy2(module, project)
    for directory in ('site', 'templates'):
        shutil.copytree(ROOT / directory, project / directory)
    (project / 'site/products.json').write_text('[]', encoding='utf-8')
    return project


@pytest.fixture(scope='session')
def live_server(live_project: Path) -> Iterator[str]:
    """Запускает реальный процесс Uvicorn на свободном порту на время сессии pytest."""
    port = free_port()
    url = f'http://127.0.0.1:{port}'
    env = dict(os.environ, HOST='127.0.0.1', PORT=str(port),
               SHOP_DB=str(live_project / 'data/shop.sqlite3'), COOKIE_SECURE='0')
    with (live_project / 'server.log').open('w+', encoding='utf-8', errors='replace') as log:
        process = subprocess.Popen(
            [sys.executable, 'main.py'], cwd=live_project, env=env, stdout=log, stderr=log,
        )
        try:
            wait_for_server(process, url, log)
            yield url
        finally:
            stop_server(process)


@pytest.fixture
def live_client(live_server: str) -> Iterator[httpx.Client]:
    """Открывает httpx.Client, подключённый к запущенному live_server."""
    with httpx.Client(base_url=live_server) as client:
        yield client


@pytest.fixture
def pack_project(tmp_path: Path) -> Path:
    """Создаёт временный каталог проекта с копией site/ для проверки CLI-упаковки."""
    shutil.copytree(ROOT / 'site', tmp_path / 'site')
    return tmp_path


@pytest.fixture
def pack_cli(pack_project: Path) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """Возвращает функцию запуска `python -S main.py --pack` во временном каталоге."""
    def run(*, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
        """Запускает упаковщик без site-packages и возвращает CompletedProcess."""
        return subprocess.run(
            [sys.executable, '-S', str(ROOT / 'main.py'), '--pack'],
            cwd=pack_project, env=env, capture_output=True, timeout=30,
        )

    return run


@pytest.fixture
def published_zip(
    pack_project: Path,
    pack_cli: Callable[..., subprocess.CompletedProcess[bytes]],
) -> Path:
    """Создаёт тестовый архив shop.zip через CLI и возвращает путь к нему."""
    result = pack_cli()
    assert result.returncode == 0, result.stderr
    return pack_project / 'shop.zip'
