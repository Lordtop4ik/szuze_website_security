UV ?= uv
.PHONY: run pack test docker-build docker-run up down logs smoke datacenter-ips protection-check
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
# Проверка стенда через nginx; при занятом порте 80: HOST_PORT=8080 make smoke
smoke:
	docker compose up --build -d --wait --wait-timeout 60
	$(UV) run --locked python tests/compose_smoke.py
	docker compose down
# Обновить список диапазонов дата-центров для фильтра по IP, затем перечитать конфиг nginx
datacenter-ips:
	python3 scripts/update_datacenter_ips.py
	-docker compose exec nginx nginx -s reload
# Имитация ботов: показывает, что отсекает щит (стенд должен быть запущен: make up)
protection-check:
	python3 scripts/protection_check.py
# Одиночный контейнер приложения без nginx, без тома и без сетевой защиты
docker-build:
	docker build -t shop-python .
docker-run:
	docker run --rm -p 127.0.0.1:8000:8000 shop-python
