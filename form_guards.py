"""Третий уровень сетевого щита в приложении: CSS honeypot, prompt injection, HMAC-timing, headless"""

from collections.abc import Callable
import hashlib
import hmac
import json
import os
import secrets
import time

from shop_api import ApiError

DEFAULT_FORM_MIN_SECONDS = 0.0
AI_TRAP_MARKER = 'AI-AGENT-CHECK'

class FormGuard:
    def __init__(self, *, secret: bytes | None = None,
                 min_seconds: float | None = None,
                 clock: Callable[[], float] = time.time,
                 ban_ip: Callable[[str], None] | None = None) -> None:
        self.secret = secret or os.getenv('FORM_SECRET', '').encode() or secrets.token_bytes(32)
        if min_seconds is None:
            min_seconds = float(os.getenv('FORM_MIN_SECONDS', DEFAULT_FORM_MIN_SECONDS))
        self.min_seconds = min_seconds
        self.clock = clock
        self.ban_ip = ban_ip

    def _ban(self, ip: str) -> None:
        if self.ban_ip and ip:
            self.ban_ip(ip)

    def make_token(self) -> str:
        ts = f'{self.clock():.3f}'
        sig = hmac.new(self.secret, ts.encode('utf-8'), hashlib.sha256).hexdigest()
        return f'{ts}.{sig}'

    def verify_token(self, token: str | None) -> None:
        if self.min_seconds <= 0:
            return
        if not token or '.' not in token:
            raise ApiError(403, 'Некорректный токен формы.')
        ts_str, sig = token.split('.', 1)
        expected = hmac.new(self.secret, ts_str.encode('utf-8'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ApiError(403, 'Подпись токена формы недействительна.')
        try:
            issued_at = float(ts_str)
        except ValueError:
            raise ApiError(403, 'Некорректная метка времени формы.') from None
        if self.clock() - issued_at < self.min_seconds:
            raise ApiError(403, 'Форма отправлена слишком быстро.')

    def check_honeypot(self, company_website: str | None, ip: str) -> None:
        value = (company_website or '').strip()
        if not value:
            return
        self._ban(ip)
        if AI_TRAP_MARKER in value.upper():
            raise ApiError(403, 'Обнаружен ИИ агент.')
        raise ApiError(403, 'Доступ запрещён.')

    def check_client_signals(self, raw_signals: str | None) -> None:
        if not raw_signals:
            return
        if 'webdriver=1' in raw_signals:
            raise ApiError(403, "Автоматизированные браузеры запрещены.")
        try:
            data = json.loads(raw_signals)
            if isinstance(data, dict) and data.get('webdriver') in (1, True, '1'):
                raise ApiError(403, "Автоматизированные браузеры запрещены.")
        except ValueError:
            pass

    def check_submission(self, form_data: dict[str, str], ip: str) -> None:
        self.check_honeypot(form_data.get('company_website'), ip)
        self.check_client_signals(form_data.get('client_signals'))
        self.verify_token(form_data.get('form_token'))

    def trigger_agent_trap(self, ip: str) -> None:
        self._ban(ip)
        raise ApiError(403, "Доступ запрещён.")