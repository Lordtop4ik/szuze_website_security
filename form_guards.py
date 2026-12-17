"""Третий уровень защиты приложения (Рубеж 3): CSS-honeypot, prompt injection, HMAC-тайминг и headless-сигналы.

Модуль проверяет данные HTML-форм входа и регистрации до обращения к БД и проверки пароля:
1. CSS-honeypot (`company_website`) и маркер ИИ-агента (`AI-AGENT-CHECK`) -> 403 + бан IP через коллбэк;
2. Клиентские сигналы (`client_signals`) -> 403 при явном признаке автоматизации (`webdriver=1`);
3. Тайминг заполнения (`form_token`) -> проверка HMAC-подписи времени выдачи формы и минимальной задержки.
"""

from collections.abc import Callable, Mapping
import hashlib
import hmac
import json
import math
import os
import secrets
import time

from shop_api import ApiError

DEFAULT_FORM_MIN_SECONDS = 0.0
AI_TRAP_MARKER = 'AI-AGENT-CHECK'
BLOCKED_MESSAGE = 'Доступ запрещён.'
SOFT_SIGNAL_REASONS = frozenset({
    'no-input', 'too-fast', 'patched-navigator', 'patched-getter', 'iframe-mismatch',
})

BanCallback = Callable[[str, str], None]


class FormGuard:
    """Набор проверок форм входа и регистрации.

    Экземпляр хранит только конфигурацию (секретный ключ HMAC, минимальное время заполнения и источник часов)
    и не сохраняет состояние отдельных HTTP-запросов, поэтому безопасен при конкурентной обработке.
    """

    def __init__(self, *, secret: bytes | None = None,
                 min_seconds: float | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        """Инициализирует защиту форм.

        `secret` задаёт ключ HMAC (по умолчанию читается из FORM_SECRET или генерируется случайно);
        `min_seconds` задаёт минимальное время заполнения в секундах (0 отключает проверку);
        `clock` позволяет подменить источник времени в тестах.
        """
        self.secret = secret or os.getenv('FORM_SECRET', '').encode() or secrets.token_bytes(32)
        if min_seconds is None:
            raw_min = (os.getenv('FORM_MIN_SECONDS') or '').strip()
            min_seconds = float(raw_min) if raw_min else DEFAULT_FORM_MIN_SECONDS
        self.min_seconds = min_seconds
        self.clock = clock

    def _sign(self, timestamp: str) -> str:
        """Вычисляет шестнадцатеричную HMAC-SHA256 подпись для строковой метки времени."""
        return hmac.new(self.secret, timestamp.encode('utf-8'), hashlib.sha256).hexdigest()

    def make_token(self) -> str:
        """Генерирует подписанный токен выдачи формы в формате `<timestamp>.<hmac_hex>`."""
        timestamp = f'{self.clock():.3f}'
        return f'{timestamp}.{self._sign(timestamp)}'

    def verify_token(self, token: str | None) -> None:
        """Проверяет подпись HMAC и соблюдение минимального интервала заполнения формы.

        При любом нарушении (отсутствие, битый формат, неверная подпись или слишком быстрая отправка)
        возвращает единое нейтральное сообщение 403, не раскрывая боту или ИИ причину отказа.
        """
        if self.min_seconds <= 0:
            return
        if not token or '.' not in token:
            raise ApiError(403, BLOCKED_MESSAGE)
        # Во времени выдачи тоже есть точка, поэтому подпись отделяется по последней.
        timestamp, signature = token.rsplit('.', 1)
        if not hmac.compare_digest(signature.encode('utf-8'), self._sign(timestamp).encode('utf-8')):
            raise ApiError(403, BLOCKED_MESSAGE)
        try:
            issued_at = float(timestamp)
        except ValueError:
            raise ApiError(403, BLOCKED_MESSAGE) from None
        if not math.isfinite(issued_at) or self.clock() - issued_at < self.min_seconds:
            raise ApiError(403, BLOCKED_MESSAGE)

    def check_honeypot(self, company_website: str | None, ip: str,
                       on_ban: BanCallback | None = None) -> None:
        """Проверяет скрытое поле-ловушку `company_website` на заполнение ботом или ИИ-агентом.

        Отсутствие поля в запросе не считается ошибкой. При наличии любого непробельного значения
        передаёт IP в `on_ban` (с источником `prompt_form` или `honeypot`) и поднимает ApiError 403.
        """
        value = (company_website or '').strip()
        if not value:
            return
        source = 'prompt_form' if AI_TRAP_MARKER in value.upper() else 'honeypot'
        if on_ban and ip:
            on_ban(ip, source)
        raise ApiError(403, BLOCKED_MESSAGE)

    def check_client_signals(self, raw_signals: str | None) -> None:
        """Отклоняет отправку с признаками автоматизации или аномального заполнения.

        Адрес не банится: фронтенд помечает так и поведенческие признаки,
        по которым может ошибочно попасть живой человек. Для мягких причин
        возвращается понятное пользователю сообщение вместо обвинения в боте.
        """
        if not raw_signals:
            return
        if 'webdriver=1' in raw_signals:
            if raw_signals.startswith('webdriver=1;'):
                reasons = {item.strip() for item in raw_signals.split(';', 1)[1].split(',') if item.strip()}
                if reasons and reasons <= SOFT_SIGNAL_REASONS:
                    if reasons == {'too-fast'}:
                        raise ApiError(403, 'Форма отправлена слишком быстро. Повторите попытку.')
                    raise ApiError(403, 'Не удалось подтвердить отправку формы. Обновите страницу и повторите попытку.')
            raise ApiError(403, 'Автоматизированные браузеры запрещены.')
        try:
            data = json.loads(raw_signals)
        except (ValueError, RecursionError):
            return
        if isinstance(data, dict) and data.get('webdriver') in (1, True, '1'):
            raise ApiError(403, 'Автоматизированные браузеры запрещены.')

    def check_submission(self, form_data: Mapping[str, str], ip: str,
                         on_ban: BanCallback | None = None) -> None:
        """Запускает полный конвейер проверок формы: honeypot -> клиентские сигналы -> тайминг HMAC."""
        self.check_honeypot(form_data.get('company_website'), ip, on_ban)
        self.check_client_signals(form_data.get('client_signals'))
        self.verify_token(form_data.get('form_token'))
