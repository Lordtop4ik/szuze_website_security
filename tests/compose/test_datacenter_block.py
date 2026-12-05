"""Фильтр по IP дата-центров на реальном nginx.

Ваш адрес в списке не числится, поэтому проверка включается вручную: добавьте адрес шлюза Docker
(виден в logs/access.log, например 172.18.0.1) в nginx/datacenter_ips.conf строкой `172.18.0.0/16 1;`,
выполните `docker compose restart nginx web` и запустите тест с COMPOSE_EXPECT_DATACENTER_BLOCK=1.
После проверки удалите строку и снова перезапустите nginx и web.
"""
import os

import httpx
import pytest


@pytest.mark.skipif(os.environ.get('COMPOSE_EXPECT_DATACENTER_BLOCK') != '1',
                    reason='включается вручную: COMPOSE_EXPECT_DATACENTER_BLOCK=1')
def test_datacenter_address_is_blocked_even_for_a_browser(browser: httpx.Client) -> None:
    """Адрес из списка дата-центров получает 403, даже если User-Agent браузерный."""
    assert browser.get('/').status_code == 403
