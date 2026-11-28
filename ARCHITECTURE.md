# Architecture Overview — Autonomous Voice-First Outreach Agent SaaS

> **Single Source of Truth:** [`outreach_agent_saas_knowledge_base.md`](./outreach_agent_saas_knowledge_base.md)
> **Build Playbook:** [`antigravity_build_skill_part_by_part_master_prompt.md`](./antigravity_build_skill_part_by_part_master_prompt.md)
> **Decision & Progress Log:** [`CHANGELOG.md`](./CHANGELOG.md)

---

## 1. System Vision & Architectural Principles

This monorepo implements a **global, channel-agnostic, voice-first, human-in-the-loop (HITL) autonomous outreach SaaS** supporting two workspace modes on a single codebase:
- **Job Hunt Mode:** Discovers freshly funded/hiring startups from funding, launch, and hiring signals and drafts personalized founder cold emails from the user's real Gmail.
- **Product Marketing / Outbound Mode:** Monitors launch/funding/intent triggers and drafts personalized B2B sales, partnership, beta-user, or creator-collab outreach.

### Core Engineering Invariants
1. **Hexagonal / Clean Architecture:**
   - `backend/app/domain/` — Pure business models, invariants, and state machines (zero framework or SDK imports).
   - `backend/app/agents/` & `backend/app/memory/` — Application orchestration (LangGraph workflows, LangMem 3-layer memory, crawlers).
   - `backend/app/db/` & `backend/app/services/` — Infrastructure adapters (PostgreSQL + `pgvector`, Redis, Gmail API, Groq STT, Exa/Jina/Firecrawl).
   - `backend/app/adapters/` & `backend/app/api/` — Inbound/outbound transport (FastAPI, Slack, Telegram, Sendblue, billing webhooks).
2. **Channel-Agnostic Brain:** LangGraph workflows and memory tools never import Slack, Telegram, or Sendblue SDKs directly.
3. **Tenant Isolation by Construction:** Every DB query and LangGraph store namespace is scoped by `user_id` / `workspace_id`, injected strictly from authenticated context (`RequestContext` / `RunnableConfig`), never from LLM tool arguments.
4. **Encrypted Credentials at Rest:** OAuth refresh tokens are encrypted via `TokenCipher` (`MultiFernet`) supporting zero-downtime key rotation.

---

## 2. Repository Structure

```text
applier/
├── CHANGELOG.md                     # Living part-by-part build & ADR decision log
├── ARCHITECTURE.md                  # Maintained system overview & onboarding guide
├── docker-compose.yml               # Local Postgres (pgvector:pg16) + Redis 7 + API/Worker
├── Dockerfile                       # Python 3.12 container image
├── Makefile                         # lint, typecheck, test, up, down, run-api, gen-key
├── pyproject.toml                   # uv/PEP 621 dependencies, ruff, mypy strict, pytest
├── .env.example                     # Documented environment variables
├── backend/
│   ├── alembic/                     # Async DB migrations (populated in Part 2)
│   └── app/
│       ├── main.py                  # FastAPI entrypoint, lifespan pools, request-ID middleware
│       ├── core/                    # config.py, logging.py, crypto.py, security.py
│       ├── domain/                  # Pure domain models (Part 2+)
│       ├── db/                      # Async SQLAlchemy & repositories (Part 2+)
│       ├── memory/                  # 3-layer memory & link crawlers (Part 2+)
│       ├── agents/                  # LangGraph graphs (Part 5+)
│       ├── services/                # External APIs & business engines (Part 3+)
│       ├── adapters/                # ChannelAdapter + Slack/Telegram/Sendblue (Part 3+)
│       ├── workers/                 # Async debouncer & cron workers (Part 3+)
│       └── api/                     # FastAPI REST & webhook routers (health.py in Part 1)
├── frontend/                        # Next.js / React trust front-door (Part 10)
└── tests/
    ├── conftest.py
    ├── unit/
    ├── integration/
    └── fixtures/
```

---

## 3. High-Level System Topology (Part 1 Foundation)

```mermaid
flowchart LR
    Dev["Developer / Orchestrator"] -->|"HTTP GET /health, /ready"| API["FastAPI App (app.main)"]
    API -->|"RequestContext + structlog"| Core["core/ (Settings, TokenCipher, Logging)"]
    API -->|"SELECT 1 (asyncio.wait_for)"| PG[("PostgreSQL 16 + pgvector")]
    API -->|"PING (asyncio.wait_for)"| Redis[("Redis 7 Alpine")]
```

---

## 4. Local Quickstart (15-Minute Onboarding)

1. **Copy environment config:**
   ```bash
   cp .env.example .env
   ```
2. **Install dependencies with `uv`:**
   ```bash
   uv sync --all-groups
   ```
3. **Start local PostgreSQL (`pgvector`) and Redis:**
   ```bash
   docker compose up -d postgres redis
   ```
4. **Run quality checks:**
   ```bash
   uv run ruff check backend tests
   uv run mypy backend/app
   uv run pytest
   ```
5. **Boot the API server:**
   ```bash
   uv run uvicorn app.main:app --app-dir backend --reload --host 0.0.0.0 --port 8000
   ```
   Then verify `http://localhost:8000/health` and `http://localhost:8000/ready`.
