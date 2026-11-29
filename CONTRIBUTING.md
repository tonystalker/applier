# Contributing to Autonomous Outreach Agent SaaS

Welcome! This codebase follows a strict **Hexagonal / Clean Architecture** across a Python 3.12+ FastAPI/LangGraph backend (`backend/app/`) and a Next.js 15 TypeScript trust front-door (`frontend/`). Any engineer should be able to clone, understand the topology in 15 minutes, and ship safely.

---

## 1. Local Setup (15-Minute Onboarding)

1. **Copy environment config:**
   ```bash
   cp .env.example .env
   cp frontend/.env.example frontend/.env.local
   ```
2. **Install backend & test dependencies (`uv`):**
   ```bash
   uv sync --all-groups
   ```
3. **Start PostgreSQL (`pgvector:pg16`) and Redis 7:**
   ```bash
   docker compose up -d postgres redis
   uv run alembic upgrade head
   ```
4. **Install frontend dependencies:**
   ```bash
   cd frontend && npm install
   ```
5. **Run all quality gates before opening a PR:**
   ```bash
   # Backend formatting, lint, strict mypy, tests & CASA security preflight
   uv run ruff format --check backend tests
   uv run ruff check backend tests
   uv run mypy backend/app
   uv run pytest -v
   uv run python scripts/casa_security_check.py

   # Frontend typecheck, lint, unit tests, and production build
   cd frontend && npm run typecheck && npm run lint && npm test && npm run build
   ```

---

## 2. Non-Negotiable Architecture & Security Invariants

Review [`ARCHITECTURE.md`](./ARCHITECTURE.md) and [`outreach_agent_saas_knowledge_base.md`](./outreach_agent_saas_knowledge_base.md) before modifying core workflows:

1. **Strict Hexagonal Boundaries:**
   - `backend/app/domain/` — Pure Pydantic v2 models, state machines, and pure functions. **Zero** imports from FastAPI, SQLAlchemy, Redis, LangGraph, or channel SDKs.
   - `backend/app/agents/` & `backend/app/memory/` — LangGraph orchestration and 3-layer memory (`AsyncPostgresSaver` + `AsyncPostgresStore`).
   - `backend/app/db/` & `backend/app/services/` — Infrastructure repositories, Gmail/Calendar/STT/PDF/Crawler/Waterfall/Billing clients.
   - `backend/app/adapters/` & `backend/app/api/` — Transport edges (FastAPI routes, Slack, Telegram, Sendblue, billing webhooks).
2. **Channel-Agnostic Brain:**
   - Never import Slack, Telegram, or Sendblue SDKs inside `agents/`, `memory/`, `services/debouncer.py`, or `services/inbox_watcher.py`.
   - All chat I/O must use `NormalizedInboundEvent` and `OutboundCard` (keeping `OutboundCard.body` clean plain text with zero HTML/Markdown highlight tags).
3. **Tenant Isolation by Construction:**
   - Every repository query, `TenantMemoryStore` namespace, and dashboard route must scope by `user_id` and `workspace_id`.
   - Never accept `user_id` or `workspace_id` as an LLM tool argument; always inject via authenticated middleware (`RequestContext`) or `RunnableConfig`.
4. **LangGraph `interrupt()` Safety:**
   - Never place `interrupt()` inside a Python `while True:` loop inside a single node. Model edit/review cycles as explicit graph nodes and conditional edges.
5. **No Silent Shortcuts:**
   - Never guess `first@domain.com` without email verification and `email_source` tracking.
   - Never send HTML highlight tags to Gmail (`plain_body` only).
   - Never pre-generate Day +3/+7/+12 follow-ups on Day 0.
   - Always verify webhook HMAC signatures in constant time (`verify_hmac_sha256` / provider verifiers).

---

## 3. How to Add a New Messaging Channel (e.g., WhatsApp Business)

1. Implement a subclass of `ChannelAdapter` (`backend/app/adapters/base.py`) in `backend/app/adapters/<channel>.py`:
   - `verify_signature(headers, raw_body)`
   - `parse_webhook(payload, *, tenant_id, workspace_id)` -> `NormalizedInboundEvent`
   - `download_attachment(attachment, *, bot_token)` -> `bytes` (with SSRF protection via `normalize_source_url`)
   - `render_card(card)` & `send_card(card, *, bot_token)` -> `OutboundReceipt`
2. Register the adapter in `wire_messaging_services()` (`backend/app/main.py`).
3. Add a thin webhook router in `backend/app/api/webhooks/<channel>.py` that verifies the signature, resolves `(tenant_id, workspace_id)` from `ChannelIdentityStore`, and hands off to `MessageIntakeService.ingest()`.
4. Add unit tests for signature verification, attachment parsing, and card rendering, plus an integration webhook test.

---

## 4. Database Migrations & Security Scans

- **Migrations:** Never modify already-committed Alembic revisions. Create new additive revisions via `uv run alembic revision -m "..."` and test upgrade/downgrade against PostgreSQL.
- **Google CASA Tier 2 Pre-Scan:** Run `uv run python scripts/casa_security_check.py` in CI, and `./scripts/casa_zap_baseline.sh` against a staging/local container before submitting annual Google OAuth verification.
