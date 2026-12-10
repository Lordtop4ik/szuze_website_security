UV ?= uv
.PHONY: run pack test docker-build docker-run up down logs smoke datacenter-ips protection-check cert logrotate-install
run:
	$(UV) run --locked python main.py
pack:
	$(UV) run --locked python main.py --pack
test:
	node tests/shop.test.cjs
	$(UV) run --locked pytest -q
# Полный стенд: nginx + приложение (http://localhost, порт задаёт HOST_PORT)
up:
	docker compose up --build -d
down:
	docker compose down
logs:
	docker compose logs -f
# Проверка стенда через nginx (pytest, tests/compose); при занятом порте 80: HOST_PORT=8080 make smoke
smoke:
	docker compose up --build -d --wait --wait-timeout 60
	COMPOSE_STACK=1 $(UV) run --locked pytest -q tests/compose
	docker compose down
# Обновить список диапазонов дата-центров для фильтра по IP, перечитать конфиг nginx и перезапустить web:
# щит в приложении читает список при запуске
datacenter-ips:
	python3 scripts/update_datacenter_ips.py
	-docker compose exec nginx nginx -s reload
	-docker compose restart web
# Ротация журналов nginx (logs/*.log) на сервере: ставит правило logrotate для этого проекта
logrotate-install:
	sed "s|__LOGS__|$(CURDIR)/logs|" nginx/logrotate.conf | sudo tee /etc/logrotate.d/shop-nginx > /dev/null
	sudo logrotate --debug /etc/logrotate.d/shop-nginx
# Имитация ботов через pytest: что отсекает щит (стенд должен быть запущен: make up)
protection-check:
	COMPOSE_STACK=1 $(UV) run --locked pytest -v tests/compose/test_nginx_shield.py tests/compose/test_rate_limits.py
# Самоподписанный сертификат для примера TLS: nginx/certs/ (в git не попадает)
cert:
	scripts/generate_cert.sh
# Одиночный контейнер приложения без nginx, без тома и без сетевой защиты
docker-build:
	docker build -t shop-python .
docker-run:
	docker run --rm -p 127.0.0.1:8000:8000 shop-python
