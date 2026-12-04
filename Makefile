.PHONY: help install install-job install-gtm lint format typecheck test test-unit casa-check check check-job check-gtm up-job up-gtm down-job down-gtm down run-job-api run-gtm-api run-job-worker run-gtm-worker frontend-install frontend-check job-frontend-check gtm-frontend-check run-job-frontend run-gtm-frontend

help:
	@echo "Standalone two-project workspace commands (job/ and gtm/):"
	@echo "  make install                   Install backend dependencies in both job/ and gtm/"
	@echo "  make install-job               Install backend dependencies in job/"
	@echo "  make install-gtm               Install backend dependencies in gtm/"
	@echo "  make lint                      Run ruff check in both job/ and gtm/"
	@echo "  make format                    Run ruff format & check --fix in both job/ and gtm/"
	@echo "  make typecheck                 Run mypy strict type checks in both job/ and gtm/"
	@echo "  make test                      Run full pytest suites in both job/ and gtm/"
	@echo "  make test-unit                 Run unit tests in both job/ and gtm/"
	@echo "  make casa-check                Run Google CASA Tier 2 security preflight in both job/ and gtm/"
	@echo "  make frontend-install          Install npm dependencies in both job/frontend and gtm/frontend"
	@echo "  make frontend-check            Run typecheck, lint, test, and build in both frontends"
	@echo "  make check-job                 Run all backend and frontend checks in job/"
	@echo "  make check-gtm                 Run all backend and frontend checks in gtm/"
	@echo "  make check                     Run all backend and frontend checks in both job/ and gtm/"
	@echo "  make up-job                    Start standalone Job stack (API 8000, UI 3000)"
	@echo "  make up-gtm                    Start standalone GTM stack (API 8001, UI 3001)"
	@echo "  make down                      Stop both Docker stacks"
	@echo "  make run-job-api               Run Job FastAPI dev server (port 8000)"
	@echo "  make run-gtm-api               Run GTM FastAPI dev server (port 8001)"
	@echo "  make run-job-frontend          Run Job Next.js dev server (port 3000)"
	@echo "  make run-gtm-frontend          Run GTM Next.js dev server (port 3001)"

install-job:
	$(MAKE) -C job install

install-gtm:
	$(MAKE) -C gtm install

install: install-job install-gtm

lint:
	$(MAKE) -C job lint
	$(MAKE) -C gtm lint

format:
	$(MAKE) -C job format
	$(MAKE) -C gtm format

typecheck:
	$(MAKE) -C job typecheck
	$(MAKE) -C gtm typecheck

test:
	$(MAKE) -C job test
	$(MAKE) -C gtm test

test-unit:
	$(MAKE) -C job test-unit
	$(MAKE) -C gtm test-unit

casa-check:
	$(MAKE) -C job casa-check
	$(MAKE) -C gtm casa-check

frontend-install:
	$(MAKE) -C job frontend-install
	$(MAKE) -C gtm frontend-install

job-frontend-check:
	$(MAKE) -C job frontend-check

gtm-frontend-check:
	$(MAKE) -C gtm frontend-check

frontend-check: job-frontend-check gtm-frontend-check

check-job:
	$(MAKE) -C job lint typecheck casa-check test frontend-check

check-gtm:
	$(MAKE) -C gtm lint typecheck casa-check test frontend-check

check: check-job check-gtm

up-job:
	$(MAKE) -C job up

up-gtm:
	$(MAKE) -C gtm up

down-job:
	$(MAKE) -C job down

down-gtm:
	$(MAKE) -C gtm down

down: down-job down-gtm

run-job-api:
	$(MAKE) -C job run-api

run-gtm-api:
	$(MAKE) -C gtm run-api

run-job-worker:
	$(MAKE) -C job run-worker

run-gtm-worker:
	$(MAKE) -C gtm run-worker

run-job-frontend:
	$(MAKE) -C job run-frontend

run-gtm-frontend:
	$(MAKE) -C gtm run-frontend
