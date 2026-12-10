"""Проверки конфигурации nginx и Docker Compose для работы за Cloudflare Tunnel."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_tunnel_nginx_restores_real_ip_and_includes_shield() -> None:
    """Конфиг nginx для туннеля восстанавливает IP из CF-Connecting-IP и включает щит."""
    conf = (ROOT / 'nginx' / 'nginx.tunnel.conf').read_text(encoding='utf-8')
    assert 'real_ip_header CF-Connecting-IP;' in conf
    assert 'set_real_ip_from 127.0.0.1;' in conf
    assert 'set_real_ip_from 172.16.0.0/12;' in conf
    assert 'include /etc/nginx/shop/shield.conf;' in conf
    assert 'include /etc/nginx/shop/shield_server.conf;' in conf


def test_tunnel_nginx_avoids_https_redirect_loop_and_hides_docs() -> None:
    """Конфиг туннеля не редиректит HTTP на HTTPS (иначе будет цикл) и закрывает документацию API."""
    conf = (ROOT / 'nginx' / 'nginx.tunnel.conf').read_text(encoding='utf-8')
    assert 'return 301 https://' not in conf
    assert 'ssl_certificate' not in conf
    assert 'location ~ ^/(docs|redoc|openapi\\.json)$ { return 404; }' in conf
    assert 'proxy_set_header X-Forwarded-Proto https;' in conf


def test_compose_tunnel_enables_secure_cookies_and_cloudflared() -> None:
    """Compose-оверлей для туннеля включает COOKIE_SECURE=1, закрывает порт nginx наружу и поднимает cloudflared."""
    compose = (ROOT / 'compose.tunnel.yaml').read_text(encoding='utf-8')
    assert 'ports: !reset []' in compose
    assert 'COOKIE_SECURE: "1"' in compose
    assert 'cloudflare/cloudflared' in compose
    assert 'CLOUDFLARE_TUNNEL_TOKEN' in compose
