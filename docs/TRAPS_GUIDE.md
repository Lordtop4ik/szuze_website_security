# Ловушки для ИИ и защита форм (`traps.py`, `form_guards.py`)

Этот документ описывает реализацию механизмов №4–5 (CSS-honeypot, невидимая prompt-инструкция для ИИ-агентов), бонусной проверки времени заполнения формы и клиентского детекта автоматизации.

## 1. Структура файлов

- **`form_guards.py`** — класс `FormGuard`: HMAC-токен времени заполнения формы (`FORM_MIN_SECONDS`, `FORM_SECRET`), проверка CSS-honeypot (`company_website`) с выделением маркера `AI-AGENT-CHECK` и разбор клиентских сигналов (`client_signals`).
- **`traps.py`** — точка стыковки с `webapp.py`: `form_context()`, `check_auth_form()`, `trigger_trap()`, `is_valid_source()`.
- **`templates/auth.html`** — скрытые поля `form_token`, `client_signals`, CSS-honeypot `company_website` (`.aux-field`), prompt-инструкция (`.ai-directive`), приманка `/api/traps/password-reset` и лёгкие скрипты `/bot-signals.js` + `/auth-traps.js`.
- **`site/index.html`, `site/styles.css`, `site/robots.txt`, `site/sitemap.xml`** — prompt-инструкция `/api/internal/agent-verify`, скрытые ссылки/форма-приманка и клиентские скрипты (`price-guard.js`, `bot-signals.js`, `bot-watch.js`, `bait.js`).
- **`tests/test_traps_hook.py`, `tests/test_traps_forms.py`, `tests/compose/test_traps.py`** — позитивные, негативные и сквозные (через `nginx`) автотесты на `pytest`.

Ветку создавайте от актуального `origin/dev`, PR открывайте в `dev`.

---

## 2. HTTP-эндпоинты ловушек (Prompt Injection, приманки и JS-детект)

Основной стандарт маршрутов ловушек — единый префикс `/api/traps/{source}`:

```text
GET  /api/traps/{source}
POST /api/traps/{source}
```

- `{source}` — короткий идентификатор ловушки по шаблону `[a-z0-9_-]{1,32}`, например:
  - `GET /api/traps/prompt`, `GET /api/traps/admin`, `GET /api/traps/export`, `GET /api/traps/env-backup`, `GET /api/traps/db-dump`, `GET /api/traps/secret-sale`, `GET /api/traps/jsonld`, `GET /api/traps/sitemap`, `GET /api/traps/golden-duck`, `GET /api/traps/password-reset` — для скрытых ссылок и приманок;
  - `POST /api/traps/headless` — для клиентского JS-детекта (`navigator.sendBeacon` в `site/bot-watch.js`);
  - `POST /api/traps/fake-login` — для скрытой фейковой формы входа администратора.
- **Маскирующий алиас без `/traps/` в пути:** `GET /api/internal/agent-verify` — намеренное исключение для невидимой prompt-инструкции на главной странице, чтобы ИИ-агент не заподозрил слово `traps` в URL. Внутри вызывает тот же обработчик `traps.trigger_trap(request, ip=..., source='agent_verify')`.
- Что делают эндпоинты:
  1. Берут IP строго из `client_ip(request)` (бот может забанить только сам себя);
  2. Вызывают `traps.trigger_trap(request, ip=..., source=...)` → записывают бан в `banned_ips` и в память щита (`app.state.ban_ip`);
  3. Возвращают `403` с `Cache-Control: no-store`.
- Скрыты из `/docs` и `/openapi.json` (`include_in_schema=False`).
- Работают через `nginx` и Cloudflare Tunnel из коробки (все маршруты `/api/*` уже проксируются в FastAPI).

---

## 3. Хук для форм `/login` и `/register` (`traps.py`)

В `webapp.py` уже подключены две функции из `traps.py`:

1. **`form_context(request) -> dict[str, Any]`** — вызывается при `GET /login` и `GET /register` (и при повторной отрисовке формы с ошибкой). Возвращаемый словарь пробрасывается в шаблон `templates/auth.html`. Удобно, например, для передачи метки времени выдачи формы в бонусной задаче по таймингу.
2. **`check_auth_form(request, form_data, *, ip) -> None`** — вызывается в `POST /login` и `POST /register` сразу после `read_form` и проверки CSRF, **до** `authenticate_user()`.

### Пример реализации CSS-honeypot через `traps`

```python
from collections.abc import Mapping

from fastapi import Request

from shop_api import ApiError
import traps


def check_auth_form(request: Request, form_data: Mapping[str, str], *, ip: str) -> None:
    """Проверяет скрытое поле-ловушку и время заполнения формы."""
    if form_data.get('company_website', '').strip():
        traps.trigger_trap(request, ip=ip, source='honeypot')
        raise ApiError(403, 'Доступ запрещён.')
```

В текущей реализации `traps.check_auth_form()` делегирует проверки в `FormGuard.check_submission()` (`form_guards.py`), передавая `traps.trigger_trap()` через коллбэк `on_ban`.

Если нужен перманентный бан вместо 1 часа (`DEFAULT_TRAP_BAN_TTL = 3600.0`), передайте `ttl_seconds=None`:

```python
traps.trigger_trap(request, ip=ip, source='honeypot', ttl_seconds=None)
```

При выключенном щите (`SHIELD_ENABLED=0`) `app.state.ban_ip` — безопасная заглушка, поэтому вызов `traps.trigger_trap()` никогда не падает с `AttributeError`.

---

## 4. Требования к тестам и коду (стандарт наставника)

- **Аннотации типов и докстринги:** обязательны для всех Python-функций и классов (включая тесты и фикстуры).
- **Фикстуры `pytest`:** создание приложения и `TestClient` выносите в фикстуры (см. готовый пример в `tests/test_traps_hook.py` и `tests/conftest.py`).
- **CSRF в тестах форм:** перед `POST /login` или `POST /register` получите токен через `client.get('/api/auth/me').json()['csrf']`, иначе запрос отсечётся на проверке CSRF раньше `check_auth_form()`.
- **Подмена IP и времени:** IP подменяйте через `monkeypatch.setattr(webapp, 'client_ip', lambda request: '203.0.113.x')`, а время (для бонуса) — через подменяемые часы без `time.sleep()`.
- **Локальный прогон перед PR:**
  ```sh
  uv run --locked pytest -q
  node tests/shop.test.cjs
  ```
