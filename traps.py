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

DEFAULT_TRAP_BAN_TTL: float = 3600.0
SOURCE_PATTERN = re.compile(r'[a-z0-9_-]{1,32}')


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
    return {}


def check_auth_form(request: Request, form_data: Mapping[str, str], *, ip: str) -> None:
    """Проверяет отправленную форму входа или регистрации на срабатывание ловушек.

    Вызывается в `webapp.py` сразу после чтения формы и проверки CSRF, до `authenticate_user()`.
    При срабатывании ловушки следует вызвать `trigger_trap(request, ip=ip, source=...)`
    и поднять `ApiError(403, 'Доступ запрещён.')`.
    """
    return None
