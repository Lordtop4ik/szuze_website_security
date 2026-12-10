"""Локальный сервер магазина и упаковка статической версии."""

import argparse
from collections.abc import Iterator
import os
from pathlib import Path
import tempfile
from typing import NoReturn
import zipfile


def raise_walk_error(error: OSError) -> NoReturn:
    """Пробрасывает ошибку обхода файловой системы из os.walk без молчаливого пропуска."""
    raise error


def site_files(site: Path) -> Iterator[Path]:
    """Перебирает обычные файлы в каталоге site и запрещает символические ссылки."""
    for directory, directories, files in os.walk(site, followlinks=False, onerror=raise_walk_error):
        root = Path(directory)
        for entry in directories + files:
            path = root / entry
            if path.is_symlink() or path.is_junction():
                raise ValueError(f'Ссылка в site: {path}')
        for entry in files:
            path = root / entry
            if not path.is_file():
                raise ValueError(f'Необычный файл: {path}')
            yield path


def pack(site: Path) -> None:
    """Атомарно упаковывает содержимое site/ в архив shop.zip в корне проекта."""
    fd, name = tempfile.mkstemp(prefix='shop-', suffix='.zip', dir='.')
    os.close(fd)
    temporary = Path(name)
    try:
        with zipfile.ZipFile(
            temporary, 'w', compression=zipfile.ZIP_DEFLATED, strict_timestamps=False
        ) as archive:
            for path in site_files(site):
                archive.write(path, path.relative_to(site).as_posix())
        # Windows requires the archive to be closed before replacement.
        os.replace(temporary, 'shop.zip')
    finally:
        temporary.unlink(missing_ok=True)
    print('Ready: shop.zip (index.html at archive root)')


def parse_args(site: Path) -> argparse.Namespace:
    """Разбирает аргументы CLI и проверяет наличие site/index.html."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--pack', action='store_true', help='Упаковать site/ в shop.zip')
    args = parser.parse_args()
    if not (site / 'index.html').is_file():
        parser.error('Запустите из корня проекта: нет site/index.html')
    return args


def run_server() -> None:
    """Запускает Uvicorn с FastAPI-приложением магазина и настройками прокси из окружения."""
    # Keep packaging available without server dependencies.
    import uvicorn

    from webapp import create_app

    # За nginx включаем PROXY_HEADERS=1: uvicorn берёт реальный IP из X-Forwarded-For.
    # '*' безопасно только пока порт web не опубликован наружу (в compose стоит expose).
    behind_proxy = os.environ.get('PROXY_HEADERS', '0') == '1'
    uvicorn.run(
        create_app(),
        host=os.environ.get('HOST', '127.0.0.1'),
        port=int(os.environ.get('PORT', '8000')),
        proxy_headers=behind_proxy,
        forwarded_allow_ips='*' if behind_proxy else None,
    )


def main() -> None:
    """Точка входа CLI: упаковывает статику при --pack или запускает сервер."""
    site = Path('site')
    if parse_args(site).pack:
        pack(site)
    else:
        run_server()


if __name__ == '__main__':
    main()
