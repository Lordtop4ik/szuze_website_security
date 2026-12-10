"""Второй уровень сетевого щита в приложении: IP дата-центров, User-Agent, лимит запросов в минуту.

Первым уровнем остаётся nginx (nginx/shield.conf, лимиты в nginx/nginx.conf): он отсекает трафик до Python.
Этот модуль повторяет те же три проверки внутри приложения, чтобы щит работал и без nginx
(локальный запуск, Compose без прокси) и чтобы его можно было проверить обычными pytest-тестами
с подменой IP (`webapp.client_ip`) и заголовков.

Порядок проверок: доверенный адрес пропускается -> бан (403) -> дата-центр (403) -> User-Agent (403) -> лимит (429).

Баны (временные и перманентные) хранятся в таблице banned_ips и целиком в памяти процесса: на запрос SQLite не читается.
Вызвать бан из другого кода (например, из ловушек форм) можно через `app.state.ban_ip(ip, reason, ttl_seconds)`.
"""
from bisect import bisect_right
from collections import deque
from collections.abc import Callable, Iterable
from contextlib import closing
import ipaddress
import os
from pathlib import Path
import re
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from shop_api import connect

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Шаблоны User-Agent. Должны совпадать с картой $bad_ua в nginx/shield.conf:
# тест test_ua_patterns_match_nginx сравнивает их и ловит расхождение.
BAD_UA_PATTERNS = (
    r'^(curl|wget|httpie|python-requests|python-urllib|python-httpx|python/|aiohttp|go-http-client|okhttp|java/|libwww-perl|scrapy|apache-httpclient|node-fetch|undici|axios|postmanruntime|insomnia|guzzlehttp|php/|ruby|mechanize)',
    r'(sqlmap|nikto|nmap|masscan|zgrab|nuclei|dirbuster|gobuster|wfuzz|hydra|acunetix|nessus|openvas|wpscan)',
    r'(headlesschrome|phantomjs|selenium|puppeteer|playwright|webdriver)',
    r'(crawl|spider|scraper|ahrefsbot|semrushbot|mj12bot|dotbot|petalbot|bytespider|dataforseobot|blexbot|amazonbot|gptbot|ccbot|claudebot)',
)

# Схема таблицы банов совпадает с prepare_database (shop_api.py); IF NOT EXISTS делает повторное создание безвредным.
BANNED_IPS_DDL = (
    'CREATE TABLE IF NOT EXISTS banned_ips (ip TEXT PRIMARY KEY, reason TEXT NOT NULL, banned_until REAL)',
    'CREATE INDEX IF NOT EXISTS banned_ips_until ON banned_ips(banned_until)',
)

WINDOW_SECONDS = 60
DEFAULT_RATE_PER_MINUTE = 120


def load_networks(path: str | Path | None) -> list[IPNetwork]:
    """Читает файл в формате nginx geo (`<сеть> 1;`, комментарии после #). Нет файла -> пустой список."""
    networks: list[IPNetwork] = []
    if path and Path(path).is_file():
        for line in Path(path).read_text(encoding='utf-8').splitlines():
            line = line.split('#', 1)[0].strip().rstrip(';').strip()
            if not line:
                continue
            try:
                networks.append(ipaddress.ip_network(line.split()[0], strict=False))
            except ValueError:
                continue
    return networks


class NetworkSet:
    """Набор сетей с быстрой проверкой принадлежности адреса: слияние и бинарный поиск."""

    def __init__(self, networks: Iterable[IPNetwork] = ()) -> None:
        """Сливает пересекающиеся сети отдельно для IPv4 и IPv6 и запоминает границы диапазонов."""
        networks = list(networks)
        self._starts: dict[int, list[int]] = {4: [], 6: []}
        self._ends: dict[int, list[int]] = {4: [], 6: []}
        for version in (4, 6):
            merged = sorted(
                ipaddress.collapse_addresses([n for n in networks if n.version == version]),
                key=lambda network: network.network_address,
            )
            self._starts[version] = [int(n.network_address) for n in merged]
            self._ends[version] = [int(n.broadcast_address) for n in merged]

    def __contains__(self, address: IPAddress) -> bool:
        """Возвращает True, если адрес входит в одну из сетей набора."""
        index = bisect_right(self._starts[address.version], int(address)) - 1
        return index >= 0 and int(address) <= self._ends[address.version][index]


def parse_address(value: str) -> IPAddress | None:
    """Разбирает строку в IP-адрес (IPv4-в-IPv6 приводится к IPv4); не адрес даёт None."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def shield_options(root: str | Path) -> dict[str, Any]:
    """Собирает настройки щита из окружения; файлы со списками лежат в nginx/ и общие с nginx."""
    return {
        'datacenter_networks': load_networks(
            os.environ.get('SHIELD_DATACENTER_FILE') or Path(root) / 'nginx' / 'datacenter_ips.conf'),
        'trusted_networks': load_networks(
            os.environ.get('SHIELD_TRUSTED_FILE') or Path(root) / 'nginx' / 'trusted_ips.conf'),
        'rate_per_minute': int(os.environ.get('SHIELD_RATE_PER_MINUTE', DEFAULT_RATE_PER_MINUTE)),
    }


class Shield:
    """ASGI-middleware сетевого щита. `client_ip` вызывается на каждый запрос, поэтому его можно подменить в тестах."""

    def __init__(self, app: ASGIApp | None, *, client_ip: Callable[[Request], str],
                 datacenter_networks: Iterable[IPNetwork] = (), trusted_networks: Iterable[IPNetwork] = (),
                 rate_per_minute: int = DEFAULT_RATE_PER_MINUTE,
                 bad_ua_patterns: Iterable[str] = BAD_UA_PATTERNS,
                 clock: Callable[[], float] = time.monotonic, database: str | Path | None = None,
                 wall_clock: Callable[[], float] = time.time) -> None:
        """Запоминает приложение и настройки.

        clock отсчитывает окно лимита, wall_clock задаёт срок банов (он хранится в SQLite, поэтому нужен календарный
        отсчёт); оба можно подменить, чтобы тестировать лимит и срок бана без ожидания. Без database баны живут
        только в памяти. Активные баны подгружает load_bans() при старте приложения.
        """
        self.app, self.client_ip = app, client_ip
        self.datacenter, self.trusted = NetworkSet(datacenter_networks), NetworkSet(trusted_networks)
        self.rate, self.clock = rate_per_minute, clock
        self.bad_ua = [re.compile(pattern, re.IGNORECASE) for pattern in bad_ua_patterns]
        self.hits: dict[str, deque[float]] = {}
        self.calls = 0
        self.database, self.wall_clock = database, wall_clock
        self.bans: dict[str, float | None] = {}   # адрес -> конец бана (epoch) или None для перманентного

    def load_bans(self) -> None:
        """Загружает активные баны из SQLite в память; просроченные удаляет из таблицы и не учитывает."""
        self.bans = {}
        if self.database is None:
            return
        with closing(connect(self.database)) as conn, conn:
            for statement in BANNED_IPS_DDL:
                conn.execute(statement)
            conn.execute('DELETE FROM banned_ips WHERE banned_until IS NOT NULL AND banned_until <= ?',
                         (self.wall_clock(),))
            rows = conn.execute('SELECT ip, banned_until FROM banned_ips').fetchall()
        self.bans = {row['ip']: row['banned_until'] for row in rows}

    @staticmethod
    def ban_key(ip: str) -> str:
        """Приводит адрес к каноническому виду, в котором он хранится в банах (IPv4-в-IPv6 становится IPv4)."""
        address = parse_address(ip)
        return str(address) if address is not None else ip

    def ban_ip(self, ip: str, reason: str, ttl_seconds: float | None = None) -> None:
        """Банит адрес: ttl_seconds=None навсегда, число секунд на это время.

        Пишет в SQLite (INSERT OR REPLACE, повторный бан заменяет прежний) и сразу обновляет память.
        """
        key = self.ban_key(ip)
        until = None if ttl_seconds is None else self.wall_clock() + ttl_seconds
        if self.database is not None:
            with closing(connect(self.database)) as conn, conn:
                conn.execute('INSERT OR REPLACE INTO banned_ips (ip, reason, banned_until) VALUES (?, ?, ?)',
                             (key, reason, until))
        self.bans[key] = until

    def is_banned(self, ip: str) -> bool:
        """Проверяет бан только по памяти (O(1), без SQLite); просроченный бан убирает из памяти."""
        key = self.ban_key(ip)
        if key not in self.bans:
            return False
        until = self.bans[key]
        if until is None or until > self.wall_clock():
            return True
        self.bans.pop(key, None)   # строку в таблице удалит следующая загрузка
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Пропускает запрос дальше или отвечает 403/429; не HTTP-запросы (websocket, lifespan) не трогает."""
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request = Request(scope)
        verdict = self.check(self.client_ip(request), request.headers.get('user-agent', ''))
        if verdict is None:
            return await self.app(scope, receive, send)
        status, message = verdict
        headers = {'Retry-After': str(WINDOW_SECONDS)} if status == 429 else None
        await JSONResponse({'error': message}, status_code=status, headers=headers)(scope, receive, send)

    def check(self, ip: str, user_agent: str) -> tuple[int, str] | None:
        """Применяет проверки по порядку; возвращает (статус, сообщение) для блокировки или None, если пропускаем."""
        address = parse_address(ip)
        if address is not None and address in self.trusted:
            return None
        if self.is_banned(ip):
            return 403, 'Доступ запрещён: адрес заблокирован.'
        if address is not None and address in self.datacenter:
            return 403, 'Доступ запрещён: адрес дата-центра.'
        if not user_agent or any(pattern.search(user_agent) for pattern in self.bad_ua):
            return 403, 'Доступ запрещён: подозрительный User-Agent.'
        if self.too_many(ip):
            return 429, 'Слишком много запросов. Подождите минуту.'
        return None

    def too_many(self, ip: str) -> bool:
        """Учитывает запрос в скользящем окне в минуту и сообщает, превышен ли лимит для этого адреса."""
        now = self.clock()
        window = self.hits.setdefault(ip, deque())
        while window and now - window[0] >= WINDOW_SECONDS:
            window.popleft()
        if len(window) >= self.rate:
            return True
        window.append(now)
        self.calls += 1
        if self.calls % 1000 == 0:
            self.hits = {key: value for key, value in self.hits.items()
                         if value and now - value[-1] < WINDOW_SECONDS}
        return False
