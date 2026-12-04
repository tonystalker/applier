# Contributing to Outreach Copilot (`job/` and `gtm/`)

This workspace contains two completely standalone, buildable SaaS projects:

- [`job/`](./job/README.md): **Job Outreach Copilot** (`job_seeker`, API `:8000`, Frontend `:3000`, Postgres `:5432`, Redis `:6379`)
- [`gtm/`](./gtm/README.md): **GTM & Product Marketing Outreach Copilot** (`product_marketer`, API `:8001`, Frontend `:3001`, Postgres `:5433`, Redis `:6380`)

Each project follows a strict **Hexagonal / Clean Architecture** across its Python 3.12+ FastAPI/LangGraph backend (`backend/app/`) and Next.js 15 TypeScript trust front-door (`frontend/`), with zero shared runtime code or cross-dependencies between `job/` and `gtm/`.

---

## 1. Local Setup (Inside Either `job/` or `gtm/`)

Choose the project you want to work on (`cd job` or `cd gtm`):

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
   cd frontend && npm install && cd ..
   ```
5. **Run all quality gates inside that project:**
   ```bash
   uv run ruff format --check backend tests scripts
   uv run ruff check backend tests scripts
   uv run mypy
   uv run pytest -v
   uv run python scripts/casa_security_check.py

   cd frontend && npm run typecheck && npm run lint && npm test && npm run build
   ```

---

## 2. Non-Negotiable Architecture & Security Invariants

Review [`ARCHITECTURE.md`](./ARCHITECTURE.md) and [`outreach_agent_saas_knowledge_base.md`](./outreach_agent_saas_knowledge_base.md) before modifying core workflows:

1. **Strict Project Separation:**
   - Never import code from `gtm/` inside `job/` or vice versa. Each folder must remain independently buildable, testable, and deployable.
2. **Strict Hexagonal Boundaries:**
   - `backend/app/domain/`: Pure Pydantic v2 models, state machines, and pure functions. **Zero** imports from FastAPI, SQLAlchemy, Redis, LangGraph, or channel SDKs.
   - `backend/app/agents/` & `backend/app/memory/`: LangGraph orchestration and 3-layer memory (`AsyncPostgresSaver` + `AsyncPostgresStore`).
   - `backend/app/db/` & `backend/app/services/`: Infrastructure repositories, Gmail/Calendar/STT/PDF/Crawler/Waterfall/Billing clients.
   - `backend/app/adapters/` & `backend/app/api/`: Transport edges (FastAPI routes, Slack, Telegram, Sendblue, WhatsApp, SimplyRCS, billing webhooks, admin API).
3. **Channel-Agnostic Brain:**
   - Never import channel SDKs inside `agents/`, `memory/`, `services/debouncer.py`, or `services/inbox_watcher.py`.
   - All chat I/O must use `NormalizedInboundEvent` and `OutboundCard` (keeping `OutboundCard.body` clean plain text with zero HTML/Markdown highlight tags).
4. **Tenant Isolation by Construction:**
   - Every repository query, `TenantMemoryStore` namespace, and dashboard route must scope by `user_id` and `workspace_id`.
   - Never accept `user_id` or `workspace_id` as an LLM tool argument; always inject via authenticated middleware (`RequestContext`) or `RunnableConfig`.
5. **LangGraph `interrupt()` Safety:**
   - Never place `interrupt()` inside a Python `while True:` loop inside a single node. Model edit/review cycles as explicit graph nodes and conditional edges.
6. **No Silent Shortcuts:**
   - Never guess `first@domain.com` without email verification and `email_source` tracking.
   - Never send HTML highlight tags to Gmail (`plain_body` only).
   - Never pre-generate Day +3/+7/+12 follow-ups on Day 0.
   - Always verify webhook HMAC signatures in constant time (`verify_hmac_sha256` / provider verifiers).

---

## 3. Database Migrations & Security Scans

- **Migrations:** Never modify already-committed Alembic revisions. Create new additive revisions inside the target project (`cd job` or `cd gtm`) via `uv run alembic revision -m "..."` and test upgrade/downgrade against PostgreSQL.
- **Google CASA Tier 2 Pre-Scan:** Run `uv run python scripts/casa_security_check.py` in CI, and `./scripts/casa_zap_baseline.sh` against a staging/local container before submitting annual Google OAuth verification.
