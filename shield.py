"""Второй уровень сетевого щита в приложении: IP дата-центров, User-Agent, лимит запросов в минуту.

Первым уровнем остаётся nginx (nginx/shield.conf, лимиты в nginx/nginx.conf): он отсекает трафик до Python.
Этот модуль повторяет те же три проверки внутри приложения, чтобы щит работал и без nginx
(локальный запуск, Compose без прокси) и чтобы его можно было проверить обычными pytest-тестами
с подменой IP (`webapp.client_ip`) и заголовков.

Порядок проверок: доверенный адрес пропускается -> дата-центр (403) -> User-Agent (403) -> лимит (429).
"""
from bisect import bisect_right
from collections import deque
import ipaddress
import os
from pathlib import Path
import re
import time

from starlette.requests import Request
from starlette.responses import JSONResponse

# Шаблоны User-Agent. Должны совпадать с картой $bad_ua в nginx/shield.conf:
# тест test_ua_patterns_match_nginx сравнивает их и ловит расхождение.
BAD_UA_PATTERNS = (
    r'^(curl|wget|httpie|python-requests|python-urllib|python-httpx|python/|aiohttp|go-http-client|okhttp|java/|libwww-perl|scrapy|apache-httpclient|node-fetch|undici|axios|postmanruntime|insomnia|guzzlehttp|php/|ruby|mechanize)',
    r'(sqlmap|nikto|nmap|masscan|zgrab|nuclei|dirbuster|gobuster|wfuzz|hydra|acunetix|nessus|openvas|wpscan)',
    r'(headlesschrome|phantomjs|selenium|puppeteer|playwright|webdriver)',
    r'(crawl|spider|scraper|ahrefsbot|semrushbot|mj12bot|dotbot|petalbot|bytespider|dataforseobot|blexbot|amazonbot|gptbot|ccbot|claudebot)',
)

WINDOW_SECONDS = 60
DEFAULT_RATE_PER_MINUTE = 120


def load_networks(path):
    """Читает файл в формате nginx geo (`<сеть> 1;`, комментарии после #). Нет файла -> пустой список."""
    networks = []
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
    """Быстрая проверка адреса по тысячам сетей: слияние и бинарный поиск."""

    def __init__(self, networks=()):
        networks = list(networks)
        self._starts, self._ends = {4: [], 6: []}, {4: [], 6: []}
        for version in (4, 6):
            merged = sorted(
                ipaddress.collapse_addresses([n for n in networks if n.version == version]),
                key=lambda network: network.network_address,
            )
            self._starts[version] = [int(n.network_address) for n in merged]
            self._ends[version] = [int(n.broadcast_address) for n in merged]

    def __contains__(self, address):
        index = bisect_right(self._starts[address.version], int(address)) - 1
        return index >= 0 and int(address) <= self._ends[address.version][index]


def parse_address(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def shield_options(root):
    """Настройки из окружения; файлы со списками лежат в nginx/ и общие с nginx."""
    return {
        'datacenter_networks': load_networks(
            os.environ.get('SHIELD_DATACENTER_FILE') or Path(root) / 'nginx' / 'datacenter_ips.conf'),
        'trusted_networks': load_networks(
            os.environ.get('SHIELD_TRUSTED_FILE') or Path(root) / 'nginx' / 'trusted_ips.conf'),
        'rate_per_minute': int(os.environ.get('SHIELD_RATE_PER_MINUTE', DEFAULT_RATE_PER_MINUTE)),
    }


class Shield:
    """ASGI middleware. `client_ip` вызывается на каждый запрос, поэтому его можно подменить в тестах."""

    def __init__(self, app, *, client_ip, datacenter_networks=(), trusted_networks=(),
                 rate_per_minute=DEFAULT_RATE_PER_MINUTE, bad_ua_patterns=BAD_UA_PATTERNS,
                 clock=time.monotonic):
        self.app, self.client_ip = app, client_ip
        self.datacenter, self.trusted = NetworkSet(datacenter_networks), NetworkSet(trusted_networks)
        self.rate, self.clock = rate_per_minute, clock
        self.bad_ua = [re.compile(pattern, re.IGNORECASE) for pattern in bad_ua_patterns]
        self.hits, self.calls = {}, 0

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        request = Request(scope)
        verdict = self.check(self.client_ip(request), request.headers.get('user-agent', ''))
        if verdict is None:
            return await self.app(scope, receive, send)
        status, message = verdict
        headers = {'Retry-After': str(WINDOW_SECONDS)} if status == 429 else None
        await JSONResponse({'error': message}, status_code=status, headers=headers)(scope, receive, send)

    def check(self, ip, user_agent):
        address = parse_address(ip)
        if address is not None and address in self.trusted:
            return None
        if address is not None and address in self.datacenter:
            return 403, 'Доступ запрещён: адрес дата-центра.'
        if not user_agent or any(pattern.search(user_agent) for pattern in self.bad_ua):
            return 403, 'Доступ запрещён: подозрительный User-Agent.'
        if self.too_many(ip):
            return 429, 'Слишком много запросов. Подождите минуту.'
        return None

    def too_many(self, ip):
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
