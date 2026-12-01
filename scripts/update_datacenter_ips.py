"""Собирает диапазоны дата-центров и облаков в nginx/datacenter_ips.conf.

Запуск: make datacenter-ips   (или: python3 scripts/update_datacenter_ips.py)

Источники опубликованы самими провайдерами (AWS, Google Cloud, Oracle Cloud) плюс
общедоступный список диапазонов дата-центров. Недоступный источник пропускается;
если не ответил ни один, файл не перезаписывается. После обновления перечитайте
конфиг: docker compose exec nginx nginx -s reload
"""
import ipaddress
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / 'nginx' / 'datacenter_ips.conf'
MIN_V4_PREFIX = 8     # сети крупнее /8 отбрасываем: это почти наверняка ошибка источника
MIN_V6_PREFIX = 16


def parse_aws(text):
    data = json.loads(text)
    yield from (item['ip_prefix'] for item in data.get('prefixes', []))
    yield from (item['ipv6_prefix'] for item in data.get('ipv6_prefixes', []))


def parse_gcp(text):
    for item in json.loads(text).get('prefixes', []):
        yield item.get('ipv4Prefix') or item.get('ipv6Prefix')


def parse_oracle(text):
    for region in json.loads(text).get('regions', []):
        for item in region.get('cidrs', []):
            yield item['cidr']


def parse_lines(text):
    for line in text.splitlines():
        line = line.split('#', 1)[0].strip()
        if line:
            yield line


SOURCES = {
    'aws': ('https://ip-ranges.amazonaws.com/ip-ranges.json', parse_aws),
    'gcp': ('https://www.gstatic.com/ipranges/cloud.json', parse_gcp),
    'oracle': ('https://docs.oracle.com/iaas/tools/public_ip_ranges.json', parse_oracle),
    'datacenter-list': (
        'https://raw.githubusercontent.com/X4BNet/lists_vpn/main/output/datacenter/ipv4.txt',
        parse_lines,
    ),
}


def usable(network):
    if network.is_private or network.is_loopback or network.is_link_local or network.is_multicast:
        return False
    return network.prefixlen >= (MIN_V4_PREFIX if network.version == 4 else MIN_V6_PREFIX)


def collect(chunks):
    """chunks: итерируемые строки CIDR из разных источников -> отсортированные сети без пересечений."""
    nets = {4: [], 6: []}
    for chunk in chunks:
        for raw in chunk:
            try:
                network = ipaddress.ip_network(raw.strip(), strict=False)
            except (ValueError, AttributeError):
                continue
            if usable(network):
                nets[network.version].append(network)
    merged = []
    for version in (4, 6):
        merged.extend(ipaddress.collapse_addresses(nets[version]))
    return merged


def render(networks, sources):
    header = (
        '# Диапазоны дата-центров и облаков. ФАЙЛ ГЕНЕРИРУЕТСЯ: make datacenter-ips\n'
        f'# Источники: {", ".join(sources) or "нет"}. Сетей: {len(networks)}.\n'
        '# Формат: <сеть> 1;\n'
    )
    return header + ''.join(f'{network} 1;\n' for network in networks)


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': 'shop-datacenter-ips/1.0'})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode('utf-8')


def main():
    chunks, used = [], []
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
