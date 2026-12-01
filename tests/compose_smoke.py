"""CI check against a running Compose stack (nginx + web); recreates its containers."""
import os
import secrets
import subprocess
import time

import httpx

# nginx отвечает только на известные Host; запрос с Host: 127.0.0.1 получил бы 444.
HOST_HEADER = os.environ.get('SMOKE_HOST', 'localhost')
# nginx блокирует пустой UA и HTTP-библиотеки, поэтому тест представляется браузером.
BROWSER_UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/124.0 Safari/537.36 compose-smoke')


def wait_ready(client, seconds=60):
    """Ждём, пока сайт начнёт отвечать через nginx (после пересоздания контейнеров)."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            # Параметр обходит кэш nginx и не создаёт устаревшую запись каталога.
            if client.get('/api/products', params={'ready': secrets.token_hex(4)}).status_code == 200:
                return
        except httpx.TransportError:
            pass
        if time.monotonic() > deadline:
            raise AssertionError('Стек не ответил через nginx за отведённое время')
        time.sleep(1)


def duck_stock(client):
    # Запрос с параметром не кэшируется nginx, поэтому остаток всегда актуален.
    products = client.get('/api/products', params={'fresh': secrets.token_hex(4)}).json()
    return next(p['stock'] for p in products if p['id'] == 'duck')


def main():
    port = os.environ.get('HOST_PORT', '80')
    with httpx.Client(base_url=f'http://127.0.0.1:{port}', headers={'Host': HOST_HEADER, 'User-Agent': BROWSER_UA}, timeout=10) as client:
        wait_ready(client)
        for path in ('/', '/login', '/register'):
            assert client.get(path).status_code == 200, path
        # Проверка User-Agent на nginx: инструменты и библиотеки получают 403, до приложения не доходят.
        for agent in ('curl/8.5.0', 'python-requests/2.31.0'):
            assert client.get('/', headers={'User-Agent': agent}).status_code == 403, agent
        csrf = client.get('/api/auth/me').json()['csrf']
        username = 'smoke_' + secrets.token_hex(6)
        response = client.post('/register', data={
            'username': username, 'password': secrets.token_urlsafe(20), 'csrf': csrf,
        })
        assert response.status_code == 303, response.text
        identity = client.get('/api/auth/me').json()
        assert identity['user']['username'] == username
        order = {'items': [{'productId': 'duck', 'quantity': 1}], 'requestId': secrets.token_hex(16)}
        headers = {'X-CSRF-Token': identity['csrf']}
        created = client.post('/api/orders', json=order, headers=headers)
        assert created.status_code == 201, created.text
        stock = duck_stock(client)

        subprocess.run(['docker', 'compose', 'up', '-d', '--force-recreate', '--wait',
                        '--wait-timeout', '60'], check=True, timeout=120)
        wait_ready(client)

        assert client.get('/api/auth/me').json() == identity
        repeated = client.post('/api/orders', json=order, headers=headers)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json() == created.json()
        assert duck_stock(client) == stock
        uid = subprocess.check_output(['docker', 'compose', 'exec', '-T', 'web',
                                      'python', '-c', 'import os; print(os.getuid())'], text=True, timeout=15)
        assert uid.strip() == '65532', uid
    print('PASS Compose: pages, non-root user, persistent account/session/order/stock after recreation')


if __name__ == '__main__':
    main()
