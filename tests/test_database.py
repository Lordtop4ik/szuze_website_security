"""Тесты схемы SQLite, миграций и безопасного хранения паролей и токенов."""
from collections.abc import Iterator
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3

from fastapi.testclient import TestClient
import pytest

from shop_api import prepare_database

CATALOG = Path(__file__).resolve().parents[1] / 'site/catalog.js'


@pytest.fixture
def legacy_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Создаёт старую таблицу orders без колонки user_id и отдаёт соединение с ней."""
    with closing(sqlite3.connect(db_path)) as conn:
        with conn:
            conn.execute(
                'CREATE TABLE orders(id INTEGER PRIMARY KEY, request_id TEXT UNIQUE, '
                'payload TEXT NOT NULL, total_kopecks INTEGER NOT NULL)'
            )
            conn.execute("INSERT INTO orders VALUES(1,'old','[]',100)")
        yield conn


def test_database_migration_preserves_legacy_order(
    db_path: Path,
    legacy_connection: sqlite3.Connection,
) -> None:
    """Повторный запуск prepare_database добавляет user_id и не теряет старый заказ."""
    prepare_database(db_path, CATALOG)
    prepare_database(db_path, CATALOG)
    row = legacy_connection.execute('SELECT id,total_kopecks,user_id FROM orders').fetchone()
    assert row == (1, 100, None)


def test_database_creates_banned_ips_table(
    db_path: Path,
    legacy_connection: sqlite3.Connection,
) -> None:
    """Инициализация БД создаёт таблицу banned_ips для контура перманентных и временных банов."""
    prepare_database(db_path, CATALOG)
    columns = {
        row[1] for row in legacy_connection.execute('PRAGMA table_info(banned_ips)')
    }
    assert columns == {'ip', 'reason', 'banned_until'}


def test_database_stores_argon2id_password_hash(
    signed_in_client: TestClient,
    db_connection: sqlite3.Connection,
) -> None:
    """Пароли пользователей сохраняются в БД как хеши Argon2id, а не в открытом виде."""
    stored = db_connection.execute('SELECT password_hash FROM users').fetchone()[0]
    assert stored.startswith('$argon2id$')


def test_database_stores_session_token_hash(
    signed_in_client: TestClient,
    db_connection: sqlite3.Connection,
) -> None:
    """В таблице sessions хранится SHA-256 хеш cookie-токена сессии."""
    stored = db_connection.execute('SELECT token_hash FROM sessions').fetchone()[0]
    cookie = signed_in_client.cookies['session']
    assert stored == hashlib.sha256(cookie.encode()).hexdigest()
