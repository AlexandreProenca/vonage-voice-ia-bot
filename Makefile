SHELL := /usr/bin/env bash

DOCKER_BIN := $(shell if command -v docker >/dev/null 2>&1; then command -v docker; elif test -x /Applications/Docker.app/Contents/Resources/bin/docker; then echo /Applications/Docker.app/Contents/Resources/bin/docker; fi)
DOCKER_PATH := /Applications/Docker.app/Contents/Resources/bin:/Applications/Docker.app/Contents/Resources/cli-plugins:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
DOCKER := PATH=$(DOCKER_PATH) $(DOCKER_BIN)
PYTHON ?= .venv/bin/python
PIP ?= .venv/bin/pip
DEPLOY_SCRIPT := scripts/deploy-n8nserver.sh

.DEFAULT_GOAL := help

OBS_COMPOSE := -f docker-compose.yml -f docker-compose.observability.yml

.PHONY: help venv install test compile check docker-check build up down restart ps logs health answer config deploy deploy-tests deploy-no-env clean obs-up obs-down obs-config

help:
	@printf "Targets:\n"
	@printf "  make venv          Create local virtualenv\n"
	@printf "  make install       Install Python dependencies into .venv\n"
	@printf "  make test          Run pytest\n"
	@printf "  make check         Run tests and compile checks\n"
	@printf "  make build         Build Docker image\n"
	@printf "  make up            Start Docker Compose service\n"
	@printf "  make down          Stop Docker Compose service\n"
	@printf "  make restart       Recreate Docker Compose service\n"
	@printf "  make ps            Show Docker Compose status\n"
	@printf "  make logs          Tail service logs\n"
	@printf "  make health        Check local /health\n"
	@printf "  make answer        Show sanitized answer webhook summary\n"
	@printf "  make config        Validate Docker Compose config without printing secrets\n"
	@printf "  make obs-up        Start app + observability stack (Prometheus/Loki/Tempo/Grafana)\n"
	@printf "  make obs-down      Stop app + observability stack\n"
	@printf "  make deploy        Deploy to n8nserver\n"
	@printf "  make deploy-tests  Deploy to n8nserver and run remote tests\n"
	@printf "  make clean         Remove local Python caches\n"

venv:
	@test -x .venv/bin/python || python3 -m venv .venv

install: venv
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt

test:
	$(PYTHON) -m pytest -q

compile:
	$(PYTHON) -m compileall -q app tests

check: test compile config

docker-check:
	@test -n "$(DOCKER_BIN)" || (echo "Docker CLI not found. Start Docker Desktop or install docker." >&2; exit 1)
	@$(DOCKER) --version >/dev/null
	@$(DOCKER) compose version >/dev/null

build: docker-check
	$(DOCKER) compose build

up: docker-check
	$(DOCKER) compose up -d

down: docker-check
	$(DOCKER) compose down

restart: docker-check
	$(DOCKER) compose up --build -d --force-recreate

ps: docker-check
	$(DOCKER) compose ps

logs: docker-check
	$(DOCKER) compose logs -f --tail=100 voice-bot

health:
	curl -fsS http://127.0.0.1:8000/health

answer:
	$(PYTHON) -c 'import json, urllib.request; url = "http://127.0.0.1:8000/webhooks/answer?uuid=make-check&from=15551234567&to=17607090100"; ncco = json.load(urllib.request.urlopen(url, timeout=5)); endpoint = ncco[0]["endpoint"][0]; print(json.dumps({"eventUrl": ncco[0].get("eventUrl"), "websocket_uri": endpoint.get("uri"), "content_type": endpoint.get("content-type"), "authorization_present": "authorization" in endpoint}, indent=2))'

config: docker-check
	$(DOCKER) compose config >/dev/null

obs-up: docker-check
	$(DOCKER) compose $(OBS_COMPOSE) up -d --build

obs-down: docker-check
	$(DOCKER) compose $(OBS_COMPOSE) down

obs-config: docker-check
	$(DOCKER) compose $(OBS_COMPOSE) config >/dev/null

deploy:
	$(DEPLOY_SCRIPT)

deploy-tests:
	$(DEPLOY_SCRIPT) --tests

deploy-no-env:
	$(DEPLOY_SCRIPT) --no-env

clean:
	find app tests -type d -name __pycache__ -prune -exec rm -rf {} +
	rm -rf .pytest_cache
