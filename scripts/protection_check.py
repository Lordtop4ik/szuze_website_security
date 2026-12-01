"""Проверка сетевого щита на работающем стенде: имитирует ботов и показывает, что отсекается.

Только стандартная библиотека, запуск: python3 scripts/protection_check.py   (или make protection-check)

Режимы:
  nginx (по умолчанию)  стенд через Compose: http://localhost, проверяются nginx и порт 8000
  app                   только приложение: SHIELD_ENABLED=1 make run, адрес http://localhost:8000

Проверки с лимитами расходуют лимиты вашего IP. После запуска подождите минуту,
прежде чем открывать сайт в браузере.
"""
import argparse
import http.client
import socket
import sys
import time
from urllib.parse import urlsplit

BROWSER = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
           'Chrome/124.0 Safari/537.36')
TOOLS = {
    'наивный бот: python-requests': 'python-requests/2.31.0',
    'наивный бот: curl': 'curl/8.5.0',
    'наивный бот: wget': 'Wget/1.21.4',
    'наивный бот: Go-http-client': 'Go-http-client/1.1',
    'наивный бот: Scrapy': 'Scrapy/2.11.0 (+https://scrapy.org)',
    'сканер уязвимостей: sqlmap': 'sqlmap/1.7.2#stable (https://sqlmap.org)',
    'headless-браузер': 'Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/124.0 Safari/537.36',
    'сборщик контента: AhrefsBot': 'Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)',
}


class Result:
    def __init__(self, status=None, headers=None, error=None):
        self.status, self.headers, self.error = status, headers or {}, error


def send(base, method='GET', path='/', headers=None, body=None, timeout=5):
    """Один запрос; ошибка соединения возвращается в Result.error, а не бросается."""
    parts = urlsplit(base)
    headers = {'User-Agent': BROWSER, 'Connection': 'close', **(headers or {})}
    try:
        connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=timeout)
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        response.read()
        result = Result(response.status, {k.lower(): v for k, v in response.getheaders()})
        connection.close()
        return result
    except (OSError, http.client.HTTPException) as error:
        return Result(error=type(error).__name__)


class Report:
    def __init__(self):
        self.failed = 0

    def check(self, name, ok, detail=''):
        print(f'{"PASS" if ok else "FAIL"}  {name}' + (f'  ({detail})' if detail else ''))
        if not ok:
            self.failed += 1


def burst(base, path_for, count, headers=None):
    return [send(base, path=path_for(i), headers=headers) for i in range(count)]


def check_user_agents(report, base, probe_path):
    report.check('браузер проходит', send(base, path=probe_path).status == 200)
    for name, agent in TOOLS.items():
        result = send(base, path=probe_path, headers={'User-Agent': agent})
        report.check(f'{name} получает 403', result.status == 403, result.status or result.error)
    result = send(base, path=probe_path, headers={'User-Agent': ''})
    report.check('бот без User-Agent получает 403', result.status == 403, result.status or result.error)


def run_nginx(report, base, args):
    host = urlsplit(base)
    if args.expect_datacenter_block:
        result = send(base)
        report.check('адрес в списке дата-центров: даже браузер получает 403', result.status == 403,
                     result.status or result.error)
        print('Подсказка: после проверки удалите добавленную строку из nginx/datacenter_ips.conf '
              'и выполните docker compose restart nginx')
        return
    check_user_agents(report, base, '/')
    for path in ('/docs', '/redoc', '/openapi.json'):
        report.check(f'{path} закрыт (404)', send(base, path=path).status == 404)
    report.check('чужой Host: соединение закрывается без ответа',
                 send(base, headers={'Host': 'evil.example'}).status is None)
    report.check('метод DELETE запрещён (405)', send(base, 'DELETE').status == 405)
    big = send(base, 'POST', '/api/orders', body=b'x' * 40_000,
               headers={'Content-Type': 'application/json'})
    report.check('тело больше 32 КБ отклоняется (413)', big.status == 413, big.status or big.error)
    if not args.skip_direct:
        try:
            socket.create_connection((host.hostname, 8000), timeout=2).close()
            opened = True
        except OSError:
            opened = False
        report.check('порт приложения 8000 снаружи закрыт', not opened,
                     'открыт: нормально только для make run' if opened else '')
    api = burst(base, lambda i: f'/api/products?q={i}', 45)
    codes = [r.status for r in api]
    report.check('бот с поддельным браузерным UA упирается в лимит API (429)',
                 200 in codes and 429 in codes, f'200: {codes.count(200)}, 429: {codes.count(429)}')
    login = burst(base, lambda i: '/login', 12)
    codes = [r.status for r in login]
    report.check('перебор формы входа упирается в лимит (429)',
                 200 in codes and 429 in codes, f'200: {codes.count(200)}, 429: {codes.count(429)}')


def run_app(report, base, args):
    check_user_agents(report, base, '/api/products')
    results = burst(base, lambda i: '/api/products', args.rate + 10)
    codes = [r.status for r in results]
    limited = next((r for r in results if r.status == 429), None)
    report.check(f'после {args.rate} запросов в минуту приходит 429', limited is not None,
                 f'200: {codes.count(200)}, 429: {codes.count(429)}')
    report.check('ответ 429 содержит Retry-After', bool(limited and limited.headers.get('retry-after')))


def main():
    parser = argparse.ArgumentParser(description='Проверка сетевого щита (имитация ботов).')
    parser.add_argument('--mode', choices=('nginx', 'app'), default='nginx')
    parser.add_argument('--url', help='адрес стенда (по умолчанию http://localhost или http://localhost:8000)')
    parser.add_argument('--rate', type=int, default=120, help='лимит приложения в минуту (режим app)')
    parser.add_argument('--skip-direct', action='store_true', help='не проверять закрытость порта 8000')
    parser.add_argument('--expect-datacenter-block', action='store_true',
                        help='ваш адрес временно добавлен в nginx/datacenter_ips.conf: ждём 403 даже для браузера')
    args = parser.parse_args()
    base = args.url or ('http://localhost' if args.mode == 'nginx' else 'http://localhost:8000')

    started = send(base, path='/', timeout=3)
    if started.status is None and not args.expect_datacenter_block:
        print(f'Стенд недоступен по адресу {base} ({started.error}). Запустите: docker compose up --build -d')
        return 2
    report = Report()
    print(f'Проверяю {base}, режим {args.mode}\n')
    (run_nginx if args.mode == 'nginx' else run_app)(report, base, args)
    print(f'\n{"Всё в порядке" if not report.failed else f"Не пройдено проверок: {report.failed}"}. '
          'Подождите минуту, пока восстановятся лимиты вашего IP.')
    return 1 if report.failed else 0


if __name__ == '__main__':
    sys.exit(main())
