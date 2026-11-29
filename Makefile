.PHONY: help install lint format typecheck test test-unit up down logs migrate run-api run-worker run-recrawl run-morning-drop run-send-queue run-followup run-inbox-watcher gen-key frontend-install frontend-check run-frontend casa-check zap-baseline

help:
	@echo "Available commands:"
	@echo "  make install          Install dependencies with uv"
	@echo "  make lint             Run ruff linter"
	@echo "  make format           Format code with ruff"
	@echo "  make typecheck        Run mypy strict type checks"
	@echo "  make test             Run all pytest suites"
	@echo "  make test-unit        Run unit tests only"
	@echo "  make up               Start local Postgres (pgvector) and Redis"
	@echo "  make down             Stop local infrastructure containers"
	@echo "  make logs             Tail infrastructure container logs"
	@echo "  make run-api          Start FastAPI dev server with reload"
	@echo "  make run-worker       Start 4s debounce worker"
	@echo "  make run-recrawl      Start weekly link re-crawl worker"
	@echo "  make run-morning-drop Start timezone-aware Morning Drop worker"
	@echo "  make run-send-queue   Start jittered Gmail send queue worker"
	@echo "  make run-followup     Start 3/4/5-day follow-up scheduler worker"
	@echo "  make run-inbox-watcher Start 4-case Gmail inbox watcher worker"
	@echo "  make frontend-install Install Next.js frontend dependencies"
	@echo "  make frontend-check   Run frontend typecheck, lint, test, and build"
	@echo "  make run-frontend     Start Next.js frontend dev server"
	@echo "  make casa-check       Run Google CASA Tier 2 security preflight check"
	@echo "  make zap-baseline     Run OWASP ZAP baseline scan via Docker"
	@echo "  make gen-key          Generate a new Fernet encryption key"

install:
	uv sync --all-groups

lint:
	uv run ruff check backend tests

format:
	uv run ruff format backend tests
	uv run ruff check --fix backend tests

typecheck:
	uv run mypy backend/app

test:
	uv run pytest

test-unit:
	uv run pytest tests/unit

up:
	docker compose up -d postgres redis

down:
	docker compose down

logs:
	docker compose logs -f postgres redis

migrate:
	uv run alembic upgrade head

run-api:
	uv run uvicorn app.main:app --app-dir backend --reload --host 0.0.0.0 --port 8000

run-worker:
	uv run python -m app.workers --mode debounce

run-recrawl:
	uv run python -m app.workers --mode recrawl

run-morning-drop:
	uv run python -m app.workers --mode morning-drop

run-send-queue:
	uv run python -m app.workers --mode send-queue

run-followup:
	uv run python -m app.workers --mode followup

run-inbox-watcher:
	uv run python -m app.workers --mode inbox-watcher

gen-key:
	uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

frontend-install:
	cd frontend && npm install

frontend-check:
	cd frontend && npm run typecheck && npm run lint && npm test && npm run build

run-frontend:
	cd frontend && npm run dev

casa-check:
	uv run python scripts/casa_security_check.py

zap-baseline:
	bash scripts/casa_zap_baseline.sh http://host.docker.internal:8000
