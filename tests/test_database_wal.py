"""База данных работает в режиме WAL: запись не блокирует чтение при одновременных запросах."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from shop_api import prepare_database

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def database(tmp_path: Path) -> Path:
    """Создаёт чистую базу магазина во временной папке и возвращает путь к ней."""
    path = tmp_path / 'data' / 'shop.sqlite3'
    prepare_database(path, ROOT / 'site' / 'catalog.js')
    return path


def journal_mode(path: Path) -> str:
    """Возвращает режим журнала базы, как его видит новое соединение."""
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute('PRAGMA journal_mode').fetchone()[0]


def test_new_database_uses_wal(database: Path) -> None:
    """Свежесозданная база сразу работает в режиме WAL."""
    assert journal_mode(database) == 'wal'


def test_wal_is_kept_after_second_startup(database: Path) -> None:
    """Повторный запуск приложения (prepare_database) режим не сбрасывает."""
    prepare_database(database, ROOT / 'site' / 'catalog.js')
    assert journal_mode(database) == 'wal'


def test_existing_database_is_switched_to_wal(tmp_path: Path) -> None:
    """Старая база в обычном режиме журнала переводится в WAL вместе с миграцией таблиц."""
    path = tmp_path / 'shop.sqlite3'
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute('CREATE TABLE orders (id INTEGER PRIMARY KEY, request_id TEXT UNIQUE, '
                     'payload TEXT NOT NULL, total_kopecks INTEGER NOT NULL)')
    assert journal_mode(path) == 'delete'
    prepare_database(path, ROOT / 'site' / 'catalog.js')
    assert journal_mode(path) == 'wal'
    with closing(sqlite3.connect(path)) as conn:
        assert 'user_id' in {row[1] for row in conn.execute('PRAGMA table_info(orders)')}
