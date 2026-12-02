"""Генератор nginx/datacenter_ips.conf: разбор источников, слияние сетей, защитные фильтры."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))

import update_datacenter_ips as gen  # noqa: E402


def test_parsers_read_provider_formats() -> None:
    """Разборщики читают форматы AWS, Google Cloud, Oracle и простой список сетей."""
    aws = json.dumps({'prefixes': [{'ip_prefix': '3.5.140.0/22'}], 'ipv6_prefixes': [{'ipv6_prefix': '2600:1f00::/24'}]})
    gcp = json.dumps({'prefixes': [{'ipv4Prefix': '34.80.0.0/15'}, {'ipv6Prefix': '2600:1900::/35'}]})
    oracle = json.dumps({'regions': [{'cidrs': [{'cidr': '129.146.0.0/21'}]}]})
    assert list(gen.parse_aws(aws)) == ['3.5.140.0/22', '2600:1f00::/24']
    assert list(gen.parse_gcp(gcp)) == ['34.80.0.0/15', '2600:1900::/35']
    assert list(gen.parse_oracle(oracle)) == ['129.146.0.0/21']
    assert list(gen.parse_lines('1.2.3.0/24 # комментарий\n\n5.6.0.0/16\n')) == ['1.2.3.0/24', '5.6.0.0/16']


def test_collect_merges_and_drops_unsafe_networks() -> None:
    """Смежные сети сливаются; мусор, частные адреса, loopback и слишком крупные сети отбрасываются."""
    networks = gen.collect([
        ['3.5.140.0/23', '3.5.142.0/23', 'мусор', None],   # сливаются в 3.5.140.0/22, мусор пропускается
        ['10.0.0.0/8', '192.168.0.0/16', '127.0.0.0/8'],    # частные и loopback не блокируем
        ['8.0.0.0/7'],                                      # слишком крупная сеть: ошибка источника
        ['2600:1f00::/24'],
    ])
    assert [str(n) for n in networks] == ['3.5.140.0/22', '2600:1f00::/24']


def test_render_uses_nginx_geo_format() -> None:
    """Результат записывается в формате nginx geo (`<сеть> 1;`) с перечнем источников в шапке."""
    text = gen.render(gen.collect([['3.5.140.0/22']]), ['aws'])
    assert '3.5.140.0/22 1;' in text.splitlines()
    assert 'Источники: aws' in text
