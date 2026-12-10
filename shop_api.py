"""Локальный JSON API и SQLite для магазина."""
from collections.abc import Mapping
from contextlib import closing
import hmac
import json
from pathlib import Path
import re
from secrets import randbelow
import sqlite3
from typing import Any
from urllib.parse import parse_qs

PRODUCT_FIELDS = ('id', 'name', 'price', 'category', 'description', 'image', 'stock')
PROMO = 'DEBUG10'


class ApiError(Exception):
    """Ошибка бизнес-логики или валидации с HTTP-статусом и сообщением для клиента."""

    def __init__(self, status: int, message: str) -> None:
        """Сохраняет HTTP-статус и текст ошибки."""
        self.status = status
        super().__init__(message)


def connect(database: str | Path) -> sqlite3.Connection:
    """Открывает соединение с SQLite и включает доступ к полям строк по имени."""
    conn = sqlite3.connect(database, timeout=8)
    conn.row_factory = sqlite3.Row
    return conn


def prepare_database(database: Path, catalog: Path) -> None:
    """Создаёт таблицы БД, выполняет миграции и заполняет начальный каталог из catalog.js."""
    database.parent.mkdir(parents=True, exist_ok=True)
    prefix = 'const seedProducts = '
    source = catalog.read_text(encoding='utf-8').strip()
    if not source.startswith(prefix) or not source.endswith(';'):
        raise ValueError('Неверный формат catalog.js')
    products = json.loads(source[len(prefix):-1])
    for product in products:
        product['stock'] = 5 + randbelow(16)
    with closing(connect(database)) as conn, conn:
        # WAL: запись не блокирует чтение при одновременных запросах; режим хранится в файле базы.
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price > 0),
                category TEXT NOT NULL, description TEXT NOT NULL, image TEXT NOT NULL,
                stock INTEGER NOT NULL CHECK(stock >= 0)
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY, request_id TEXT UNIQUE, payload TEXT NOT NULL,
                total_kopecks INTEGER NOT NULL
            );
        """)
        if 'user_id' not in {row['name'] for row in conn.execute('PRAGMA table_info(orders)')}:
            conn.execute('ALTER TABLE orders ADD COLUMN user_id INTEGER')
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER, csrf TEXT NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS login_attempts (username TEXT NOT NULL, ip TEXT NOT NULL, ts REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS login_attempts_ts ON login_attempts(ts);
            CREATE TABLE IF NOT EXISTS banned_ips (ip TEXT PRIMARY KEY, reason TEXT NOT NULL, banned_until REAL);
            CREATE INDEX IF NOT EXISTS banned_ips_until ON banned_ips(banned_until);
        """)
        conn.executemany(
            'INSERT OR IGNORE INTO products VALUES (?, ?, ?, ?, ?, ?, ?)',
            ([product[field] for field in PRODUCT_FIELDS] for product in products),
        )
        conn.executemany(
            'UPDATE products SET image = ? WHERE id = ? AND image = ?',
            ((product['image'], product['id'], product['id'] + '.svg') for product in products),
        )


def validate_order(body: dict[str, Any]) -> tuple[dict[str, int], str, str | None]:
    """Проверяет тело заказа и возвращает агрегированные количества, промокод и requestId."""
    items = body.get('items')
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ApiError(400, 'Укажите от 1 до 100 строк заказа.')
    quantities: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ApiError(400, 'Некорректная строка заказа.')
        product_id, quantity = item.get('productId'), item.get('quantity')
        if not isinstance(product_id, str) or not re.fullmatch(r'[a-z0-9-]{1,40}', product_id):
            raise ApiError(400, 'Некорректный ID товара.')
        if type(quantity) is not int or not 1 <= quantity <= 999:
            raise ApiError(400, 'Количество должно быть целым числом от 1 до 999.')
        quantities[product_id] = quantities.get(product_id, 0) + quantity
        if quantities[product_id] > 999:
            raise ApiError(400, 'Суммарное количество товара превышает 999.')
    promo = body.get('promo', '')
    if promo not in ('', PROMO):
        raise ApiError(400, 'Неизвестный промокод.')
    request_id = body.get('requestId')
    if request_id is not None and (
        not isinstance(request_id, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,80}', request_id)
    ):
        raise ApiError(400, 'Некорректный ID запроса.')
    return quantities, promo, request_id


def deduct_stock(conn: sqlite3.Connection, quantities: dict[str, int]) -> int:
    """Списывает остатки товаров в текущей транзакции и возвращает сумму заказа в копейках."""
    total = 0
    for product_id, quantity in quantities.items():
        product = conn.execute('SELECT * FROM products WHERE id = ?', (product_id,)).fetchone()
        if product is None:
            raise ApiError(400, f'Товар {product_id} не найден.')
        updated = conn.execute(
            'UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?',
            (quantity, product_id, quantity),
        )
        if not updated.rowcount:
            raise ApiError(409, f'Недостаточно товара «{product["name"]}». Доступно: {product["stock"]}.')
        total += product['price'] * 100 * quantity
    return total


def validate_product(product_id: str, data: dict[str, Any]) -> dict[str, Any]:
    """Проверяет поля товара для административного сохранения и возвращает очищенный словарь."""
    product: dict[str, Any] = {'id': product_id}
    for field, limit in (('name', 100), ('category', 60), ('description', 240)):
        value = data.get(field)
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit:
            raise ApiError(400, f'Некорректное поле {field}.')
        try:
            value.encode('utf-8')
        except UnicodeEncodeError:
            raise ApiError(400, f'Некорректное поле {field}.') from None
        product[field] = value.strip()
    for field, minimum, maximum in (('price', 1, 1_000_000), ('stock', 0, 999_999)):
        value = data.get(field)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ApiError(400, f'Некорректное поле {field}.')
        product[field] = value
    image = data.get('image')
    if not isinstance(image, str) or not re.fullmatch(r'[a-z0-9-]{1,60}\.(svg|png|webp|jpe?g)', image):
        raise ApiError(400, 'Укажите имя файла изображения из assets.')
    product['image'] = image
    return product


class ShopService:
    """Сервис бизнес-операций магазина: каталог, оформление заказов и администрирование товаров."""

    def __init__(
        self,
        database: str | Path,
        admin_token: str = '',
        headers: Mapping[str, str] | None = None,
        body: dict[str, Any] | None = None,
        user_id: int | None = None,
    ) -> None:
        """Сохраняет параметры запроса и путь к базе для выполнения операции магазина."""
        self.database, self.admin_token = database, admin_token
        self.headers, self.body, self.user_id = headers or {}, body, user_id

    def get_products(self, query: str) -> tuple[int, list[dict[str, Any]]]:
        """Возвращает каталог товаров с необязательной фильтрацией по названию и категории."""
        params = parse_qs(query)
        needle = params.get('q', [''])[0].strip().casefold()
        category = params.get('category', [''])[0]
        with closing(connect(self.database)) as conn:
            products = [
                dict(product) for product in conn.execute('SELECT * FROM products ORDER BY rowid')
                if needle in product['name'].casefold()
                and (not category or category == product['category'])
            ]
        return 200, products

    def create_order(self) -> tuple[int, dict[str, int]]:
        """Создаёт заказ с идемпотентностью по requestId и атомарным списанием остатков."""
        quantities, promo, request_id = validate_order(self.body or {})
        payload = json.dumps([quantities, promo], sort_keys=True)
        with closing(connect(self.database)) as conn, conn:
            # The write lock covers stock checks, decrement and order creation.
            conn.execute('BEGIN IMMEDIATE')
            if request_id:
                previous = conn.execute(
                    'SELECT * FROM orders WHERE request_id = ?', (request_id,)
                ).fetchone()
                if previous:
                    if previous['user_id'] != self.user_id or previous['payload'] != payload:
                        raise ApiError(409, 'Этот ID запроса уже использован.')
                    return 200, {'id': previous['id'], 'totalKopecks': previous['total_kopecks']}
            total = deduct_stock(conn, quantities)
            if promo:
                total -= total // 10
            order_id = conn.execute(
                'INSERT INTO orders (request_id, payload, total_kopecks, user_id) VALUES (?, ?, ?, ?)',
                (request_id, payload, total, self.user_id),
            ).lastrowid
        return 201, {'id': int(order_id), 'totalKopecks': total}

    def put_product(self, product_id: str) -> tuple[int, dict[str, Any]]:
        """Добавляет или обновляет товар в каталоге при валидном токене администратора."""
        if not self.admin_token:
            raise ApiError(403, 'Изменение каталога отключено.')
        token = self.headers.get('X-Admin-Token', '').encode('utf-8')
        if not hmac.compare_digest(token, self.admin_token.encode('utf-8')):
            raise ApiError(403, 'Требуется токен администратора.')
        product = validate_product(product_id, self.body or {})
        with closing(connect(self.database)) as conn, conn:
            conn.execute("""
                INSERT INTO products VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name, price=excluded.price,
                category=excluded.category, description=excluded.description,
                image=excluded.image, stock=excluded.stock
            """, [product[field] for field in PRODUCT_FIELDS])
        return 200, product
