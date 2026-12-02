"""Собирает диапазоны дата-центров и облаков в nginx/datacenter_ips.conf.

Запуск: make datacenter-ips   (или: python3 scripts/update_datacenter_ips.py)

Источники опубликованы самими провайдерами (AWS, Google Cloud, Oracle Cloud) плюс
общедоступный список диапазонов дата-центров. Недоступный источник пропускается;
если не ответил ни один, файл не перезаписывается. После обновления перечитайте
конфиг: docker compose exec nginx nginx -s reload
"""
from collections.abc import Callable, Iterable, Iterator
import ipaddress
import json
from pathlib import Path
import sys
import tempfile
import urllib.request

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

OUT = Path(__file__).resolve().parent.parent / 'nginx' / 'datacenter_ips.conf'
MIN_V4_PREFIX = 8     # сети крупнее /8 отбрасываем: это почти наверняка ошибка источника
MIN_V6_PREFIX = 16


def parse_aws(text: str) -> Iterator[str]:
    """Достаёт CIDR из ip-ranges.json Amazon Web Services (IPv4 и IPv6)."""
    data = json.loads(text)
    yield from (item['ip_prefix'] for item in data.get('prefixes', []))
    yield from (item['ipv6_prefix'] for item in data.get('ipv6_prefixes', []))


def parse_gcp(text: str) -> Iterator[str | None]:
    """Достаёт CIDR из cloud.json Google Cloud (IPv4 и IPv6)."""
    for item in json.loads(text).get('prefixes', []):
        yield item.get('ipv4Prefix') or item.get('ipv6Prefix')


def parse_oracle(text: str) -> Iterator[str]:
    """Достаёт CIDR из public_ip_ranges.json Oracle Cloud."""
    for region in json.loads(text).get('regions', []):
        for item in region.get('cidrs', []):
            yield item['cidr']


def parse_lines(text: str) -> Iterator[str]:
    """Читает список по одной сети в строке; пустые строки и комментарии после # пропускает."""
    for line in text.splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            yield line


SOURCES: dict[str, tuple[str, Callable[[str], Iterable[str | None]]]] = {
    'aws': ('https://ip-ranges.amazonaws.com/ip-ranges.json', parse_aws),
    'gcp': ('https://www.gstatic.com/ipranges/cloud.json', parse_gcp),
    'oracle': ('https://docs.oracle.com/iaas/tools/public_ip_ranges.json', parse_oracle),
    'datacenter-list': (
        'https://raw.githubusercontent.com/X4BNet/lists_vpn/main/output/datacenter/ipv4.txt',
        parse_lines,
    ),
}


def usable(network: IPNetwork) -> bool:
    """Отбрасывает частные, loopback, link-local, multicast и слишком крупные сети: их блокировать нельзя."""
    if network.is_private or network.is_loopback or network.is_link_local or network.is_multicast:
        return False
    return network.prefixlen >= (MIN_V4_PREFIX if network.version == 4 else MIN_V6_PREFIX)


def collect(chunks: Iterable[Iterable[str | None]]) -> list[IPNetwork]:
    """Объединяет CIDR из разных источников в отсортированный список сетей без пересечений."""
    nets: dict[int, list[IPNetwork]] = {4: [], 6: []}
    for chunk in chunks:
        for raw in chunk:
            try:
                network = ipaddress.ip_network(raw.strip(), strict=False)
            except (ValueError, AttributeError):
                continue
            if usable(network):
                nets[network.version].append(network)
    merged: list[IPNetwork] = []
    for version in (4, 6):
        merged.extend(ipaddress.collapse_addresses(nets[version]))
    return merged


def render(networks: list[IPNetwork], sources: list[str]) -> str:
    """Формирует содержимое nginx/datacenter_ips.conf в формате nginx geo."""
    header = (
        '# Диапазоны дата-центров и облаков. ФАЙЛ ГЕНЕРИРУЕТСЯ: make datacenter-ips\n'
        f'# Источники: {", ".join(sources) or "нет"}. Сетей: {len(networks)}.\n'
        '# Формат: <сеть> 1;\n'
    )
    return header + ''.join(f'{network} 1;\n' for network in networks)


def fetch(url: str) -> str:
    """Скачивает текст по адресу (тайм-аут 30 секунд)."""
    request = urllib.request.Request(url, headers={'User-Agent': 'shop-datacenter-ips/1.0'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode('utf-8')


def main() -> int:
    """Собирает все доступные источники и записывает список; возвращает код завершения (1, если не ответил ни один)."""
    chunks: list[list[str | None]] = []
    used: list[str] = []
    for name, (url, parser) in SOURCES.items():
        try:
            chunks.append(list(parser(fetch(url))))
            used.append(name)
            print(f'ok    {name}: {len(chunks[-1])} записей')
        except Exception as error:  # noqa: BLE001 - любой сбой источника не должен ронять скрипт
            print(f'пропуск {name}: {error}', file=sys.stderr)
    if not used:
        print('Ни один источник не ответил, файл не изменён.', file=sys.stderr)
        return 1
    networks = collect(chunks)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=OUT.parent, delete=False) as handle:
        handle.write(render(networks, used))
    Path(handle.name).chmod(0o644)
    Path(handle.name).replace(OUT)
    print(f'Записано {len(networks)} сетей в {OUT}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
