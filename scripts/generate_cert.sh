#!/bin/sh
# Создаёт самоподписанный сертификат для примера TLS-конфигурации: nginx/certs/fullchain.pem и privkey.pem.
# Использование: scripts/generate_cert.sh [домен]   (по умолчанию example.com, как в nginx/nginx.prod.conf)
# Браузер покажет предупреждение о ненадёжном сертификате: для демонстрации это нормально.
# Для настоящего сайта положите в nginx/certs/ свои сертификат и ключ под теми же именами.
set -eu
domain="${1:-example.com}"
directory="$(dirname "$0")/../nginx/certs"
mkdir -p "$directory"
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$directory/privkey.pem" -out "$directory/fullchain.pem" \
    -subj "/CN=$domain" -addext "subjectAltName=DNS:$domain"
chmod 600 "$directory/privkey.pem"
echo "Сертификат для $domain записан в $directory"
