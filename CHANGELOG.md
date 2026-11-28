# Changelog & Architectural Decision Log

All notable changes and part-by-part architectural decisions for the **Autonomous Voice-First Outreach Agent SaaS** are documented in this file.

---

## [Part 1] — Project Foundation, Local Infrastructure & Documentation Scaffolding (2026-11-28)

### 1. What Was Built
- Created the monorepo directory skeleton matching the target hexagonal layout:
  - `pyproject.toml`, `Makefile`, `Dockerfile`, `docker-compose.yml`, `.env.example`, `.gitignore`
  - `ARCHITECTURE.md` and `CHANGELOG.md`
  - `backend/alembic/README.md` and `frontend/README.md` placeholders
  - `backend/app/` package stubs: `domain/`, `db/`, `memory/`, `agents/`, `services/`, `adapters/`, `workers/`
- Implemented core foundation modules:
  - `backend/app/core/config.py` — Pydantic v2 `Settings` with environment-aware security validation (fail-fast in `staging`/`production` for weak `SECRET_KEY` or missing/malformed `OAUTH_ENCRYPTION_KEY`) and comma-separated rotation key parsing.
  - `backend/app/core/crypto.py` — `TokenCipher` (`MultiFernet`) supporting encrypt, decrypt, and key rotation (`rotate`) for OAuth tokens at rest, plus `generate_fernet_key()`.
  - `backend/app/core/logging.py` — `structlog` configuration bridging stdlib logging (`uvicorn`, `sqlalchemy.engine`) with `contextvars` correlation (`request_id`, `user_id`, `workspace_id`), rendering colored console output locally and JSON in staging/production.
  - `backend/app/core/security.py` — Immutable `RequestContext` model (tenant isolation anchor) and constant-time `verify_hmac_sha256()` webhook helper.
- Implemented FastAPI entrypoint and probes:
  - `backend/app/main.py` — `create_app()` factory, async lifespan managing SQLAlchemy `AsyncEngine` and `redis.asyncio.Redis` pools, CORS middleware, and `X-Request-ID` correlation middleware.
  - `backend/app/api/health.py` — `GET /health` (liveness) and `GET /ready` (concurrent PostgreSQL `SELECT 1` + Redis `PING` readiness probes with strict timeout and sanitized error reporting).
- Added unit test suite (`tests/conftest.py`, `tests/unit/test_config.py`, `tests/unit/test_crypto.py`, `tests/unit/test_health.py`).

### 2. High-Level & Low-Level Design Summary
- **HLD:** FastAPI (`app.main`) manages async connection pools for `pgvector/pgvector:pg16` and `redis:7-alpine` via lifespan context hooks. Every HTTP request passes through `request_context_middleware` (binding `request_id` to `structlog.contextvars`) before hitting routers (`health_router`).
- **LLD:**
  - `Settings` (`BaseSettings`) validates env config at startup and exposes `effective_oauth_keys` and `use_json_logs`.
  - `TokenCipher` wraps `cryptography.fernet.MultiFernet` with typed `TokenEncryptionError` and `TokenDecryptionError`.
  - `ReadinessProbes` dataclass decouples `/ready` from concrete DB/Redis drivers so lifespan wires real `AsyncEngine`/`Redis` probes while tests inject fast async fakes.
- **Behind the Scenes:** `/ready` runs PostgreSQL and Redis probes concurrently via `asyncio.gather()` wrapped in `asyncio.wait_for(..., timeout=settings.healthcheck_timeout_seconds)`. Exceptions are mapped to class names (`type(exc).__name__`) in logs and HTTP responses so connection strings with embedded credentials can never leak in `503` payloads.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Hexagonal / Clean Package Boundaries (`domain/`, `db/`, `memory/`, `agents/`, `services/`, `adapters/`, `api/`)**
  - **Rationale:** Keeps business rules, LangGraph workflows, and memory schemas independent of FastAPI, Slack, Telegram, or Sendblue SDKs, allowing new messaging channels or workers to plug into identical core contracts.
- **Decision B: Unified PostgreSQL + `pgvector` (`pgvector/pgvector:pg16`) Instead of Separate Vector DB**
  - **Rationale:** Supports relational ACID guarantees (Layer 3 Application Ledger, saturation caps, encrypted OAuth credentials), LangGraph `AsyncPostgresSaver`/`AsyncPostgresStore`, and semantic vector search (Layer 2 Proof Cards) inside one transactional database with zero cross-store sync drift.
- **Decision C: `structlog` + `MultiFernet` + `Makefile` + Strict `ruff`/`mypy` from Day 1**
  - **Rationale:** Structured correlation logs (`request_id`, `user_id`), rotatable encrypted token storage, and automated type/lint gates prevent technical debt before multi-tenant workflows and external webhooks are added in Parts 2–10.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Flat FastAPI Script Layout (`routers/` + `utils.py` importing DB and SDKs directly)**
  - **Why Rejected:** Tightly couples LangGraph agents to HTTP/chat transport formats, making multi-channel expansion (Slack, Telegram, Sendblue, WhatsApp) and unit testing brittle.
- **Alternative B: Separate Vector Database (Pinecone / Qdrant) Alongside PostgreSQL**
  - **Why Rejected:** Adds operational complexity, extra monthly fixed cost, and dual-write consistency bugs when updating Proof Cards or querying relational outreach history alongside semantic relevance.
- **Alternative C: Plain-Text OAuth Refresh Tokens or Single Unrotatable `Fernet` Key**
  - **Why Rejected:** Google CASA Tier 2 security assessment requires strong encryption at rest for restricted Gmail OAuth tokens; `MultiFernet` gives key rotation out of the box with negligible complexity.

### 5. Verification & How to Review / Test
```bash
# 1. Install dependencies (if not already installed)
uv sync --all-groups

# 2. Lint & format check
uv run ruff check backend tests

# 3. Strict static type checking
uv run mypy backend/app

# 4. Run Part 1 unit tests
uv run pytest tests/unit

# 5. (Optional) Boot local Postgres + Redis and check /ready
docker compose up -d postgres redis
uv run uvicorn app.main:app --app-dir backend --port 8000
curl http://localhost:8000/health
curl http://localhost:8000/ready
```

---

## [Part 2] — Multi-Tenant Database Schema & 3-Layer Memory Foundation (2026-11-28)

### 1. What Was Built
- Added `alembic` and `langgraph-checkpoint-postgres` dependencies (plus `aiosqlite` for fast in-memory SQL integration tests) in `pyproject.toml` and wired `make migrate` in `Makefile`.
- Created pure domain enums and Pydantic v2 schemas:
  - `backend/app/domain/enums.py` — `WorkspaceMode`, `PlanTier`, `RuleCategory`, `EmployeeBand`, `VerificationStatus`, `LeadStatus`, `EmailThreadStatus`, `OAuthProvider`, `ProofCategory`.
  - `backend/app/domain/memory.py` — `UserProfileSchema` (Layer 1), `ProofCardSchema` + `deterministic_proof_id()` (Layer 2), and `EmailTypeConfig` (reusable playbook schema).
- Created async SQLAlchemy 2.0 layer and Alembic migrations:
  - `backend/app/db/base.py` — `Base`, `TimestampMixin`, deterministic constraint `NAMING_CONVENTION`, `JSONBCompat`, `StringArrayCompat`.
  - `backend/app/db/session.py` — `create_db_engine()`, `create_session_factory()`, `DatabaseManager`.
  - `backend/app/db/models.py` — 11 ORM tables: `users`, `workspaces`, `oauth_credentials`, `user_rules`, `email_types`, `shared_startups`, `shared_contacts`, `leads`, `email_threads`, `sent_emails`, `founder_saturation_log`.
  - `backend/app/db/repositories.py` — Strictly tenant-scoped `WorkspaceRepository`, `OAuthCredentialRepository`, `UserRuleRepository`, `SharedStartupRepository`, and `ApplicationLedgerRepository`.
  - `alembic.ini`, `backend/alembic/env.py`, `backend/alembic/script.py.mako`, `backend/alembic/versions/20261128_0001_initial_multi_tenant_schema.py`.
- Created LangGraph persistence & memory layer:
  - `backend/app/memory/store.py` — `TenantMemoryStore` (wrapping LangGraph `BaseStore` with tenant-scoped namespaces) and `LangGraphPersistenceManager` (managing `AsyncPostgresSaver` & `AsyncPostgresStore` lifecycles + `to_psycopg_dsn()`).
- Added unit and integration tests:
  - `tests/unit/test_memory_schemas.py`
  - `tests/unit/test_alembic_migration.py`
  - `tests/integration/test_repositories_and_memory.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** Relational state, encrypted credentials, shared startup cache, and Layer 3 outreach ledger live in PostgreSQL via SQLAlchemy 2.0 async repositories; durable HITL graph checkpoints (`AsyncPostgresSaver`) and Layer 1/2 semantic memory (`AsyncPostgresStore` + `pgvector`) share the same PostgreSQL instance.
- **LLD:**
  - `UserRule` enforces `UNIQUE(workspace_id, category)` and `UserRuleRepository.upsert_rule()` overwrites matching rule slots in-place.
  - `Lead` enforces `UNIQUE(workspace_id, startup_id)` to prevent duplicate outreach to the same company within a workspace.
  - `OAuthCredentialRepository` encrypts access/refresh tokens via `TokenCipher` before persisting.
  - `TenantMemoryStore` isolates Layer 1 profiles under `("users", user_id, "workspaces", workspace_id, "profile")` (key `"canonical"`) and Layer 2 Proof Cards under `("users", user_id, "proof_points")` (keyed by deterministic `proof_id`).
- **Behind the Scenes:** `LangGraphPersistenceManager` strips `+psycopg` into raw `postgresql://` DSNs required by `AsyncPostgresSaver.from_conn_string` / `AsyncPostgresStore.from_conn_string` and manages both async context managers safely inside an `AsyncExitStack` so startup errors close partial pools cleanly.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: 3 Distinct Memory Layers Instead of a Single RAG Vector Store**
  - **Rationale:** Operational ledger queries (*"Which YC startups did I email last week?"*) and rule overrides (*"keep emails under 4 lines"*) require deterministic SQL uniqueness and overwrite semantics that append-only vector chunks cannot guarantee.
- **Decision B: Shared Central `shared_startups` + `shared_contacts` Cache with Per-Tenant `leads`**
  - **Rationale:** Scraping and verifying founder emails once centrally keeps enrichment COGS at ~$0.60–$1.40/user/mo while enabling global bounce invalidation and the 14-day `founder_saturation_log` anti-spam cap.
- **Decision C: Strict `user_id`/`workspace_id` Parameters on All Repository & Store Methods**
  - **Rationale:** Enforces tenant isolation at the persistence boundary (`TenantAccessError`) rather than relying solely on API route filters or LLM prompt compliance.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Per-Tenant Startup Scraping & Isolated Contact Tables**
  - **Why Rejected:** Multiplies enrichment API costs linearly with user count and prevents cross-tenant bounce protection and founder saturation capping.
- **Alternative B: Storing Writing Rules in Append-Only Chat History or Vector Memory**
  - **Why Rejected:** Causes rule contradiction drift (*"under 4 lines"* conflicting with an older *"write detailed 12-line pitches"* chunk) and bloats system prompts.
- **Alternative C: Storing Unencrypted OAuth Refresh Tokens in JSONB**
  - **Why Rejected:** Fails Google CASA Tier 2 security audit requirements for restricted Gmail scopes (`gmail.modify`, `gmail.readonly`).

### 5. Verification & How to Review / Test
```bash
# 1. Sync dependencies (includes alembic, langgraph-checkpoint-postgres, aiosqlite)
uv sync --all-groups

# 2. Lint, format check, and strict mypy
uv run ruff check backend tests
uv run ruff format --check backend tests
uv run mypy backend/app

# 3. Run unit + in-memory SQL integration tests
uv run pytest -v

# 4. (When Docker Postgres is running) Apply Alembic migrations
docker compose up -d postgres redis
uv run alembic upgrade head
```
