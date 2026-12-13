"""Точка стыковки для подкоманды «Ловушки для ИИ и Формы».

Модуль изолирует логику пассивных ловушек (CSS-honeypot, Prompt Injection, проверка времени заполнения формы,
клиентский детект headless) от маршрутов в `webapp.py`, чтобы избегать конфликтов при слиянии веток.

Все баны передаются в сетевой щит через `request.app.state.ban_ip(ip, reason, ttl_seconds)`.
При выключенном щите (`SHIELD_ENABLED=0`) в `app.state.ban_ip` стоит безопасная заглушка.
"""
from collections.abc import Mapping
import re
from typing import Any

from fastapi import Request

from form_guards import FormGuard

DEFAULT_TRAP_BAN_TTL: float = 3600.0
SOURCE_PATTERN = re.compile(r'[a-z0-9_-]{1,32}')

_default_guard = FormGuard()

def get_guard(request: Request) -> FormGuard:
    """Возвращает FormGuard из app.state (если настроен в тестах) или экземпляр по умолчанию."""
    return getattr(request.app.state, 'form_guard', _default_guard)

def is_valid_source(source: str) -> bool:
    """Проверяет формат идентификатора ловушки для маршрута `/api/traps/{source}`."""
    return bool(SOURCE_PATTERN.fullmatch(source))


def trigger_trap(
    request: Request,
    *,
    ip: str,
    source: str,
    ttl_seconds: float | None = DEFAULT_TRAP_BAN_TTL,
) -> None:
    """Регистрирует срабатывание ловушки и передаёт IP отправителя в контур банов щита."""
    request.app.state.ban_ip(ip, f'trap:{source}', ttl_seconds)


def form_context(request: Request) -> dict[str, Any]:
    """Возвращает дополнительные переменные контекста для шаблона `templates/auth.html`.

    Используется при отрисовке `GET /login` и `GET /register` (например, чтобы передать
    метку времени выдачи формы для бонусной проверки скорости заполнения).
    """
    return {'form_token': get_guard(request).make_token()}


def check_auth_form(request: Request, form_data: Mapping[str, str], *, ip: str) -> None:
    guard = get_guard(request)
    guard.ban_ip = lambda bad_ip: trigger_trap(request, ip=bad_ip, source='form_trap')
    guard.check_submission(dict(form_data), ip)
