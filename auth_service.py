"""Проверка учётных данных, регистрация и лимит неудачных попыток входа."""

from contextlib import closing
from pathlib import Path
import re
import sqlite3
import time

from pwdlib import PasswordHash

from shop_api import ApiError, connect

passwords = PasswordHash.recommended()
DUMMY_HASH = passwords.hash('dummy-password')

# Лимит неудачных попыток входа и регистрации. Пороги, проверка и запись попыток находятся только здесь.
LOGIN_WINDOW = 900        # секунд
LOGIN_MAX_BY_IP = 10      # неудач с одного IP за окно
LOGIN_MAX_BY_USER = 20    # неудач на один аккаунт за окно


def normalize_username(username: str) -> str:
    """Приводит логин к виду, в котором он хранится и ищется: без пробелов по краям, в нижнем регистре."""
    return username.strip().lower()


def attempt_key(username: str) -> str:
    """Возвращает ключ аккаунта для подсчёта попыток: тот же нормализованный логин, что и при поиске.

    Поэтому Alice, " alice" и ALICE считаются одним аккаунтом. Срез защищает таблицу от гигантских
    строк; настоящие логины не длиннее 32 символов.
    """
    return normalize_username(username)[:64]


def throttled(database: Path, key: str, ip: str) -> bool:
    """Сообщает, исчерпал ли аккаунт (key) или адрес (ip) лимит неудачных попыток за окно LOGIN_WINDOW."""
    since = time.time() - LOGIN_WINDOW
    with closing(connect(database)) as conn:
        by_user = conn.execute('SELECT COUNT(*) FROM login_attempts WHERE ts>? AND username=?',
                               (since, key)).fetchone()[0]
        by_ip = conn.execute('SELECT COUNT(*) FROM login_attempts WHERE ts>? AND ip=?',
                             (since, ip)).fetchone()[0] if ip else 0
    return by_user >= LOGIN_MAX_BY_USER or by_ip >= LOGIN_MAX_BY_IP


def record_failure(database: Path, key: str, ip: str) -> None:
    """Записывает неудачную попытку и удаляет записи старше окна LOGIN_WINDOW."""
    with closing(connect(database)) as conn, conn:
        conn.execute('DELETE FROM login_attempts WHERE ts<?', (time.time() - LOGIN_WINDOW,))
        conn.execute('INSERT INTO login_attempts VALUES (?, ?, ?)', (key, ip, time.time()))


def register_user(database: Path, username: str, password: str) -> int:
    """Создаёт пользователя с хешем пароля и возвращает его id; занятый логин даёт ApiError 409."""
    with closing(connect(database)) as conn, conn:
        try:
            return conn.execute(
                'INSERT INTO users(username,password_hash) VALUES (?,?)',
                (username, passwords.hash(password)),
            ).lastrowid
        except sqlite3.IntegrityError:
            raise ApiError(409, 'Этот логин уже занят.') from None


def verify_credentials(database: Path, username: str, password: str) -> int:
    """Проверяет логин и пароль и возвращает id пользователя; иначе ApiError 401.

    Для несуществующего логина всё равно проверяется фиктивный хеш, чтобы время ответа не выдавало,
    есть ли такой аккаунт.
    """
    with closing(connect(database)) as conn:
        user = conn.execute('SELECT * FROM users WHERE username=?', (username,)).fetchone()
    valid = passwords.verify(password, user['password_hash'] if user else DUMMY_HASH)
    if user and valid:
        return user['id']
    raise ApiError(401, 'Неверный логин или пароль.')


def authenticate_user(database: Path, username: str, password: str, *, register: bool, ip: str = '') -> int:
    """Регистрирует или авторизует пользователя и возвращает его id.

    Сначала проверяется лимит неудачных попыток (ApiError 429), затем формат логина и пароля (422).
    Любая ошибка проверки записывается как неудачная попытка. Без ip лимит по адресу не применяется.
    """
    key = attempt_key(username)
    if throttled(database, key, ip):
        raise ApiError(429, 'Слишком много попыток. Подождите 15 минут.')
    try:
        username = normalize_username(username)
        if not re.fullmatch(r'[a-z0-9_]{3,32}', username) or not 8 <= len(password) <= 128:
            raise ApiError(422, 'Логин: 3–32 латинских буквы, цифры или _. Пароль: 8–128 символов.')
        if register:
            return register_user(database, username, password)
        return verify_credentials(database, username, password)
    except ApiError:
        record_failure(database, key, ip)
        raise
