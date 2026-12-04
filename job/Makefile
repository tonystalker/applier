.PHONY: help install lint format typecheck test test-unit up down logs migrate run-api run-worker run-recrawl run-morning-drop run-send-queue run-followup run-inbox-watcher frontend-install frontend-check run-frontend casa-check gen-key

help:
	@echo "Job Outreach Copilot - Standalone Project Commands:"
	@echo "  make install           Install backend/test dependencies with uv"
	@echo "  make lint              Run ruff check across backend, tests, scripts"
	@echo "  make format            Run ruff format across backend, tests, scripts"
	@echo "  make typecheck         Run mypy strict check across app"
	@echo "  make test              Run full backend pytest suite"
	@echo "  make up                Start standalone Docker stack (API 8000, UI 3000)"
	@echo "  make down              Stop standalone Docker stack"
	@echo "  make migrate           Run Alembic migrations"
	@echo "  make run-api           Start FastAPI API server (port 8000)"
	@echo "  make run-worker        Start debounce background worker"
	@echo "  make frontend-install  Install Next.js dependencies"
	@echo "  make frontend-check    Run frontend typecheck, lint, test, and production build"
	@echo "  make run-frontend      Start Next.js frontend dev server (port 3000)"
	@echo "  make casa-check        Run Google CASA Tier 2 security preflight"
	@echo "  make gen-key           Generate a Fernet encryption key"

install:
	uv sync --all-groups

lint:
	uv run ruff check backend tests scripts

format:
	uv run ruff format backend tests scripts
	uv run ruff check --fix backend tests scripts

typecheck:
	uv run mypy

test:
	uv run pytest

test-unit:
	uv run pytest tests/unit

up:
	docker compose up -d --build

down:
	docker compose down

logs:
	docker compose logs -f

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

frontend-install:
	cd frontend && npm install

frontend-check:
	cd frontend && npm run typecheck && npm run lint && npm test && npm run build

run-frontend:
	cd frontend && npm run dev

casa-check:
	uv run python scripts/casa_security_check.py

gen-key:
	uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
