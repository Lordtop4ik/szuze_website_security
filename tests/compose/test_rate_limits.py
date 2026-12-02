"""Лимиты частоты nginx. Тесты исчерпывают лимиты адреса клиента, поэтому запускаются последними."""
import httpx
import pytest

pytestmark = pytest.mark.rate_limited


def test_api_scraper_with_browser_user_agent_hits_the_limit(browser: httpx.Client) -> None:
    """Бот с поддельным браузерным User-Agent, быстро собирающий каталог, упирается в лимит API (429)."""
    codes = [browser.get('/api/products', params={'q': str(i)}).status_code for i in range(45)]
    assert 200 in codes and 429 in codes


def test_login_form_brute_force_hits_the_limit(browser: httpx.Client) -> None:
    """Бот, перебирающий форму входа, упирается в лимит формы (429)."""
    codes = [browser.get('/login').status_code for _ in range(12)]
    assert 200 in codes and 429 in codes
