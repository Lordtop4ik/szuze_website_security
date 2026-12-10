# Инструкция для подкоманды «Ловушки для ИИ и Формы»

Этот документ описывает готовые точки стыковки бэкенда для механизмов №4–5 (CSS-honeypot, невидимая prompt-инструкция для ИИ-агентов) и бонусной задачи.

## 1. Где писать код (чтобы не было конфликтов в `webapp.py`)

- **`traps.py`** — вся серверная логика ловушек. `webapp.py` уже подключён к нему, править `webapp.py` не нужно.
- **`templates/auth.html`** — HTML-разметка формы входа/регистрации (один шаблон на `/login` и `/register`; поля `username`, `password`, `csrf`, `next` сохраняем).
- **`site/styles.css`** — стили для скрытия CSS-honeypot и невидимых элементов.
- **`tests/test_traps_*.py`** — позитивные и негативные автотесты на `pytest`.

Ветку создавайте от актуального `origin/dev`, PR открывайте в `dev`.

---

## 2. Готовый HTTP-эндпоинт для Prompt Injection и JS-ловушек

```text
GET  /api/traps/{source}
POST /api/traps/{source}
```

- `{source}` — короткий идентификатор ловушки по шаблону `[a-z0-9_-]{1,32}`, например:
  - `GET /api/traps/prompt` — для невидимой prompt-инструкции в HTML (ИИ-агент переходит по ссылке / дёргает URL без CSRF);
  - `POST /api/traps/headless` — для клиентского JS-детекта (`fetch` / `navigator.sendBeacon`).
- Что делает эндпоинт:
  1. Берёт IP строго из `client_ip(request)` (бот может забанить только сам себя);
  2. Вызывает `traps.trigger_trap(request, ip=..., source=source)` → записывает бан в `banned_ips` и в память щита (`app.state.ban_ip`);
  3. Возвращает `403` с `Cache-Control: no-store`.
- Скрыт из `/docs` и `/openapi.json` (`include_in_schema=False`).
- Работает через `nginx` и Cloudflare Tunnel из коробки (все маршруты `/api/*` уже проксируются в FastAPI).

---

## 3. Хук для форм `/login` и `/register` (`traps.py`)

В `webapp.py` уже подключены две функции из `traps.py`:

1. **`form_context(request) -> dict[str, Any]`** — вызывается при `GET /login` и `GET /register` (и при повторной отрисовке формы с ошибкой). Возвращаемый словарь пробрасывается в шаблон `templates/auth.html`. Удобно, например, для передачи метки времени выдачи формы в бонусной задаче по таймингу.
2. **`check_auth_form(request, form_data, *, ip) -> None`** — вызывается в `POST /login` и `POST /register` сразу после `read_form` и проверки CSRF, **до** `authenticate_user()`.

### Пример реализации CSS-honeypot в `traps.py`

```python
from shop_api import ApiError

def check_auth_form(request: Request, form_data: Mapping[str, str], *, ip: str) -> None:
    """Проверяет скрытое поле-ловушку и время заполнения формы."""
    if form_data.get('website', '').strip():
        trigger_trap(request, ip=ip, source='honeypot')
        raise ApiError(403, 'Доступ запрещён.')
```

Если нужен перманентный бан вместо 1 часа (`DEFAULT_TRAP_BAN_TTL = 3600.0`), передайте `ttl_seconds=None`:

```python
trigger_trap(request, ip=ip, source='honeypot', ttl_seconds=None)
```

При выключенном щите (`SHIELD_ENABLED=0`) `app.state.ban_ip` — безопасная заглушка, поэтому вызов `trigger_trap()` никогда не падает с `AttributeError`.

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
