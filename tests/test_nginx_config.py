"""Синтаксис конфигов nginx: каждый основной конфиг (nginx/nginx*.conf) проверяется командой `nginx -t`.

Проверка идёт в одноразовом контейнере с тем же образом, что и в compose.yaml. Имя `web` из upstream
подменяется заглушкой (--add-host), а для TLS-конфига во временной папке создаётся самоподписанный сертификат.
Новый конфиг, добавленный в nginx/ по маске nginx*.conf (например, nginx.tunnel.conf), попадает в проверку сам.
Тесты пропускаются там, где нет Docker с Linux-контейнерами (например, на Windows-раннере CI).
"""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parent.parent
NGINX_IMAGE = 'nginx:1.27-alpine'   # тот же образ, что в compose.yaml
CONFIGS = sorted(path.name for path in (ROOT / 'nginx').glob('nginx*.conf'))

pytestmark = pytest.mark.skipif(
    sys.platform != 'linux' or shutil.which('docker') is None or shutil.which('openssl') is None,
    reason='нужны Docker с Linux-контейнерами и openssl',
)


@pytest.fixture(scope='module')
def certificate_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Папка с самоподписанным сертификатом: без файлов сертификата TLS-конфиг не проходит `nginx -t`."""
    directory = tmp_path_factory.mktemp('certs')
    subprocess.run(
        ['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
         '-keyout', str(directory / 'privkey.pem'), '-out', str(directory / 'fullchain.pem'),
         '-subj', '/CN=example.com'],
        check=True, capture_output=True, timeout=60,
    )
    return directory


def test_there_are_configs_to_check() -> None:
    """В nginx/ есть хотя бы основной конфиг: пустая параметризация не должна молча пропускать проверку."""
    assert 'nginx.conf' in CONFIGS


@pytest.mark.parametrize('name', CONFIGS)
def test_nginx_config_syntax_is_valid(name: str, certificate_dir: Path) -> None:
    """Команда `nginx -t` принимает конфиг вместе с подключаемыми файлами щита из nginx/."""
    result = subprocess.run(
        ['docker', 'run', '--rm', '--add-host', 'web:127.0.0.1',
         '-v', f'{ROOT / "nginx" / name}:/etc/nginx/nginx.conf:ro',
         '-v', f'{ROOT / "nginx"}:/etc/nginx/shop:ro',
         '-v', f'{certificate_dir}:/etc/nginx/certs:ro',
         NGINX_IMAGE, 'nginx', '-t'],
        capture_output=True, text=True, timeout=180,
    )
    assert result.returncode == 0, result.stderr
