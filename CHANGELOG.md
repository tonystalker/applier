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

---

## [Part 3] — Channel-Agnostic Messaging Layer, Redis 4s Debouncer & Voice/PDF Intake (2026-11-28)

### 1. What Was Built
- Added `pypdf` (runtime) and `fakeredis` (dev/test) in `pyproject.toml`, plus Part 3 settings (`groq_stt_model`, `groq_base_url`, `debounce_window_seconds`, `slack_redirect_uri`) in `backend/app/core/config.py` and `.env.example`.
- Created channel-agnostic domain contracts and pure text utilities:
  - `backend/app/domain/channels.py` — `ChannelType`, `AttachmentType`, `InboundEventKind`, `InboundAttachment`, `NormalizedInboundEvent`, `CardActionButton`, `OutboundCard`, `OutboundReceipt`, `MergedTurn`, `highlight_text_spans()`, and `extract_urls()`.
- Created voice, PDF, identity, and 4s sliding debounce services:
  - `backend/app/services/stt.py` — `GroqWhisperSTTService` sending raw `.ogg`/audio bytes directly to Groq `whisper-large-v3-turbo` without FFmpeg.
  - `backend/app/services/pdf_parser.py` — `PDFParserService` using `pypdf.PdfReader` off the event loop via `asyncio.to_thread()`.
  - `backend/app/services/channel_identity.py` — `ChannelIdentityStore`, `RedisChannelIdentityStore`, and `InMemoryChannelIdentityStore` mapping external chat/user/team IDs (including `bind_team_user()` for Slack OAuth installers without allowing cross-user chat impersonation) to internal `(tenant_id, workspace_id)` and storing Slack OAuth `bot_token`s Fernet-encrypted at rest.
  - `backend/app/services/debouncer.py` — `RedisDebounceBuffer`, `MessageIntakeService`, and `coalesce_events()` implementing `inbox:{tenant_id}:{chat_id}` lists, `inbox:due` sorted-set sliding timers, chronological burst ordering, webhook idempotency deduplication, and single-fire `"reading it now 👀"` first-look acknowledgments.
- Created transport abstraction and two production adapters:
  - `backend/app/adapters/base.py` & `backend/app/adapters/registry.py` — `ChannelAdapter` ABC and `AdapterRegistry`.
  - `backend/app/adapters/slack.py` — `SlackAdapter` (HMAC-SHA256 + timestamp replay verification, OAuth 2.0 multi-workspace install/exchange with `authed_user` binding, Events API & `block_actions` parsing with mrkdwn URL unescaping, Block Kit `*bold*` highlight rendering + 3000-char section chunking, `chat.postMessage` / `chat.update` in-place edits).
  - `backend/app/adapters/telegram.py` — `TelegramAdapter` (constant-time `X-Telegram-Bot-Api-Secret-Token` verification, `voice` `.ogg` / forwarded audio / PDF `document` / `callback_query` parsing, `getFile` native `.ogg` downloads, HTML-escaped `<b><u>...</u></b>` highlights + 4096-char HTML-safe truncation + 2-column inline keyboards with 64-byte UTF-8 `callback_data` caps, `sendMessage` / `editMessageText` in-place edits).
- Wired FastAPI webhooks, lifespan, and background debounce worker:
  - `backend/app/api/webhooks/deps.py`, `backend/app/api/webhooks/slack.py`, `backend/app/api/webhooks/telegram.py`, `backend/app/api/webhooks/__init__.py`
  - `backend/app/main.py` — `wire_messaging_services()` and `webhooks_router` registration.
  - `backend/app/workers/debounce_worker.py` & `backend/app/workers/__main__.py` — `DebounceWorker` polling `pop_due_turns()`, runnable via `python -m app.workers` / `make run-worker`.
- Added unit and integration tests:
  - `tests/unit/test_channel_contracts.py`
  - `tests/unit/test_stt_and_pdf.py`
  - `tests/unit/test_slack_adapter.py`
  - `tests/unit/test_telegram_adapter.py`
  - `tests/integration/test_debounce_and_webhooks.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** Inbound webhooks from Slack and Telegram hit FastAPI (`api/webhooks/`), verify cryptographic signatures, resolve `(tenant_id, workspace_id)` from `ChannelIdentityStore`, normalize to `NormalizedInboundEvent`, and hand off to `MessageIntakeService`. Interactive `BUTTON_ACTION` taps bypass the 4s wait for instant HITL handling; `MESSAGE` bursts trigger an immediate `"reading it now 👀"` acknowledgment on the first message, parse audio/PDF attachments, and buffer into Redis (`inbox:{tenant_id}:{chat_id}`). `DebounceWorker` flushes quiet chats into a single `MergedTurn` and dispatches any `OutboundCard` response through `AdapterRegistry`.
- **LLD:**
  - `NormalizedInboundEvent` & `OutboundCard` enforce strict plain-text `body` separation (`highlighted_phrases` are rendered natively at adapter edge only).
  - `RedisDebounceBuffer` tracks `inbox:{tenant_id}:{chat_id}` (LIST), `inbox:due` (ZSET scored by `now_ms + 4000`), `inbox:first_ack:{tenant_id}:{chat_id}` (`SET NX EX 60`), and `inbox:dedup:{channel}:{event_id}` (`SET NX EX 3600`).
  - `DebounceWorker.run_once()` pops expired members using optimistic `WATCH(list_key)` / `MULTI` / `EXEC` so unrelated chats never contend while concurrent same-chat arrivals trigger `WatchError` and never lose messages.
- **Behind the Scenes:** On message 1 of a burst, `claim_first_look()` atomically claims `SET NX` *before* Whisper/PDF extraction runs so the user sees `"reading it now 👀"` immediately even while a 15-second voice memo transcribes. Every subsequent message within 4 seconds overwrites the chat's score in `inbox:due`, sliding the flush deadline forward cleanly.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Redis 4-Second Sliding Debounce Buffer (`inbox:{tenant_id}:{chat_id}` + `ZSET`) vs. Answering Every Webhook Immediately**
  - **Rationale:** Real users send a resume PDF, a GitHub URL, and a voice note in 2–3 rapid messages. Answering each webhook independently fragments context, burns 3x LLM calls, and produces disjointed replies. A Redis sliding window merges bursts into one coherent `MergedTurn` while `claim_first_look` delivers instant sub-second UX feedback.
- **Decision B: Groq `whisper-large-v3-turbo` Direct `.ogg` Transcription vs. Local FFmpeg + OpenAI Whisper**
  - **Rationale:** Telegram voice notes arrive as native `.ogg` Opus streams. Groq Whisper Turbo natively accepts `.ogg` directly over HTTPS at 216x real-time (~$0.04/hour), eliminating local FFmpeg binaries, container bloat, and transcoding CPU latency.
- **Decision C: Abstract `ChannelAdapter` (`NormalizedInboundEvent` / `OutboundCard`) Before Adding iMessage / WhatsApp**
  - **Rationale:** Keeps LangGraph workflows, debouncing, and highlight generation 100% transport-agnostic. Adding Sendblue (Part 10) or WhatsApp only requires implementing one adapter class without touching the core brain or debouncer.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Answering Every Chat Webhook Synchronously Inside the FastAPI Handler**
  - **Why Rejected:** Slack enforces a strict 3-second webhook timeout and retries on slow responses; synchronous Whisper + LLM turns would cause duplicate webhook storms and fragmented replies across multi-message bursts.
- **Alternative B: Local `ffmpeg` + Self-Hosted Whisper Models Inside API/Worker Containers**
  - **Why Rejected:** Increases Docker image size, memory footprint, and CPU contention on small VPS/Cloud Run instances, raising infra COGS compared to $0.02/user/month on Groq Whisper Turbo.
- **Alternative C: Storing Raw HTML/Markdown Highlight Tags Inside `OutboundCard.body`**
  - **Why Rejected:** Leaks Slack `*mrkdwn*` or Telegram `<b>` tags into Gmail `plain_body` if drafts are reused, and breaks cross-channel rendering where Slack needs `*bold*` and Telegram needs `<b><u>...</u></b>`.

### 5. Verification & How to Review / Test
```bash
# 1. Sync dependencies (includes pypdf and fakeredis)
uv sync --all-groups

# 2. Lint, format check, and strict mypy
uv run ruff check backend tests
uv run ruff format --check backend tests
uv run mypy backend/app

# 3. Run unit + integration tests (including fakeredis 4s debounce & webhook tests)
uv run pytest -v
```

---

## [Part 4] — Multi-Source Link Collector & Proof-Point Knowledge Base (Layer 2) (2026-11-28)

### 1. What Was Built
- Extended configuration and environment docs (`backend/app/core/config.py`, `.env.example`) with `OPENAI_BASE_URL`, `PROOF_DISTILLER_MODEL`, `GITHUB_API_BASE_URL`, `JINA_READER_BASE_URL`, `FIRECRAWL_BASE_URL`, `CRAWL4AI_BASE_URL`, `EXA_BASE_URL`, `RECRAWL_INTERVAL_DAYS`, and `RECRAWL_POLL_INTERVAL_SECONDS`.
- Created pure domain contracts and URL safety helpers (`backend/app/domain/crawler.py`, re-exported in `backend/app/domain/__init__.py`):
  - `LinkSourceKind`, `GitHubTarget`, `ExtractedDocument`, `DistilledProofDraft`, `DistilledProofBatch`, `LinkIngestionResult`, `RecrawlSummary`
  - `normalize_source_url()` (canonicalizes hosts/ports/paths, strips `utm_*` & tracking params, and enforces SSRF blocks on private/loopback/link-local IPs and non-HTTP schemes)
  - `parse_github_url()` and `classify_source_url()`
- Built pluggable crawler router and 5 source extractors (`backend/app/memory/crawlers.py`):
  - `GitHubAPIExtractor` (GraphQL pinned repos when `GITHUB_TOKEN` is set + REST `/users/{owner}/repos`, `/repos/{owner}/{repo}`, `/languages`, base64 `/readme`, and `/releases`)
  - `JinaReaderExtractor` (`r.jina.ai` primary fast Markdown extractor with JS/bot-wall and thin-content detection)
  - `FirecrawlExtractor` (`/v1/scrape` + `/v1/map` multi-page fallback for JS-heavy sites/docs)
  - `Crawl4AIExtractor` (self-hosted Playwright Crawl4AI `/crawl` interface)
  - `ExaContentsExtractor` (Exa `/contents` extractor for LinkedIn/press/podcasts without fragile login scrapers)
  - `CrawlerRouter` orchestrating deterministic routing and web fallback cascades while refusing raw scraping fallback for LinkedIn URLs
- Built structured Proof-Card distiller and Layer 2 upsert pipeline (`backend/app/memory/distiller.py`, `backend/app/memory/pipeline.py`, `backend/app/memory/store.py`, `backend/app/memory/__init__.py`):
  - `OpenAICompatibleJSONClient` & `LLMProofCardDistiller` outputting validated, intra-batch deduplicated `ProofCardSchema` records with host-guarded `source_url`s and `deterministic_proof_id()`
  - `TenantMemoryStore.replace_proof_cards_for_source()` upserting new cards into `("users", user_id, "proof_points")` and pruning stale cards from re-crawled `source_url`s
  - `LinkIngestionPipeline.ingest_url()` and `ingest_urls()`
- Built weekly background re-crawl worker and CLI mode (`backend/app/db/repositories.py`, `backend/app/workers/recrawl_worker.py`, `backend/app/workers/__main__.py`, `Makefile`):
  - `WorkspaceRepository.list_active_workspaces()`
  - `WeeklyRecrawlWorker` (`python -m app.workers --mode recrawl` / `make run-recrawl`) detecting stale Layer 1 `active_links` and Layer 2 cards (`>= 7` days), skipping child repo double-crawls after GitHub profile refreshes, and acquiring distributed Redis locks (`recrawl:lock:{user_id}:{hash}`)
- Added unit and integration tests:
  - `tests/unit/test_crawler_routing.py`
  - `tests/unit/test_proof_distiller.py`
  - `tests/integration/test_link_ingestion_and_recrawl.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** User URLs enter `LinkIngestionPipeline` (from conversational tools in Part 5 or `WeeklyRecrawlWorker` every 7 days). `CrawlerRouter` classifies each normalized URL: GitHub profiles/repos hit GitHub REST/GraphQL APIs, LinkedIn/press hits Exa Contents, and portfolios/docs/changelogs hit Jina Reader first with automatic cascade to Firecrawl or self-hosted Crawl4AI on JS-heavy or bot-blocked responses. Each `ExtractedDocument` passes through `LLMProofCardDistiller` into `TenantMemoryStore.replace_proof_cards_for_source()` under `("users", user_id, "proof_points")`.
- **LLD:**
  - `LinkExtractor` and `ProofCardDistiller` protocols decouple external HTTP/LLM transports from `LinkIngestionPipeline`.
  - `normalize_source_url()` + `deterministic_proof_id(source_url, headline)` ensure equivalent URLs (`https://alice.dev/?utm_source=x` vs `https://alice.dev/`) map to identical keys.
  - `replace_proof_cards_for_source()` only prunes stale cards for matched `source_url`s when newly distilled cards are non-empty, protecting existing Layer 2 memory from transient upstream failures.
- **Behind the Scenes:** When a GitHub profile URL (`github.com/alice`) is crawled, `GitHubAPIExtractor` fetches pinned/top repos concurrently (`asyncio.Semaphore(4)`), returning one `ExtractedDocument` per repo (`github.com/alice/<repo>`). `WeeklyRecrawlWorker` prioritizes Layer 1 `active_links` before Layer 2 card URLs and refreshes its in-memory card snapshot after each crawl so child repos updated by a profile crawl are not redundantly re-fetched in the same pass.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Atomic `ProofCardSchema` Records Instead of Chunking Raw Scraped Markdown**
  - **Rationale:** Cold emails need 1–2 crisp, verifiable proof points with an exact supporting `source_url` and `proof_id` (so Layer 3 can rotate unused proofs on Day +3/+7/+12 follow-ups). Fixed-size Markdown chunks mix unrelated projects, bloat prompts, and break per-proof attribution.
- **Decision B: Pluggable Multi-Source Cascade (GitHub API + Jina Reader + Firecrawl/Crawl4AI + Exa) vs. Single Scraper**
  - **Rationale:** Jina Reader handles ~80% of standard sites quickly and cheaply; GitHub API extracts structured stars, languages, releases, and READMEs cleanly without HTML noise; Firecrawl/Crawl4AI solves JS SPAs and multi-page docs; Exa Contents avoids brittle LinkedIn login scrapers.
- **Decision C: Deterministic Upsert + Per-Source Pruning on Re-Crawl**
  - **Rationale:** Weekly re-crawls keep active links fresh as users ship new releases or update portfolios without accumulating duplicate or outdated Proof Cards when headlines evolve.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Storing Raw Scraped Markdown Chunks in Vector Memory**
  - **Why Rejected:** Cannot cleanly track `proof_points_used[]` across follow-up sequences or attach a verified `source_url` per project, and floods drafting prompts with noisy navigation/footer boilerplate.
- **Alternative B: Headless Browser Scraping (Playwright/Selenium) for Every URL Including GitHub and LinkedIn**
  - **Why Rejected:** High CPU/RAM cost for simple static pages, unnecessary fragility on GitHub (which offers clean REST/GraphQL APIs), and high block/account-ban risk on LinkedIn compared to Exa Contents.
- **Alternative C: Append-Only Proof Insertion Without Stale-Card Pruning**
  - **Why Rejected:** Causes stale metrics and slightly reworded headlines from weekly re-crawls to pile up as near-duplicate cards in Layer 2 search results.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff check backend tests
uv run ruff format --check backend tests
uv run mypy backend/app

# 2. Run unit + integration tests (including crawler routing, distiller, and weekly recrawl)
uv run pytest -v
```

---

## [Part 5] — Onboarding, Rules-That-Replace & Conversational Memory Agent (2026-11-28)

### 1. What Was Built
- Updated dependencies, configuration, and environment documentation (`pyproject.toml`, `backend/app/core/config.py`, `.env.example`):
  - Declared `langchain-core` and `langchain-openai` dependencies plus `langmem` mypy override.
  - Added `AGENT_MODEL`, `EMBEDDING_MODEL`, and `AGENT_MAX_HISTORY_MESSAGES` settings.
- Created pure domain contracts for conversational onboarding, rule echoes, and Layer 3 recall (`backend/app/domain/agent.py`, exported in `backend/app/domain/__init__.py`):
  - `OnboardingField`, `OnboardingAssessment`, `assess_onboarding_completeness()` (checking roles/ICP, links, resume/product summary, locations/exclusions, and sign-off in both `JOB_HUNT` and `PRODUCT_MARKETING` modes and emitting concise 1–3 line prompts).
  - `RuleUpdateEcho`, `format_overwrite_confirmation()` (collapsing multiline values into deterministic 1-line confirmation echoes on destructive profile/rule overwrites or deletions).
  - `ProfilePatch`, `ApplicationRecordSummary`, `AgentTurnResult`.
- Extended async repositories (`backend/app/db/repositories.py`):
  - Added `WorkspaceRepository.get_default_workspace()` and `WorkspaceRepository.update_workspace_settings()`.
  - Added `ApplicationLedgerRepository.query_applications_detailed()` supporting deterministic SQL filters (`company`, `status`, `days_back`) plus optional `pgvector` cosine-distance ranking (with Python cosine + lexical fallback for non-Postgres / offline queries) and latest `SentEmail` preview loading.
- Built tenant-isolated LangGraph agent package (`backend/app/agents/`):
  - `backend/app/agents/context.py` — `TenantRuntimeContext`, `extract_tenant_context()`, and `build_tenant_runnable_config()` enforcing UUID `(user_id, workspace_id)` injection strictly via `RunnableConfig`.
  - `backend/app/agents/profile_manager.py` — `AsyncSessionProvider`, `ProfilePersistenceService` (synchronizing Layer 1 `TenantMemoryStore`, SQL `UserRuleRepository`, and `Workspace` metadata via overwrite-in-place semantics), and `LangMemProfileSync` (wrapping `langmem.create_memory_manager(..., schemas=[UserProfileSchema], enable_inserts=False, enable_updates=True, enable_deletes=False)`).
  - `backend/app/agents/tools.py` — `build_agent_tools()` exposing the 4 secure `StructuredTool`s (`query_applications`, `ingest_user_link`, `update_profile_tool`, `search_memory_tool` delegating Layer 2 search to `langmem.create_search_memory_tool` + `prune_proof_id`) with strict `extra="forbid"` schemas excluding `user_id`/`workspace_id`, plus `OpenAICompatibleEmbeddingClient`.
  - `backend/app/agents/conversational.py` & `backend/app/agents/__init__.py` — `build_conversational_graph()` (`agent -> tools -> finalize` LangGraph `StateGraph`), `build_conversational_system_prompt()`, `trim_conversation_history()`, and `ConversationalMemoryAgent` (`chat()` + `handle_turn()`).
- Wired `ConversationalMemoryAgent` into `DebounceWorker` (`backend/app/workers/__main__.py`).
- Added comprehensive unit and integration tests:
  - `tests/unit/test_onboarding_and_context.py`
  - `tests/integration/test_conversational_agent_and_tools.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** Debounced `MergedTurn` bursts from `DebounceWorker` (or direct `chat()` calls) enter `ConversationalMemoryAgent` with an authenticated `RunnableConfig` (`thread_id`, `user_id`, `workspace_id`). The LangGraph `agent` node hydrates current canonical Layer 1 profile + SQL `user_rules` + onboarding completeness into a compact system prompt, routes tool calls through `ToolNode` (`query_applications`, `ingest_user_link`, `update_profile_tool`, `search_memory_tool`), and passes final replies through `finalize` before emitting an `OutboundCard`.
- **LLD:**
  - Every tool schema (`QueryApplicationsInput`, `IngestUserLinkInput`, `UpdateProfileInput`, `SearchMemoryInput`) uses `ConfigDict(extra="forbid")` with zero tenant fields; every tool extracts `(user_id, workspace_id)` via `extract_tenant_context(config)` and verifies workspace ownership via `WorkspaceRepository.get_workspace()`.
  - `ProfilePersistenceService.apply_patch()` keeps `UserProfileSchema`, `user_rules` (`UNIQUE(workspace_id, category)`), and `Workspace` (`mode`, `daily_cap`, `timezone`) consistent and returns 1-line `RuleUpdateEcho`s.
  - `finalize_node` inspects only current-turn `ToolMessage`s (after the latest `HumanMessage`) to guarantee every destructive overwrite/prune confirmation echo appears verbatim at the top of the reply and appends a 1–3 line onboarding prompt when incomplete.
- **Behind the Scenes:** Because `InMemoryStore` without an embedding index ignores `query` in `asearch()` (returning `score=None`), `search_memory_tool` delegates to `langmem.create_search_memory_tool` and applies deterministic lexical ranking whenever vector scores are `None`, while preserving native vector similarity ranking when `AsyncPostgresStore` + `pgvector` index is active. Similarly, `query_applications_detailed()` uses SQL `pgvector` `cosine_distance` on PostgreSQL and falls back to Python cosine + lexical scoring on SQLite/offline runs.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: LangMem Profile Pattern (`enable_updates=True`, `enable_inserts=False`) + `user_rules` Slot Upserts vs. Append-Only Memory**
  - **Rationale:** Append-only chat/vector memories accumulate contradictory instructions (*"under 6 lines"* followed by *"under 4 lines"*), bloating system prompts and causing instruction drift. Overwriting a single canonical `UserProfileSchema` and `UNIQUE(workspace_id, category)` SQL slots keeps prompt size O(1), guarantees deterministic rule replacement, and emits crisp 1-line confirmation echoes on every overwrite.
- **Decision B: Injecting `user_id` & `workspace_id` Strictly via `RunnableConfig` vs. LLM Tool Parameters**
  - **Rationale:** Accepting `user_id` or `workspace_id` as LLM tool arguments creates a severe prompt-injection / confused-deputy vulnerability where manipulated inputs could read, overwrite, or delete another tenant's data. By omitting tenant IDs from all tool `args_schema` models and resolving them exclusively from authenticated webhook/middleware `RunnableConfig`, cross-tenant isolation is enforced structurally at the runtime boundary.
- **Decision C: Explicit `finalize` Graph Node for Confirmation Echoes & Onboarding Follow-Ups**
  - **Rationale:** Relying solely on system prompt instructions for mandatory 1-line confirmation echoes leaves room for LLM omission. A deterministic `finalize` node inspects current-turn tool outputs and prepends any missing 1-line overwrite echo before returning to the user.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Append-Only Conversation Summaries or Unbounded Rule Lists**
  - **Why Rejected:** Leads to prompt bloat, rising token COGS, and conflicting style rules when users refine preferences over weeks via voice notes.
- **Alternative B: Exposing `user_id` as an Optional/Required Tool Parameter in LLM Schemas**
  - **Why Rejected:** Violates multi-tenant security boundaries; an adversarial webpage/PDF or prompt injection could coerce the LLM into querying or mutating another user's workspace.
- **Alternative C: Multi-Question Onboarding Form Dumps in Chat**
  - **Why Rejected:** Asking 6–8 questions at once breaks the voice-first executive assistant UX. Assessing missing fields per turn and asking 1–2 concise items (1–3 lines) keeps onboarding effortless over Slack/Telegram/text.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff check backend tests
uv run ruff format --check backend tests
uv run mypy backend/app

# 2. Run all unit + integration tests (including Part 5 rule replacement, recall, & tenant isolation)
uv run pytest -v
```

---

## [Part 6] — Shared Startup Discovery Pipeline, Contact Waterfall & Anti-Saturation Engine (2026-11-28)

### 1. What Was Built
- Extended application settings and environment documentation (`backend/app/core/config.py`, `.env.example`) with Part 6 discovery, contact enrichment, verifier, saturation, and morning-drop parameters (`EXA_WEBHOOK_SECRET`, `DISCOVERY_QUERY_MODEL`, `YC_FEED_URL`, `PRODUCT_HUNT_API_TOKEN`, `FUNDING_FEED_URLS`, `BYTEMINE_*`, `PROSPEO_*`, `APOLLO_*`, `HUNTER_*`, `EMAIL_VERIFIER_*`, `FOUNDER_SATURATION_CAP`, `FOUNDER_SATURATION_WINDOW_DAYS`, `CONTACT_RETRY_DAYS`, `MORNING_DROP_*`).
- Created pure discovery & matching domain contracts (`backend/app/domain/discovery.py`, exported in `backend/app/domain/__init__.py`):
  - `DiscoverySignalSource`, `normalize_startup_domain()`, `normalize_startup_website()`, `is_valid_email_syntax()`, `is_generic_company_email()`
  - `infer_employee_band()`, `route_target_roles()`, and `score_role_fit()` implementing company-size role routing (`1-30` → Founder/CTO; `31-200` → Hiring Manager/Head of Growth; `200+` → Team Lead/Champion)
  - `SynthesizedQuery`, `SynthesizedQueryBatch`, `DiscoveredStartupCandidate`, `ContactCandidate`, `EmailVerificationResult`, `ContactResolutionOutcome`, `RankedStartupMatch`, `MorningDropUserSummary`, `MorningDropRunSummary`
  - `cosine_similarity()`, `lexical_similarity()`, `matches_hard_exclusions()`, `is_within_morning_drop_window()`, and `local_day_start_utc()`
- Extended async repositories (`backend/app/db/repositories.py`):
  - `WorkspaceRepository.list_active_workspace_models()`
  - `SharedStartupRepository` — `summary_embedding` persistence in `upsert_startup()`, bounce-preservation in `upsert_contact()`, `get_startup_by_domain()`, `get_startup_by_id()`, `list_startups_for_matching()` (with `pgvector` cosine ordering on PostgreSQL), `get_valid_contacts_for_startup()`, `is_email_bounced()`, and atomic `try_reserve_founder_match()`
  - `ApplicationLedgerRepository` — `list_workspace_startup_ids()`, `count_leads_created_since()`, `list_retrying_leads()`, `promote_retrying_lead()`, and `expire_retrying_lead()`
- Built discovery, contact waterfall, and anti-saturation matching services (`backend/app/services/`):
  - `backend/app/services/query_generator.py` — `SynthesizedQueryGenerator` generating 3–5 narrow search queries from Layer 1 Profile + Layer 2 Proof Cards tailored to `JOB_HUNT` or `PRODUCT_MARKETING` (with deterministic fallback)
  - `backend/app/services/discovery_connectors.py` — `ExaSearchConnector`, `YCDirectoryIngestor`, `ProductHuntIngestor`, `FundingFeedIngestor` (JSON + RSS/Atom), `parse_exa_monitor_payload()`, `verify_exa_webhook_signature()`, and `SharedDiscoveryService`
  - `backend/app/services/contact_waterfall.py` — `BytemineProvider`, `ProspeoProvider`, `ApolloProvider`, `HunterProvider`, `CareerPageContactScraper` (`company_email` fallback), `HTTPEmailVerifier`, and `ContactWaterfallService`
  - `backend/app/services/matching.py` & `backend/app/services/__init__.py` — `StartupMatchingService` (cosine ranker, hard-exclusion filter, 14-day per-founder saturation cap with secondary co-founder routing, and 7-day `RETRYING_CONTACT` promotion/expiry)
- Wired Exa Monitors webhook & Morning Drop cron worker:
  - `backend/app/api/webhooks/exa.py`, `backend/app/api/webhooks/deps.py`, `backend/app/api/webhooks/__init__.py`, `backend/app/main.py` — `POST /api/v1/webhooks/exa/monitors` with HMAC-SHA256 verification and `wire_discovery_services()` lifespan wiring
  - `backend/app/workers/morning_drop_worker.py`, `backend/app/workers/__init__.py`, `backend/app/workers/__main__.py`, `Makefile` — `MorningDropWorker` (`python -m app.workers --mode morning-drop` / `make run-morning-drop`)
- Added unit and integration tests:
  - `tests/unit/test_discovery_domain.py`
  - `tests/unit/test_query_generator_and_connectors.py`
  - `tests/unit/test_contact_waterfall.py`
  - `tests/integration/test_discovery_matching_and_morning_drop.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** High-signal startups enter the central `shared_startups` cache from two paths: (1) push-based Exa Monitors webhooks (`POST /api/v1/webhooks/exa/monitors`) and periodic YC/Product Hunt/Funding feed ingestors, and (2) pull-based link-driven queries synthesized per user by `SynthesizedQueryGenerator` (`ExaSearchConnector`). During each workspace's local morning window, `MorningDropWorker` invokes `StartupMatchingService`, which promotes/expires 7-day `RETRYING_CONTACT` leads, ranks unseen startups against the user's Layer 2 Proof-Card embeddings, filters hard exclusions, resolves verified contacts via `ContactWaterfallService` (checking `shared_contacts` cache first), and enforces the 14-day `FounderSaturationLog` cap before creating `DRAFT_READY` leads up to `daily_cap`.
- **LLD:**
  - `route_target_roles()` prioritizes Founder/CTO (`1-30`), Hiring Manager/Head of Growth (`31-200`), or Team Lead/Champion (`200+`) depending on `EmployeeBand` and `WorkspaceMode`.
  - `ContactWaterfallService` enforces non-bounced `VerificationStatus.VERIFIED` status and a valid `email_source` URL on every contact, cascading through Bytemine → Prospeo → Apollo → Hunter → `CareerPageContactScraper` (`company_email` fallback) and returning a 7-day `retry_until` when unresolved.
  - `StartupMatchingService` checks `count_recent_founder_matches(..., window_days=14)` before lead creation and calls `try_reserve_founder_match()` atomically; if the primary founder is saturated (`>= 3`), it retries contact resolution excluding the saturated email so an unsaturated co-founder can still be matched.
- **Behind the Scenes:** `MorningDropWorker` combines per-workspace local-timezone window checks (`is_within_morning_drop_window()`), Redis distributed locks (`morning_drop:lock:{workspace_id}:{local_date}`), daily completion keys (`morning_drop:done:{workspace_id}:{local_date}`), and SQL `count_leads_created_since(..., since=local_day_start_utc)` so concurrent worker instances never double-drop or exceed `daily_cap` even across DST transitions.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Link-Driven Synthesized Queries (`SynthesizedQueryGenerator`) vs. Generic Keyword Job-Title Search**
  - **Rationale:** Searching generic titles (*"software engineer"*) surfaces noisy job boards and crowded ATS listings. Synthesizing 3–5 narrow queries directly from Layer 1 roles/ICP and Layer 2 Proof Cards discovers early-stage startups whose technical stack, product launches, or funding triggers match concrete proof points—even when no formal job posting exists.
- **Decision B: Verified-Only Contacts + `email_source` Transparency + 7-Day `RETRYING_CONTACT` Queue vs. Guessing `first@domain.com`**
  - **Rationale:** Guessing unverified patterns like `first@domain.com` causes hard bounces that poison the user's real Gmail sender reputation and erodes trust. Requiring `VerificationStatus.VERIFIED`, rejecting catch-all/invalid/bounced addresses, storing the exact `email_source` URL, falling back to verified career-page `company_email`s, and queuing unresolved startups into a 7-day retry loop maximizes deliverability and transparency.
- **Decision C: Per-Founder 14-Day Saturation Cap (`FounderSaturationLog`) as a Core Deliverability Moat**
  - **Rationale:** Without cross-tenant throttling, dozens of users matching the same freshly funded YC startup would flood one founder's inbox with identical cold-outreach timing, triggering spam reports that degrade Gmail deliverability for every user on the platform. Capping matches at 2–3 highest-fit users per founder per 14 days protects inbox placement and turns exclusivity into a product differentiator.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Generic Job-Board Scraping & Broad Title Keywords**
  - **Why Rejected:** Competes directly in saturated ATS queues where hundreds of applicants apply, missing the core value proposition of reaching founders on fresh funding/launch signals before roles are listed.
- **Alternative B: Pattern-Guessed `first@domain.com` Emails or Sending to Unverified / Catch-All Addresses**
  - **Why Rejected:** High bounce rates trigger Gmail spam throttling/suspension for paying customers and leave users unable to verify where a contact came from.
- **Alternative C: Uncapped Multi-Tenant Matching to Every Hot Startup**
  - **Why Rejected:** Creates "thundering herd" spam on trending YC/Product Hunt founders, driving reply rates toward zero and risking platform-wide Gmail domain reputation penalties.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff check backend tests
uv run ruff format --check backend tests
uv run mypy backend/app

# 2. Run all unit + integration tests (including Part 6 discovery, waterfall, saturation & morning drop)
uv run pytest -v
```


---

## [Part 7] — Zero-Slop Email Drafter, Auto-Highlighter & LangGraph HITL Approval Loop (2026-11-28)

### 1. What Was Built
- Extended model-tier and micro-audit configuration (`backend/app/core/config.py`, `.env.example`):
  - Added `DRAFTER_MODEL` (`gpt-4o`, strong frontier copywriter), `ROUTER_MODEL` (`gpt-4o-mini`, budget micro-audit & HITL feedback router), `MICRO_AUDIT_MAX_PAGES`, and `MICRO_AUDIT_TIMEOUT_SECONDS`.
- Created pure drafting domain contracts, sanitizers, and channel preview builder (`backend/app/domain/drafting.py`, exported in `backend/app/domain/__init__.py`):
  - `HITLDecisionKind`, `HITLActionId` (compact action IDs fitting Telegram's 64-byte `callback_data` cap), `DEFAULT_EMAIL_PLAYBOOKS` (`founder_technical_pitch`, `short_audit`, `short_referral`, `product_beta_invite`, `b2b_partnership`), `MicroAuditHook`, `DraftLLMOutput`, `GeneratedDraft`, `ClassifiedFeedback`, `ApprovedSendPayload`, and `HITLReviewOutcome`.
  - `sanitize_plain_body()`, `strip_trailing_signoff()`, `apply_programmatic_signoff()`, `filter_highlighted_phrases()`, `contains_slop_phrase()`, and `build_draft_preview_card()` preserving clean plain text in `OutboundCard.body` while forwarding `highlighted_phrases` to adapters.
- Extended async repositories (`backend/app/db/repositories.py`):
  - Added `EmailTypeRepository` (`ensure_system_playbooks()`, `upsert_workspace_playbook()`, `get_playbook()`, `list_playbooks()`).
  - Extended `ApplicationLedgerRepository` with `get_lead_with_context()` (loading primary + verified company fallback contact), `has_existing_outreach()` (Layer 3 duplicate check), and `update_lead_status()`.
- Built micro-audit hook generator and zero-slop drafter (`backend/app/services/micro_audit.py`, `backend/app/services/drafter.py`, `backend/app/services/__init__.py`):
  - `MicroAuditService` inspects startup homepages/changelogs/GitHub via SSRF-guarded `CrawlerRouter` and extracts one verifiable opening observation using `router_model` (rejecting generic slop and falling back cleanly when sites are unreachable).
  - `ZeroSlopDrafterService` enforces Layer 3 duplicate blocking (`DuplicateOutreachError`), retrieves top 2 Layer 2 Proof Cards + exact `source_url`s, applies Layer 1 `writing_rules` + active playbook via `drafter_model`, strips any accidental HTML/closing lines, and injects `sign_off` deterministically in Python.
- Built durable LangGraph HITL approval graph and channel bridge (`backend/app/agents/outreach_hitl.py`, `backend/app/agents/__init__.py`, `backend/app/services/hitl_router.py`, `backend/app/services/debouncer.py`, `backend/app/main.py`, `backend/app/workers/__main__.py`):
  - `HITLFeedbackClassifier` and `build_outreach_hitl_graph()` implementing `draft_node → review_interrupt_node → classify_feedback_node` with explicit conditional edges to `apply_one_off_edit_node`, `update_global_rule_node`, `switch_email_type_node`, `toggle_resume_node`, `dispatch_send_node`, and `skip_lead_node` (zero `while True` around `interrupt()`), keyed by `thread_id = f"lead_{lead_id}"`.
  - `OutreachHITLService` (`start_review()`, `resume_review()`, `set_preview_message_id()`) and `OutreachHITLChannelBridge` + `RedisHITLSessionRegistry` wired into FastAPI `wire_hitl_services()` (`BUTTON_ACTION` webhook handling) and `DebounceWorker` (`handle_turn()`).
- Added unit and integration tests:
  - `tests/unit/test_drafting_domain_and_micro_audit.py`
  - `tests/integration/test_drafter_and_hitl_loop.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** `OutreachHITLService.start_review()` starts a durable LangGraph thread (`thread_id = f"lead_{lead_id}"`). `draft_node` invokes `ZeroSlopDrafterService` (which checks Layer 3 Ledger, runs `MicroAuditService`, fetches top 2 Layer 2 Proof Cards + exact URLs, applies Layer 1 rules + `EmailTypeRepository` playbook, and appends `sign_off` programmatically) and passes the clean `OutboundCard` to `review_interrupt_node`. `review_interrupt_node` pauses cleanly via `interrupt(...)`; `OutreachHITLChannelBridge` posts the card to Slack (`*bold*`) or Telegram (`<b><u>...</u></b>`) and tracks the active lead pointer. When the user taps an inline button or replies by voice/text, `Command(resume=decision)` resumes the checkpoint through `classify_feedback_node`, routing via graph edges either back through `draft_node` (one-off edit, global rule save, or playbook switch), `toggle_resume_node → review_interrupt_node`, or terminally to `dispatch_send_node` / `skip_lead_node`.
- **LLD:**
  - `review_interrupt_node` is strictly side-effect-free so LangGraph's top-of-node replay on `Command(resume=...)` never duplicates outbound Slack/Telegram messages or crawls.
  - `cached_hook` is persisted in `OutreachHITLState` so one-off edits, global rule updates, and playbook switches do not re-crawl the startup website.
  - `HITLActionId` values (`hitl_send`, `hitl_co`, `hitl_pb`, `hitl_res`, `hitl_skip`) paired with 36-char lead UUIDs stay <= 46 UTF-8 bytes, respecting Telegram's 64-byte `callback_data` ceiling.
- **Behind the Scenes:** Even if an upstream LLM ignores instructions and emits `<b>` tags, `&lt;b&gt;` escaped tags, `[label](url)` markdown links, `**markdown**`, or a trailing `"Best,\nAlice"` / `"Best, Alice"`, `apply_programmatic_signoff()` strips HTML/markdown (without corrupting URLs) and trailing closings before appending the user's canonical `sign_off`, while `filter_highlighted_phrases()` verifies every highlight span exists verbatim inside the final `plain_body`. Every LangGraph node plus `resume_review()` and `set_preview_message_id()` verifies `state["user_id"]` / `state["workspace_id"]` against `RunnableConfig` (`TenantAccessError`), raises `ReviewSessionNotFoundError` on unstarted threads, and guards terminal states (`already_terminal=True`) against duplicate dispatch.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Explicit LangGraph Graph-Edge Edit Loops vs. `while True` Around `interrupt()`**
  - **Rationale:** When LangGraph resumes from a Postgres checkpoint (`AsyncPostgresSaver`), it replays the interrupted node from line 1. Wrapping `interrupt()` in a `while True` loop inside one node breaks replay indexing, risks duplicate side effects, and hides state transitions. Separating `draft_node`, `review_interrupt_node`, `classify_feedback_node`, and handler nodes with explicit edges guarantees deterministic checkpoint replay across process restarts.
- **Decision B: Programmatic Sign-Off Injection & Plain-Text Adapter Separation vs. Prompt-Only Signing / Inline HTML**
  - **Rationale:** Prompting an LLM to append a signature frequently causes double sign-offs or formatting drift, while storing HTML/Markdown tags in the draft body risks leaking `<b>` or `*bold*` markup into Gmail `plain_body`. Stripping formatting and appending `sign_off` in Python guarantees clean Gmail payloads while keeping `highlighted_phrases` native to Slack/Telegram cards.
- **Decision C: Model-Tier Routing (`router_model` for Micro-Audit/Classification + `drafter_model` for Copy)**
  - **Rationale:** Routing micro-audit extraction and HITL feedback intent classification to a fast budget model (`gpt-4o-mini`) while reserving the frontier model (`gpt-4o`) for final zero-slop copy preserves the 70–85% SaaS gross margin target without sacrificing email quality.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Single-Node `while True: decision = interrupt(...)` Approval Loop**
  - **Why Rejected:** Violates LangGraph checkpoint replay semantics, causing non-deterministic resume behavior or duplicated API calls after server restarts.
- **Alternative B: Storing Slack/Telegram Highlight Tags Directly in `plain_body`**
  - **Why Rejected:** Leaks raw `<b><u>` or `*mrkdwn*` syntax into outgoing Gmail messages and forces brittle regex un-rendering before email dispatch.
- **Alternative C: Using the Frontier Drafter Model for Feedback Classification & Page Extraction**
  - **Why Rejected:** Unnecessarily increases per-lead token COGS and latency on interactive voice/button review turns where a fast budget classifier suffices.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff format --check backend tests
uv run ruff check backend tests
uv run mypy backend/app

# 2. Run all unit + integration tests (including Part 7 drafter, micro-audit & durable HITL loop)
uv run pytest -v
```

---

## [Part 8] — Gmail OAuth2, Warm-Up Dispatcher & 3 / 4 / 5-Day Follow-Up Engine (2026-11-28)

### 1. What Was Built
- Extended application settings and environment documentation (`backend/app/core/config.py`, `.env.example`):
  - Added `GOOGLE_OAUTH_AUTH_URL`, `GOOGLE_OAUTH_TOKEN_URL`, `GOOGLE_OAUTH_REVOKE_URL`, `GMAIL_API_BASE_URL`, `GMAIL_OAUTH_SCOPES` (`gmail.send`, `gmail.readonly`), `SEND_JITTER_MIN_SECONDS` (`240`), `SEND_JITTER_MAX_SECONDS` (`720`), `FOLLOWUP_STEP_1_DAYS` (`3`), `FOLLOWUP_STEP_2_DAYS` (`4`), `FOLLOWUP_STEP_3_DAYS` (`5`), `SEND_QUEUE_POLL_INTERVAL_SECONDS`, and `FOLLOWUP_POLL_INTERVAL_SECONDS`.
- Created pure email dispatch, warm-up, MIME, and follow-up domain contracts (`backend/app/domain/email_dispatch.py`, exported in `backend/app/domain/__init__.py`):
  - `PLAN_DAILY_SEND_CAPS`, `WarmupStatus`, `QueuedEmailJob`, `EnqueueSendOutcome`, `GmailSendResult`, `FollowUpLLMOutput`, `GeneratedFollowUp`, `FollowUpActionId` (`fup_send`, `fup_skip`), `SendQueueRunSummary`, `FollowUpRunSummary`, `ResumeAssetMetadata`.
  - `compute_warmup_day()`, `compute_warmup_status()` (Day 1–3 `3/day`, Day 4–7 `7/day`, Week 2+ `min(plan_cap, workspace.daily_cap)`, `FREE` `0/day`), `compute_jittered_send_time()` (4–12 min), `compute_next_followup_at()` (+3d / +4d / +5d), `format_reply_subject()`, `build_references_header()`, `normalize_rfc_message_id()`, `build_rfc2822_message()`, and `build_followup_preview_card()`.
- Extended Layer 1 profile & persistence (`backend/app/domain/memory.py`, `backend/app/domain/agent.py`, `backend/app/agents/profile_manager.py`, `backend/app/memory/store.py`, `backend/app/db/repositories.py`):
  - Added `followup_auto_send: bool = False` to `UserProfileSchema` and `ProfilePatch`.
  - Added tenant-scoped resume PDF storage (`save_resume_pdf()`, `get_resume_pdf()`, `get_resume_metadata()`, `delete_resume_pdf()`) in `TenantMemoryStore` and `MessageIntakeService.set_resume_handler()` (`backend/app/services/debouncer.py`).
  - Added `OAuthCredentialRepository.get_active_credential()`, `update_access_token()`, `revoke_credential()`, `WorkspaceRepository.get_workspace_with_user()`, `ensure_warmup_started()`, and `ApplicationLedgerRepository.count_sent_emails_between()`, `list_due_followup_threads()`, `get_thread_with_history()`, `advance_thread_without_send()`, `mark_thread_completed()`.
- Built Google OAuth2, RFC 2822 Gmail sender, warm-up jitter queue, and 3/4/5-day follow-up engine (`backend/app/services/`, `backend/app/api/`):
  - `backend/app/services/gmail_oauth.py` & `backend/app/api/oauth_google.py` — `GoogleOAuthService`, `RedisGoogleOAuthStateStore`, `GET /api/v1/oauth/google/authorize`, `GET /api/v1/oauth/google/callback`, and `POST /api/v1/oauth/google/revoke`.
  - `backend/app/services/gmail_sender.py` — `GmailAPIClient` with automatic encrypted token refresh, `invalid_grant` revocation, RFC 2822 MIME + optional PDF attachment dispatch, and authoritative `Message-ID` lookup.
  - `backend/app/services/send_queue.py` — `WarmupRateLimiter` and `JitteredSendQueueService` wired into `OutreachHITLService` (`dispatch_send_node` pausing cleanly on `WarmupQuotaExceededError` / `GmailCredentialsMissingError`).
  - `backend/app/services/followup_engine.py`, `backend/app/services/channel_identity.py`, `backend/app/services/hitl_router.py` — `FollowUpEngineService`, `FollowUpApprovalHandler`, and `PreferredChat` tracking.
- Built background workers and wired FastAPI / CLI (`backend/app/workers/send_queue_worker.py`, `backend/app/workers/followup_worker.py`, `backend/app/workers/__main__.py`, `backend/app/main.py`, `Makefile`):
  - `SendQueueWorker` (`--mode send-queue` / `make run-send-queue`) and `FollowUpWorker` (`--mode followup` / `make run-followup`).
- Added unit and integration tests:
  - `tests/unit/test_email_dispatch_domain.py`
  - `tests/integration/test_gmail_oauth_and_sender.py`
  - `tests/integration/test_warmup_queue_and_followup_engine.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** Users connect Gmail via `/api/v1/oauth/google/authorize` → `/callback`, storing `TokenCipher`-encrypted refresh/access tokens in `oauth_credentials`. When a user approves a draft in LangGraph HITL (`dispatch_send_node`), `JitteredSendQueueService` verifies Layer 3 non-duplication and `WarmupRateLimiter` daily quota, then pushes a `QueuedEmailJob` into Redis (`send_queue:due` ZSET) delayed by 4–12 minutes. `SendQueueWorker` atomically claims due jobs via `WATCH`/`MULTI`/`EXEC`, loads any attached resume PDF from `TenantMemoryStore`, dispatches via `GmailAPIClient`, initializes `workspace.warmup_started_at`, and records `EmailThread` + `SentEmail` with `next_followup_at = sent_at + 3 days`. `FollowUpWorker` scans `ACTIVE` threads due at Day +3, +7 (+4d), and +12 (+5d), drafts a 2–3 line follow-up grounded in an unused Layer 2 Proof Card, and either queues it directly (`followup_auto_send=True`) or pushes a Slack/Telegram HITL card (`fup_send`/`fup_skip`).
- **LLD:**
  - `build_rfc2822_message()` uses `email.message.EmailMessage(policy=email.policy.SMTP)` with CR/LF header sanitization, `sanitize_plain_body()` HTML/Markdown stripping, `In-Reply-To`, `References`, and `application/pdf` attachments.
  - `WarmupRateLimiter` reserves daily quota under `send_queue:quota_lock:{workspace_id}` by summing SQL `SentEmail` rows for the workspace's local day plus active `send_queue:reserved:{workspace_id}:{local_date}` jobs so burst approvals cannot exceed Day 1–3 (`3/day`) or Day 4–7 (`7/day`) limits.
  - `JitteredSendQueueService.dispatch_job()` re-checks `EmailThread.status == ACTIVE` before calling Gmail API so a founder reply or manual takeover during the 4–12 minute jitter window cancels the queued follow-up before send.
- **Behind the Scenes:** Google OAuth omits `refresh_token` on re-consent unless revoked, so `/callback` falls back to preserving any existing encrypted `refresh_token` for `(user_id, GOOGLE_GMAIL, account_email)` before upserting. Follow-up step 3 sets `next_followup_at = None` while leaving `EmailThread.status = ACTIVE` so no Step 4 ever fires while Part 9's inbox watcher can still catch late replies.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Just-in-Time Follow-Up Generation with Unused Layer 2 Proof Rotation vs. Pre-Generating Day 0 Sequences**
  - **Rationale:** Pre-generating 3 follow-ups on Day 0 locks stale context, misses new Proof Cards ingested via weekly re-crawls, and wastes LLM tokens on threads where the founder replies before Day +3. Generating just-in-time at Day +3, +7, and +12 pulls full thread history plus `proof_id NOT IN proof_points_used[]`, ensuring every bump adds fresh, non-repetitive value.
- **Decision B: Strict RFC 2822 `In-Reply-To` & `References` Headers + Gmail `threadId` + Authoritative `Message-ID` Lookup**
  - **Rationale:** Passing only `threadId` without `Subject: Re:`, `In-Reply-To`, and ordered `References` causes some receiving mail servers and mobile clients to break conversation threading. Fetching Gmail's authoritative `Message-ID` header right after `messages.send` guarantees accurate reply chaining across Steps 1–3.
- **Decision C: Warm-Up Ramps (`3/day` → `7/day` → Plan Cap), Minimal OAuth Scopes (`gmail.send`, `gmail.readonly`), & 4–12 Min Send Jitter**
  - **Rationale:** Burst-sending 10+ cold emails within seconds from a fresh consumer Gmail inbox triggers Google's automated spam rate-limiters. Enforcing multi-day warm-up ramps, randomized 4–12 minute dispatch jitter, and minimal CASA Tier 2-ready scopes protects customer domain/inbox reputation while minimizing OAuth audit scope.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Pre-Generating All 3 Follow-Up Emails on Day 0 and Storing Static Templates**
  - **Why Rejected:** Wastes frontier LLM spend on threads that receive replies early, cannot incorporate newly added Layer 2 Proof Cards, and often repeats Day 0 phrasing.
- **Alternative B: Synchronous Immediate Gmail Dispatch Inside the HITL Approval Webhook**
  - **Why Rejected:** Exposes user approvals to upstream Gmail HTTP timeouts inside Slack/Telegram webhook handlers, eliminates 4–12 minute jitter anti-spam protection, and causes identical-second batch blasts during morning reviews.
- **Alternative C: Requesting Broad `mail.google.com` or `gmail.modify` Scopes in Part 8**
  - **Why Rejected:** Over-privileged scopes increase Google CASA Tier 2 audit friction and user trust drop-off; `gmail.send` + `gmail.readonly` satisfies sending, `Message-ID` reading, and Part 9 `history.list`/`threads.get` with minimal privilege.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff format --check backend tests
uv run ruff check backend tests
uv run mypy backend/app

# 2. Run all unit + integration tests (including Part 8 OAuth2, MIME, warm-up jitter & follow-ups)
uv run pytest -v
```


---

## [Part 9] — The 4-Case Gmail Inbox Watcher, Reply Prep Briefs & Social Fallback (2026-11-29)

### 1. What Was Built
- Extended application settings and environment documentation (`backend/app/core/config.py`, `.env.example`, `backend/app/api/oauth_google.py`, `backend/app/services/gmail_oauth.py`):
  - Added `CALENDAR_API_BASE_URL`, `GOOGLE_CALENDAR_SCOPES`, `INBOX_WATCHER_POLL_INTERVAL_SECONDS`, `SOCIAL_FALLBACK_DELAY_DAYS`, `OOO_DEFAULT_PAUSE_DAYS`, `REPLY_PREP_SLOT_COUNT`, and `REPLY_PREP_LOOKAHEAD_DAYS`.
  - Added optional `include_calendar: bool = Query(default=False)` to `GET /api/v1/oauth/google/authorize` so users can opt into `calendar.readonly` while keeping default Gmail-only OAuth minimal.
- Created pure Part 9 domain contracts, classifiers, OOO date parser, and card builders (`backend/app/domain/inbox_watcher.py`, exported in `backend/app/domain/__init__.py`):
  - `InboxEventCase`, `ReplySentiment`, `ReplyBriefActionId`, `InboxMessageSnapshot`, `InboxClassificationResult`, `CalendarSlot`, `ReplyDraftSuggestion`, `ReplyPrepBrief`, `SocialFallbackDM`, `InboxWatcherRunSummary`.
  - `is_bounce_message()`, `is_ooo_auto_reply()`, `extract_ooo_return_date()` (handling ISO, numeric US/EU, month-name/day-month ordinals, date ranges, relative durations/weekdays, and Dec→Jan year rollover), `compute_ooo_followup_at()`, `classify_inbox_message_deterministic()`, `compute_free_calendar_slots()`, `normalize_linkedin_profile_url()`, `normalize_x_profile_url()`, `build_reply_prep_card()`, `build_social_fallback_card()`, and `build_bounce_no_replacement_card()`.
- Extended Gmail client, repositories, send queue, follow-up engine, and HITL checkpoint lookup:
  - `backend/app/services/gmail_sender.py` — `GmailHistoryExpiredError`, `get_profile()`, `list_history()`, `get_thread(..., fmt="full")`, and `parse_gmail_message()` (decoding nested MIME and `message/delivery-status` DSN parts).
  - `backend/app/db/repositories.py` — `list_monitored_threads()`, `mark_thread_replied()`, `mark_thread_user_handling()`, `mark_thread_ooo_paused()`, `resume_ooo_thread()`, `mark_thread_bounced()`, `update_thread_last_checked()`, `prepare_lead_for_bounce_recovery()`, `list_social_fallback_candidates()`, `OOO_PAUSED` inclusion in `list_due_followup_threads()`, and `BOUNCED`-aware `has_existing_outreach()` + `record_sent_email()` replacement reset.
  - `backend/app/services/send_queue.py` — `cancel_pending_followups_for_thread()` and recipient-scoped initial idempotency key (`initial:{lead_id}:{recipient_email}`) supporting bounce recovery onto co-founders.
  - `backend/app/services/followup_engine.py` & `backend/app/agents/outreach_hitl.py` — automatic `OOO_PAUSED` resumption when `next_followup_at <= now` and `lead.langgraph_thread_id` honoring fresh bounce-recovery checkpoints.
- Built Google Calendar FreeBusy, 60-Second Reply Prep Brief, 4-Case Inbox Watcher, and Background Worker (`backend/app/services/`, `backend/app/workers/`, `backend/app/main.py`, `Makefile`):
  - `backend/app/services/calendar_service.py` — `GoogleCalendarService` querying `/calendar/v3/freeBusy` with automatic token refresh and safe fallback to suggested business-hour slots when Calendar OAuth is absent.
  - `backend/app/services/reply_prep.py` — `ReplyPrepService` (60-second Reply Prep Briefs + 2-line Social Fallback DMs) and `ReplyBriefActionHandler` (one-tap `rep_send_1` / `rep_send_2` replies wired into `OutreachHITLChannelBridge`).
  - `backend/app/services/inbox_watcher.py` — `GmailInboxWatcherService` handling `FOUNDER_REPLY`, `USER_MANUAL_REPLY`, `OOO_PAUSED`, `BOUNCED` (global invalidation + co-founder waterfall lookup + replacement HITL approval card), OOO resume, and 2-line Manual-Send Social Fallback DM cards.
  - `backend/app/workers/inbox_watcher_worker.py`, `backend/app/workers/__main__.py`, `Makefile` — `InboxWatcherWorker` (`--mode inbox-watcher` / `make run-inbox-watcher`).
- Added unit and integration tests:
  - `tests/unit/test_inbox_watcher_domain.py`
  - `tests/integration/test_inbox_watcher_and_reply_prep.py`

### 2. High-Level & Low-Level Design Summary
- **HLD:** `InboxWatcherWorker` polls every 5 minutes via `GmailInboxWatcherService`. For each active user, it queries `gmail.users.history.list` using a Redis-cached `historyId` (falling back to `threads.get(format="full")` on cold start or HTTP 404 expiry) and inspects messages newer than `EmailThread.last_checked_msg_id` not present in `sent_emails`. Events dispatch deterministically (with `router_model` fallback on ambiguous messages) to the 4 case handlers: `FOUNDER_REPLY` transitions to `REPLIED`, cancels queued follow-ups, queries `GoogleCalendarService` + `ReplyPrepService`, and pushes a 60-Second Reply Prep Brief card with 2 one-tap reply drafts; `USER_MANUAL_REPLY` transitions to `USER_HANDLING` and stops follow-ups; `OOO_PAUSED` extracts the return date and reschedules to `return_date + 1 day`; `BOUNCED` globally invalidates `shared_contacts`, looks up an unsaturated co-founder via `ContactWaterfallService`, and triggers a fresh HITL approval card. Unreplied `ACTIVE` threads past Follow-Up #1 + `social_fallback_delay_days` emit a 2-line LinkedIn/X DM card with a 1-tap profile URL button.
- **LLD:**
  - `classify_inbox_message_deterministic()` evaluates `BOUNCED` (DSN/mailer-daemon/`X-Failed-Recipients`) -> `USER_MANUAL_REPLY` (sender matches user Gmail & absent from `sent_emails`) -> `OOO_PAUSED` (`Auto-Submitted`/`X-Auto-Response-Suppress`/`Precedence` + OOO phrases) before optional LLM fallback.
  - `extract_ooo_return_date()` prioritizes return cues (`back`, `until`, `through`, `to`) and end-of-range dates while rolling December→January dates forward cleanly.
  - `cancel_pending_followups_for_thread()` atomically removes queued `followup:{thread_id}:{step}` jobs from Redis `send_queue:due` and deletes `followup:hitl_pending` keys in addition to clearing SQL `next_followup_at`.
- **Behind the Scenes:** Because `leads` enforces `UNIQUE(workspace_id, startup_id)` and `email_threads.lead_id` is unique, bounce recovery updates `Lead.contact_id` to the newly verified co-founder with a fresh `Lead.langgraph_thread_id = f"lead_{lead_id}:bounce:{hex}"` and allows `record_sent_email()` to reset a `BOUNCED` `EmailThread` onto the new contact while preserving immutable pre-bounce `SentEmail` audit rows.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: `USER_MANUAL_REPLY` Detection (`From == user_email` AND `message_id NOT IN sent_emails`)**
  - **Rationale:** If a user replies manually from Gmail on their phone and the agent keeps sending automated Day +3/+7/+12 bumps, the user looks robotic and trust is immediately destroyed. Detecting manual replies via `sent_emails` ledger exclusion lets the agent step out of the way (`USER_HANDLING`) instantaneously.
- **Decision B: Manual-Send 2-Line Social DM Cards (`CardActionButton(url=...)`) vs. Automated LinkedIn Scraping / Browser Bots**
  - **Rationale:** Automated LinkedIn/X scraping or headless browser DM bots violate platform ToS and get customer social accounts permanently banned. Pushing a ready-to-paste 2-line DM with a 1-tap profile URL achieves multi-channel lift with zero ban risk or Playwright maintenance overhead.
- **Decision C: `history.list` Cursor Polling (+ `threads.get` Fallback) vs. Gmail Pub/Sub `users.watch` Renewals in v1**
  - **Rationale:** Gmail Pub/Sub `users.watch` requires a GCP project, Cloud Pub/Sub topic, IAM bindings, and a mandatory 7-day watch-renewal cron per user. Polling `history.list` every 5–10 minutes is stateless, zero-GCP-ops, naturally respects rate limits by skipping untouched threads, and handles cold starts/404 expiry with `threads.get`.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Continuing Follow-Ups Until an Explicit Unsubscribe or Bounce**
  - **Why Rejected:** Sends awkward automated bumps after a user has already taken over the conversation manually or while a founder is out of office, harming user credibility and reply rates.
- **Alternative B: Headless Browser / Cookie-Based LinkedIn Auto-DM Bots**
  - **Why Rejected:** High probability of LinkedIn account suspension for paying users, brittle DOM selectors, and elevated infrastructure COGS.
- **Alternative C: Mandatory Google Calendar OAuth Scope During Initial Gmail Connect**
  - **Why Rejected:** Requesting Calendar scopes upfront increases OAuth consent drop-off and CASA review surface; making Calendar optional (`include_calendar=True`) with graceful fallback to suggested business-hour slots guarantees every `FOUNDER_REPLY` alert fires immediately.

### 5. Verification & How to Review / Test
```bash
# 1. Lint, format check, and strict mypy
uv run ruff format --check backend tests
uv run ruff check backend tests
uv run mypy backend/app

# 2. Run all unit + integration tests (including Part 9 4-case watcher, OOO edge cases, bounce recovery & social fallback)
uv run pytest -v
```

---

## [Part 10] — Web App Trust Front-Door, Sendblue (iMessage/RCS) Adapter, Billing (MoR) & Production Hardening (2026-11-29)

### 1. What Was Built
- Extended configuration, dependencies, and environment docs (`pyproject.toml`, `backend/app/core/config.py`, `.env.example`, `Makefile`, `.gitignore`):
  - Added `python-multipart` for resume PDF multipart uploads, Sendblue settings (`SENDBLUE_WEBHOOK_SECRET`, `SENDBLUE_FROM_NUMBER`, `SENDBLUE_BASE_URL`), Dodo Payments & Paddle MoR settings (`BILLING_DEFAULT_PROVIDER`, `DODO_*`, `PADDLE_*`), and hardening/session controls (`FRONTEND_URL`, `SESSION_TTL_SECONDS`, `RATE_LIMIT_*`, `MAX_WEBHOOK_BODY_BYTES`).
- Created pure domain contracts (`backend/app/domain/billing.py`, `backend/app/domain/saas.py`, exported in `backend/app/domain/__init__.py`):
  - `BillingProvider` (`dodo`, `paddle`), `SubscriptionStatus`, `PlanEntitlement`, `PLAN_ENTITLEMENTS` (`FREE` 0/day, `WEEKLY_SPRINT` 10/day, `JOB_PRO` 15/day, `GROWTH` 30/day), `BillingSubscriptionRecord`, `BillingWebhookEvent`, `CheckoutSessionResult`, `resolve_plan_tier_from_hint()`, `should_downgrade_to_free()`.
  - `SendblueServiceType` (`iMessage`, `RCS`, `SMS`), `normalize_e164_phone()`, `generate_verification_code()`, `extract_verify_code()`, `SendblueVerifyChallenge`, `ChannelOptionStatus`, `LedgerRowView`, `PlaybookAnalyticsRow`, and `DashboardAnalyticsSummary`.
- Extended persistence & channel identity stores (`backend/app/db/repositories.py`, `backend/app/services/channel_identity.py`):
  - `WorkspaceRepository.get_or_create_user_by_email()`, `get_user_by_id()`, `get_user_by_email()`, `update_user_plan_tier()` (syncing `User.plan_tier` and `Workspace.daily_cap`), `EmailTypeRepository.deactivate_workspace_playbook()`, and `ApplicationLedgerRepository.get_dashboard_ledger_and_analytics()`.
  - `ChannelIdentityStore.create_verify_code()`, `consume_verify_code()`, and `list_connected_channels()` across Redis and in-memory implementations.
- Built Sendblue (iMessage/RCS/SMS) adapter and inbound-first Verify webhook (`backend/app/adapters/sendblue.py`, `backend/app/api/webhooks/sendblue.py`, `backend/app/api/webhooks/telegram.py`, `backend/app/api/webhooks/__init__.py`):
  - `SendblueAdapter` verifying `X-Sendblue-Signature` HMAC-SHA256 / `sb-signing-secret`, parsing `iMessage`/`RCS`/`SMS` payloads and audio/PDF `media_url` attachments with SSRF guards, and rendering clean plain-text mobile cards via `POST /api/send-message`.
  - `POST /api/v1/webhooks/sendblue/webhook` supporting inbound-first 6-character `Sendblue Verify` linking and automatic routing into `MessageIntakeService` (Groq Whisper STT + 4s Redis debouncer).
- Built Merchant of Record billing service & webhooks (`backend/app/services/billing.py`, `backend/app/api/webhooks/billing.py`):
  - `verify_dodo_webhook_signature()` (Standard Webhooks + `X-Dodo-Signature`), `verify_paddle_webhook_signature()` (`Paddle-Signature`), `parse_dodo_webhook_event()`, `parse_paddle_webhook_event()`, `RedisBillingStore` (atomic webhook deduplication), and `BillingService` managing checkout sessions (`Dodo` / `Paddle`) and real-time daily send quota enforcement.
- Built Web App auth, Trust Front-Door REST API, and Next.js 15 frontend (`backend/app/services/web_auth.py`, `backend/app/api/auth.py`, `backend/app/api/dashboard.py`, `frontend/`):
  - Signed HMAC-SHA256 session tokens (`Bearer` + `HttpOnly` cookie) with Redis OTP magic-link verification (`dev_code` strictly suppressed in `staging`/`production`), token revocation, and strict `get_authenticated_context` tenant isolation.
  - `/api/v1/dashboard/*` endpoints for overview, `JOB_HUNT` / `PRODUCT_MARKETING` mode switching, SSRF-guarded link ingestion, PDF resume upload, custom `email_types` playbook editing, live Layer 3 Application Ledger & reply analytics, **"Pick Your Daily Copilot Channel"**, and MoR billing checkout.
  - Complete `frontend/` Next.js 15 + React 19 + TypeScript + Tailwind CSS application (`AuthGate`, `OnboardingView`, `PlaybookEditor`, `LedgerAnalytics`, `ChannelSelector`, `BillingPanel`, `TrustDashboard`) + Vitest / React Testing Library suite (`frontend/tests/TrustDashboard.test.tsx`).
- Added Production & Google CASA Tier 2 Hardening (`backend/app/core/hardening.py`, `backend/app/main.py`, `scripts/casa_security_check.py`, `scripts/casa_zap_baseline.sh`, `scripts/casa_zap_rules.tsv`, `CONTRIBUTING.md`, `ARCHITECTURE.md`):
  - OWASP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security`, and `Cache-Control: no-store` on `/api/v1/auth/*` and `/api/v1/oauth/*`), Redis-backed fixed-window rate limiting (`429` + `Retry-After`), webhook `Content-Length` size caps (`413`), and automated CASA preflight + OWASP ZAP baseline scripts.
- Added unit and integration tests:
  - `tests/unit/test_sendblue_and_billing_domain.py`
  - `tests/integration/test_web_auth_dashboard_sendblue_billing_hardening.py`
  - `frontend/tests/TrustDashboard.test.tsx`

### 2. High-Level & Low-Level Design Summary
- **HLD:** US/EU users land on the Next.js Trust Front-Door (`frontend/`), authenticate via 6-digit magic-link codes (`auth.py`), connect Gmail with minimal scopes (`gmail.send`, `gmail.readonly`), upload their resume PDF & proof links, choose `JOB_HUNT` or `PRODUCT_MARKETING` mode, customize `email_types` playbooks, monitor live Layer 3 reply analytics, and pick their daily copilot channel (Slack OAuth, Sendblue iMessage/RCS via inbound-first `Verify`, or Telegram). Meanwhile, Dodo Payments / Paddle MoR webhooks synchronize `User.plan_tier` and `Workspace.daily_cap` in real time, and every API/webhook request passes through FastAPI's OWASP security header, payload-limit, and Redis rate-limit middleware.
- **LLD:**
  - `resolve_request_settings(request.app.state)` ensures app-scoped `Settings` govern `dev_code` suppression, cookie `Secure` flags, and webhook secrets across multi-config test and production deployments.
  - `get_authenticated_context()` extracts Bearer/cookie tokens before checking `WebSessionService` so unauthenticated requests fail closed with `401` rather than `503`.
  - `BillingService.process_webhook()` deduplicates by `(provider, event_id)` in Redis (`SET NX`), resolves `user_id` via metadata/customer index/email, and updates `User.plan_tier` + `Workspace.daily_cap` atomically so `WarmupRateLimiter` immediately enforces `0/10/15/30` daily send limits.
- **Behind the Scenes:** Sendblue inbound-first `Verify` issues a 6-character code stored in Redis (`channel:verify:sendblue:{CODE}`) with a 15-minute TTL. When the user texts that code to the dedicated Sendblue number from iMessage or RCS, `sendblue_webhook()` atomically consumes the code via `GETDEL`, binds their E.164 phone number to `(tenant_id, workspace_id)`, sets `PreferredChat` to `SENDBLUE`, sends a welcome confirmation, and routes subsequent voice memos (`media_url` `.m4a`/`.caf`) straight into Groq Whisper Turbo + the 4s Redis debouncer.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Web App Trust Front-Door + "Pick Your Daily Copilot Channel" Selector for US/EU Conversion**
  - **Rationale:** Western US and European professionals will not grant Gmail OAuth access to an anonymous chat bot. A clean Next.js Trust Front-Door explaining minimal scopes, Fernet encryption, and approval-first sending establishes buyer trust while letting users choose their daily habit channel (Slack for B2B/tech, Sendblue iMessage/RCS for US consumers, Telegram for global power users).
- **Decision B: Sendblue ($100/mo Inbound-First `Verify`) Before Branded Carrier SimplyRCS ($1,050+ Upfront)**
  - **Rationale:** Sendblue ships in under an hour with $0 setup, native iMessage blue bubbles + RCS + voice memos, and breaks even at 4–6 paying subscribers, whereas SimplyRCS requires $1,050–$1,250+ upfront carrier/10DLC fees and 2–4 weeks of vetting. Because the core brain sits behind `ChannelAdapter`, SimplyRCS or WhatsApp can be swapped in during Phase 3 without changing LangGraph or memory code.
- **Decision C: Merchant of Record (Dodo Payments / Paddle) vs. Raw Stripe**
  - **Rationale:** Selling globally across US states and the EU triggers complex sales tax and VAT registration/remittance obligations from early revenue. Offloading tax compliance, invoicing, and chargebacks to an MoR (Dodo Payments or Paddle) keeps global expansion frictionless while preserving 70–85% gross margins.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Bot-Only Onboarding With No Web Dashboard Before Gmail OAuth**
  - **Why Rejected:** High drop-off among US/EU buyers when prompted to authorize Gmail from a raw chat link, and poor ergonomics for editing multi-field `email_types` JSON playbooks or inspecting reply analytics.
- **Alternative B: Paying $1,050+ Upfront for SimplyRCS + 10DLC Carrier Vetting on Day 1**
  - **Why Rejected:** Burns capital and delays launch by 2–4 weeks before validating consumer texting demand, whereas Sendblue validates US iMessage/RCS demand immediately at $100/mo.
- **Alternative C: Raw Stripe Integration Without MoR Tax Handling**
  - **Why Rejected:** Forces the founder to register, calculate, and remit US state sales tax and EU VAT across dozens of jurisdictions manually.

### 5. Verification & How to Review / Test
```bash
# 1. Backend lint, format check, strict mypy, full pytest suite & CASA preflight
uv run ruff format --check backend tests
uv run ruff check backend tests
uv run mypy backend/app
uv run pytest -v
uv run python scripts/casa_security_check.py

# 2. Frontend typecheck, lint, Vitest unit tests, and Next.js production build
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```


---

## [Part 11] — Close Part 10 Persistence Gaps: A/B Playbook Analytics Migration & SQL Billing Table (2026-11-29)

### 1. What Was Built
- **Additive Alembic migration `20261129_0002`** (`backend/alembic/versions/20261129_0002_playbook_analytics_and_billing_tables.py`):
  - Adds `email_type_slug VARCHAR(64) NULL` to `email_threads` with a composite index (`ix_email_threads_email_type_slug`) enabling per-playbook grouping queries.
  - Adds `email_type_slug VARCHAR(64) NULL` to `sent_emails` for per-send playbook attribution.
  - Creates `billing_subscriptions` table: `id UUID PK`, `user_id → users.id CASCADE`, `provider VARCHAR(32)`, `customer_id VARCHAR(160)`, `subscription_id VARCHAR(160)`, `plan_tier VARCHAR(32)`, `status VARCHAR(32)`, `current_period_end TIMESTAMPTZ`, `cancel_at_period_end BOOLEAN`, `created_at`/`updated_at` server-defaulted TIMESTAMPTZ; unique constraint `(user_id, provider)`; indexes on `(provider, customer_id)` and `(provider, subscription_id)`.
  - Creates `billing_webhook_events` table: `id UUID PK`, `provider VARCHAR(32)`, `event_id VARCHAR(255)`, `event_type VARCHAR(120)`, `user_id → users.id SET NULL`, `status VARCHAR(32)`, `processed_at TIMESTAMPTZ`, `created_at`/`updated_at` server-defaulted TIMESTAMPTZ; unique constraint `(provider, event_id)`.
  - Full `downgrade()` teardown: drops indexes and tables in reverse dependency order.
- **A/B Playbook Analytics end-to-end** (`backend/app/services/send_queue.py`, `backend/app/services/inbox_watcher.py`, `backend/app/db/repositories.py`, `frontend/`):
  - `JitteredSendQueueService.enqueue_approved_send()` and `dispatch_job()` propagate `ApprovedSendPayload.email_type_slug` into `QueuedEmailJob` and `ApplicationLedgerRepository.record_sent_email()`, populating `email_threads.email_type_slug` and `sent_emails.email_type_slug` on outbound sends (with Day +3/+7/+12 follow-ups and bounce-recovery co-founder drafts in `GmailInboxWatcherService._handle_bounce()` preserving the thread's slug).
  - `ApplicationLedgerRepository.get_dashboard_ledger_and_analytics()` groups `thread_list` by `email_type_slug`, counting `sent_count` and `reply_count` per slug, yielding live `PlaybookAnalyticsRow` entries in `DashboardAnalyticsSummary.playbook_breakdown` sorted by `(-reply_rate_pct, -sent_count, slug)`.
  - `frontend/src/lib/types.ts` and `frontend/src/components/LedgerAnalytics.tsx` render the **Playbook A/B Reply Analytics** breakdown cards and per-row `email_type_slug` tags in the Web App Trust Front-Door.
- **`SqlRedisBillingStore`, Multi-Provider Safety & FastAPI Wiring** (`backend/app/services/billing.py`, `backend/app/db/repositories.py`, `backend/app/main.py`):
  - `wire_web_and_billing_services()` (`backend/app/main.py`) now wires `SqlRedisBillingStore(session_provider=session_provider, redis_client=redis_client)` as the default runtime `BillingStore`.
  - `BillingRepository.upsert_subscription()` handles concurrent insert `IntegrityError` on `uq_billing_subscriptions_user_provider` via `begin_nested()` savepoint + update; `BillingRepository.get_subscription()` prioritizes `ACTIVE`/`TRIALING` subscriptions over cancelled rows when `User.plan_tier != FREE`.
  - `save_subscription()` / `get_subscription(..., provider=...)`: writes to PostgreSQL first, caches per-provider (`billing:sub:{user_id}:{provider}`) and authoritative primary (`billing:sub:{user_id}`) + customer/subscription indexes in Redis, and falls back to SQL on cache miss — surviving Redis wipes and provider switches cleanly.
  - `BillingService.process_webhook()` scopes provider metadata fallbacks per `(user_id, event.provider)`, protects active paid tiers from stale cancellations on superseded providers, and wraps `save_subscription()` + `mark_webhook_event()` inside the `release_webhook_event()` error handler so failed writes never strand claims in `"claimed"`.
  - `claim_webhook_event()` / `mark_webhook_event()`: Redis `SET NX` for atomic speed + SQL `BillingRepository.claim_webhook_event()` for durable idempotency (keeping Redis dedup warm on SQL replay hits and rolling back Redis on transient SQL errors), plus `BillingService.process_webhook()` audit status updates (`processed`, `ignored_unmatched_user`, `ignored_user_missing`).
  - `release_webhook_event()`: deletes both Redis key and SQL row on transient failure.
  - `resolve_user_id()`: reads Redis indexes first; falls through to `BillingRepository.resolve_user_id()` and repopulates Redis on hit.
- **Updated ORM models** (`backend/app/db/models.py`): `BillingSubscription` and `BillingWebhookEventLog` backed by migration `0002`; `User.billing_subscriptions` relationship added.
- **Tests** (`tests/unit/test_alembic_migration.py`, `tests/integration/test_part11_persistence.py`, `frontend/tests/TrustDashboard.test.tsx`):
  - `tests/unit/test_alembic_migration.py` asserts head `20261129_0002`, `billing_subscriptions`/`billing_webhook_events` tables, and `email_type_slug` columns on `email_threads` and `sent_emails`.
  - `tests/integration/test_part11_persistence.py` verifies `SqlRedisBillingStore` + FastAPI billing webhooks across full Redis wipes (`flushall()`), `email_type_slug` propagation through `JitteredSendQueueService`, and live `/api/v1/dashboard/ledger` `playbook_breakdown` analytics.
  - `frontend/tests/TrustDashboard.test.tsx` verifies Playbook A/B Reply Analytics UI rendering.

### 2. High-Level & Low-Level Design Summary
- **HLD:** Migration `20261129_0002` is strictly additive (`ALTER TABLE ... ADD COLUMN` + `CREATE TABLE`). The `email_type_slug` column tags every outbound email thread and individual sent-email with the playbook slug used, enabling the analytics dashboard to show per-slug sent/reply rates without any application-layer changes. `BillingSubscription` / `BillingWebhookEventLog` PostgreSQL tables make subscription state durable beyond Redis TTLs.
- **LLD:**
  - `SqlRedisBillingStore` reads from Redis (sub-millisecond) and falls through to SQL on miss; writes to SQL first (ACID), then Redis (eventual). `claim_webhook_event` uses a double-check protocol: Redis `SET NX` acquires a fast lock, SQL `INSERT` or existing check provides durable dedup (keeping the Redis key warm on SQL duplicate hits and rolling back Redis on transient SQL failures).
  - `BillingRepository` (already in `repositories.py`) exposes `upsert_subscription()`, `get_subscription()`, `claim_webhook_event()`, `release_webhook_event()`, `mark_webhook_event()`, and `resolve_user_id()` — all scoped to `BillingSubscription` / `BillingWebhookEventLog` ORM models with async SQLAlchemy.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A: Additive-Only Migration Strategy (No ALTER TABLE DROP COLUMN)**
  - **Rationale:** `email_type_slug` is nullable with no default so existing rows remain valid; billing tables are net-new. Additive-only migrations are reversible, forward-compatible with zero downtime on rolling deploys, and pass the existing `downgrade()` teardown in test.
- **Decision B: SQL-Primary `SqlRedisBillingStore` with Redis Read-Through Cache**
  - **Rationale:** Redis is an in-memory TTL store and can be wiped (OOM eviction, restarts, Redis Cluster rebalance). Storing subscription state only in Redis means a wipe silently breaks entitlement checks (`get_user_entitlement()`), re-opens webhook replay windows, and loses customer-ID → user-ID indexes. SQL provides ACID durability; Redis provides low-latency reads. The read-through pattern is simpler than dual-write without consistency gaps.
- **Decision C: Keep `RedisBillingStore` Alongside `SqlRedisBillingStore`**
  - **Rationale:** Existing tests and integration fixtures use `RedisBillingStore` directly (no DB session needed). Keeping it allows in-memory-only test environments to continue working while production wires `SqlRedisBillingStore`.

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A: Storing `playbook_slug` as a Separate Column (Different From `email_type_slug`)**
  - **Why Rejected:** The ORM model already uses `email_type_slug` as the canonical playbook identifier throughout `record_sent_email()`, `has_existing_outreach()`, `LedgerRowView`, and `get_dashboard_ledger_and_analytics()`. Renaming to `playbook_slug` would require a non-additive schema change, model rename, and widespread repository refactor. `email_type_slug` already serves the same semantic role.
- **Alternative B: Dual-Write to Both Redis and SQL Independently in `BillingService.process_webhook()`**
  - **Why Rejected:** Puts dual-write consistency logic in the service layer, which would require explicit error handling for partial failures. Encapsulating it in `SqlRedisBillingStore` keeps `BillingService` agnostic of persistence topology.
- **Alternative C: Moving Webhook Dedup Entirely to SQL (No Redis)**
  - **Why Rejected:** Redis `SET NX` is atomic and sub-millisecond at the application layer, providing the fastest first line of defense against replay storms before the SQL roundtrip.

### 5. Verification & How to Review / Test
```bash
# 1. Backend lint, format check, strict mypy, full pytest suite (156 tests, 0 failures)
uv run ruff format --check backend tests
uv run ruff check backend tests
uv run mypy backend/app
uv run pytest -v

# 2. CASA security preflight
uv run python scripts/casa_security_check.py

# 3. Confirm migration chain: 20261128_0001 → 20261129_0002
uv run alembic history
uv run alembic upgrade head   # requires live PostgreSQL

# 4. Frontend typecheck, lint, Vitest unit tests, and Next.js production build
cd frontend && npm run typecheck && npm run lint && npm test && npm run build
```

---

## [Frontend Boost] — Hybrid Editorial Marketing Landing Page & Redesigned Trust Dashboard (2026-11-29)

### 1. What Was Built
- Added a full Marketing Trust Landing Page (`frontend/src/components/LandingPage.tsx`) served at `/` for unauthenticated visitors while preserving direct inline magic-code OTP entry via `AuthGate.tsx` (`variant="hero"`).
- Upgraded the visual system (`frontend/src/app/globals.css`, `frontend/src/app/layout.tsx`) to a hybrid editorial palette: white (`#ffffff`) and warm-stone (`#f5f4f1`) editorial sections paired with obsidian (`#080a0f` / `#121519` / `#192232`) dark product scenes, electric cobalt CTAs (`#548bff` -> `#3064f2`), lavender (`#b8c5ff`) & warm gold (`#f5c46b`) highlights, peach editorial underlines (`#ffd0c4`), and semantic badges (`#e6f4ea`/`#137333`, `#feefc3`/`#8a5300`, `#fdecea`/`#b3261e`).
- Built landing-page sections: fixed editorial navbar, single-input hero pill capture with live `Job Hunt` / `Product Marketing` preview switcher, metrics proof strip, ATS `Auto-rejected` vs. Founder Direct Gmail comparison, 4-step iMessage/Sendblue bubble workflow, interactive obsidian product timeline (`Immediately` -> `About 5 minutes` -> `Week 1 onward` with `Needs you` counter), dark `"Humanized emails. Not AI slop."` compose critique + 3 Gmail OAuth safety promises, 3-column comparison table, channels strip, 4-tier pricing split (`FREE`, `WEEKLY_SPRINT`, `JOB_PRO`, `GROWTH`), `<details>` FAQ accordion, and dark editorial footer.
- Redesigned all authenticated workspace components (`TrustDashboard.tsx`, `OnboardingView.tsx`, `PlaybookEditor.tsx`, `LedgerAnalytics.tsx`, `ChannelSelector.tsx`, `BillingPanel.tsx`) to share the same hybrid editorial + obsidian-cobalt design language without altering backend API contracts (`api.ts`, `types.ts`).
- Extended `frontend/tests/TrustDashboard.test.tsx` to cover landing page sections, hero mode preview toggle, timeline tab switching, auth error paths, and non-401 session preservation.

---

## [Production Polish & Hardening] — Frontend Editorial Craft & Backend Production Readiness (2026-11-29)

### 1. What Was Built
- **Frontend UI & Copy Polish (`frontend/`):**
  - Loaded `Inter`, `Instrument Serif`, and `JetBrains Mono` via `next/font/google` in `frontend/src/app/layout.tsx`, added subtle architectural grid + elevation tokens in `frontend/src/app/globals.css`, and configured HTTP security headers in `frontend/next.config.ts`.
  - Removed internal tech-stack jargon across `LandingPage.tsx`, `AuthGate.tsx`, `TrustDashboard.tsx`, `OnboardingView.tsx`, `PlaybookEditor.tsx`, `LedgerAnalytics.tsx`, `ChannelSelector.tsx`, and `BillingPanel.tsx`.
  - Fixed Step 01 literal backtick rendering and shortened the hero email placeholder (`you@company.com`) so it never truncates on `375px` mobile screens.
  - Fixed a passive-effect state sync race in `OnboardingView.tsx` so user input is not overwritten by unchanged `overview` re-renders, and added callback notice banners (`?billing=success`, `?gmail=connected`, `?slack=installed`) in `TrustDashboard.tsx`.
- **Backend Production Readiness (`backend/app/`, `Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`):**
  - Added optional `RESEND_API_KEY` / `AUTH_EMAIL_FROM` transactional email delivery (`send_magic_code_email()`) and strict email validation in `services/web_auth.py` + `api/auth.py` with explicit warning logs when unconfigured in staging/production.
  - Hardened `create_app()` (`main.py`) to hide `/docs`, `/redoc`, and `/openapi.json` in `production` (when `DEBUG=false`), restrict CORS `allow_methods`, warn on default dev DB password in staging/production, and wrap unhandled exceptions in a JSON `500` handler that preserves `X-Request-ID` and OWASP security headers.
  - Rejects wildcard `ALLOWED_ORIGINS=["*"]` in staging/production (`core/config.py`).
  - Added browser-aware `302` redirects back to `FRONTEND_URL` on `/api/v1/oauth/google/callback` and `/api/v1/oauth/slack/callback` (`Accept: text/html`) for both success and cancellation (`?gmail=cancelled`, `?slack=cancelled`) while keeping JSON responses intact for API clients, returned `502` when configured Resend email delivery fails, tightened email validation, cleaned user-facing channel copy in `api/dashboard.py`, and sanitized PDF resume filenames.
  - Hardened `Dockerfile` (non-root `appuser`, `alembic.ini`, `HEALTHCHECK`, `--proxy-headers`), added production-only `prod-deps` + non-root `.next` ownership in `frontend/Dockerfile`, and updated `docker-compose.yml` (`required: false` `.env`, `migrate`, `frontend`, and full background worker fleet).
  - Extracted `frontend/src/lib/labels.ts` to format plan tiers, channel names, Gmail permission badges, and playbook titles without exposing raw enums, OAuth scope URLs, or provider names (`SENDBLUE`, `JOB_PRO`, `Phase 3`) in the dashboard; fixed comparison-table `border-separate` corner rendering and refined hero/pricing/footer polish in `LandingPage.tsx`.
- **Tests:** Added `tests/integration/test_production_hardening.py`, wildcard CORS test in `tests/unit/test_config.py`, and copy/placeholder/notice/zero-jargon dashboard assertions in `frontend/tests/TrustDashboard.test.tsx`.

---

## [UI Design System, Palette & Production Hardening] — Radix UI Primitives & End-to-End Polish (2026-11-30)

### 1. What Was Built
- **Connected Accessible UI Library & Unified Color Palette (`frontend/`):**
  - Installed `@radix-ui/react-tabs`, `@radix-ui/react-accordion`, `@radix-ui/react-slot`, `class-variance-authority`, `clsx`, and `tailwind-merge`.
  - Standardized semantic color palette tokens in `frontend/src/app/globals.css` (`--surface-paper`, `--surface-stone`, `--surface-input`, `--obsidian-950/900/850`, `--cobalt-500/600`, `--cobalt-tint`, `--peach-highlight`, `--gold-accent`, and semantic success/warning/danger/info surfaces) and built reusable primitives under `frontend/src/components/ui/` (`button.tsx`, `badge.tsx`, `card.tsx`, `input.tsx`, `alert.tsx`, `tabs.tsx`, `accordion.tsx`) + `frontend/src/lib/utils.ts`.
  - Upgraded `LandingPage.tsx`, `AuthGate.tsx`, `TrustDashboard.tsx`, `OnboardingView.tsx`, `PlaybookEditor.tsx`, `LedgerAnalytics.tsx`, `ChannelSelector.tsx`, and `BillingPanel.tsx` onto the unified UI primitives and palette; wired Radix `Tabs` for the Live Product Timeline (now adapting dynamically across `Job Hunt` and `Product Marketing` preview modes) and Radix `Accordion` for the FAQ.
- **Zero-Jargon & Onboarding Readiness Fixes (`frontend/` + `backend/`):**
  - Fixed `OnboardingAssessment` mapping in `frontend/src/lib/types.ts` and `OnboardingView.tsx` to read `next_prompt` and `completion_ratio` from the backend, added `formatOnboardingField()` in `frontend/src/lib/labels.ts` so internal field keys (`target_roles_or_icp`, `locations_or_exclusions`) never leak to the UI, and exposed Preferred Locations and Product Value Proposition fields in the Onboarding form.
  - Removed remaining internal terms from backend API responses (`email_types`, `HITL` in `backend/app/domain/billing.py`; `Block Kit`, `API cost` in `backend/app/api/dashboard.py`) and sample copy (`Bitcask`/`WAL`/`KV`).
- **Backend OAuth & Startup Hardening (`backend/`):**
  - Added graceful browser `302` redirects (`?gmail=error`, `?slack=error`) on expired/invalid OAuth state or upstream token exchange failures in `oauth_google.py` and `webhooks/slack.py` (while keeping JSON 400/502 errors for API callers), handled those query flags in `TrustDashboard.tsx`, and added a startup warning log when `RESEND_API_KEY` is missing in staging/production (`main.py`).
- **Tests:** Extended `tests/integration/test_production_hardening.py` and `frontend/tests/TrustDashboard.test.tsx`.

---

## [Interactive UI Boost] — Motion Primitives, Watermelon UI & Bencho Micro-Interactions (2026-11-30)

### 1. What Was Built
- **Motion Primitives (`motion-primitives.com`) + `motion` (`motion/react`):**
  - Installed `motion` in `frontend/package.json` and wrapped `RootLayout` in `MotionProvider` (`MotionConfig reducedMotion="user"`).
  - Added `animated-number.tsx`, `animated-group.tsx`, `in-view.tsx`, `border-trail.tsx`, and `spotlight.tsx` under `frontend/src/components/ui/`, plus smooth entrance transitions in `tabs.tsx` (`TabsContent`).
- **Watermelon UI (`ui.watermelon.sh`) & Bencho (`bencho.dev`) Micro-Interactions:**
  - Added `status-indicator.tsx` (live pinging status dots), `continuous-tabs.tsx` (`LayoutGroup` + spring `layoutId` pill/segmented/underline tabs), and `voice-memo-card.tsx` (playable waveform + countdown + transcription bubble).
  - Adapted Bencho MIT micro-interactions mapped to the project's semantic CSS tokens: `copy-field.tsx` (two-pages-to-checkmark morphing copy action), `check-key.tsx` (center-out ink-fill checkbox), `thinking-pill.tsx` (blur-roll pipeline stage indicator with shimmer sweep), and `progress-checklist.tsx` (spring progress bar + item checklist).
- **Landing & Dashboard Integration:**
  - Wired into `LandingPage.tsx`, `TrustDashboard.tsx`, `OnboardingView.tsx`, `PlaybookEditor.tsx`, `ChannelSelector.tsx`, `BillingPanel.tsx`, and `LedgerAnalytics.tsx` while preserving zero-jargon copy and all existing accessibility labels.
- **Tests:** Added `frontend/tests/UiPrimitives.test.tsx` covering edge cases (non-finite numbers, empty thinking steps, clipboard rejection fallback, disabled toggles, timer reset, and JSDOM `IntersectionObserver` shim in `vitest.setup.ts`).

---

## [CRM Thread Viewer & Mode-Tailored Backdoor/PumpGTM Experience] (2026-11-30)

### 1. What Was Built
- **CRM Thread Detail & Sequence Control API (`backend/app/domain/saas.py`, `backend/app/db/repositories.py`, `backend/app/api/dashboard.py`):**
  - Extended `LedgerRowView` with optional CRM context fields (`contact_role`, `signal_source`, `signal_url`, `funding_summary`, `ooo_return_date`, `latest_sent_at`, `sent_emails_count`) and added `followups_due_count` to `DashboardAnalyticsSummary`.
  - Added `due_now` server-side filtering (earliest-due-first, avoiding 100-row recency truncation) and `thread.contact_email` search coverage to `GET /api/v1/dashboard/ledger`.
  - Added `SentEmailRecordView` and `ThreadDetailView`, implemented `ApplicationLedgerRepository.get_thread_crm_detail()`, and exposed strictly tenant-scoped endpoints `GET /api/v1/dashboard/ledger/threads/{thread_id}` and `POST /api/v1/dashboard/ledger/threads/{thread_id}/complete`.
- **Frontend CRM & Click-Through Sent-Email Thread Viewer (`frontend/src/components/LedgerAnalytics.tsx`, `frontend/src/lib/api.ts`, `frontend/src/lib/types.ts`):**
  - Rendered calendar-day-accurate relative sent timing (`"Sent today"`, `"Sent 1 day ago"`, `"Sent X days ago"` + exact date), follow-up countdown/due status (`"Follow-up due now"`, `"Due tomorrow"`, `"Due in Xd"`, `"Replied — stopped"`, `"You replied — paused"`, `"OOO until ..."`), and quick triage pills (`Follow-Up Due Now`, `Needs Approval`, `Replied`) synced with `"Needs you"` telemetry jumps.
  - Added an accessible slide-over Thread & Sent-Email Viewer dialog (with race-safe async request guards, retry button, and instant post-completion badge sync) displaying company/signal context, match rationale, verified contact source link, chronological dispatched email bodies (`Initial Outreach (Day 0)`, `Follow-Up #1..3`, subject, `Resume PDF attached` badge, proof points used, copy-to-clipboard), and `"Mark Sequence Complete"`.
- **Full Mode-Specific Experience (`LandingPage.tsx`, `TrustDashboard.tsx`, `OnboardingView.tsx`, `PlaybookEditor.tsx`, `BillingPanel.tsx`, `continuous-tabs.tsx`, `globals.css`):**
  - **`JOB_HUNT` (BackdoorAI editorial experience):** High-contrast paper/stone hero, ATS auto-rejection vs. direct founder inbox thread, voice-first 4-step iMessage loop, Candidate Application CRM showcase, and `Free` / `Weekly Sprint ($7/wk)` / `Job Seeker Pro ($19/mo)` offering focus.
  - **`PRODUCT_MARKETING` (PumpGTM obsidian GTM command experience):** Obsidian dark command hero (`obsidian-grid-bg`), live buying-signal trigger radar, `"Needs you"` telemetry pill, Playbook A/B attribution, GTM Pipeline CRM showcase, and `Growth / Outbound ($39/mo)` offering focus plus dynamic Service Capabilities comparison matrix in `BillingPanel.tsx`.
- **Tests:** Extended `tests/integration/test_web_auth_dashboard_sendblue_billing_hardening.py` (CRM thread detail, `followups_due_count`, sequence completion, invalid UUID 400, cross-tenant 404 isolation) and `frontend/tests/TrustDashboard.test.tsx` (CRM relative dates, follow-up due now, click-through thread viewer, Escape close, and dual-mode BackdoorAI/PumpGTM flows).

---

## [Part 12] -- Matching Guardrails, Dynamic 1-Page PDF Tailoring, Phase 3 Channels & Growth Loops (2026-11-30)

### 1. What Was Built
- **Candidate Eligibility, Experience/Seniority & Location Guardrails:**
  - Extended `UserProfileSchema` (`backend/app/domain/memory.py`), `ProfilePatch` (`backend/app/domain/agent.py`), `UpdateProfileInput` (`backend/app/agents/tools.py`), and `OnboardingView.tsx` with `years_of_experience` (`float | None`) and `seniority_level` (`intern` / `new_grad` / `early_career` / `mid` / `senior` / `staff_plus`), automatically inferred via `infer_candidate_experience_from_text()` during PDF resume uploads (`/api/v1/dashboard/onboarding/resume` & chat intake).
  - Parsed startup hiring requirements (`required_seniority`, `min_years_experience`, `target_roles`, `remote_ok`) across `DiscoveredStartupCandidate` (`backend/app/domain/discovery.py`), discovery connectors (`backend/app/services/discovery_connectors.py`), and `SharedStartup` (`backend/app/db/models.py`).
  - Added deterministic `evaluate_candidate_eligibility()` gating (`leads_skipped_eligibility`), configurable `matching_min_similarity_score` (`0.15` default via settings, `leads_skipped_low_fit`), and optional lightweight LLM Two-Sided Fit Check (`_check_two_sided_fit`) in `StartupMatchingService` (`backend/app/services/matching.py`).
- **Dynamic Per-Startup 1-Page Tailored PDF Resume (`backend/app/services/resume_tailor.py`):**
  - Built `rank_proof_cards_for_startup()` and pure-Python PDF 1.4 generator `render_single_page_resume_pdf()` inside `TailoredResumeService`, wired into `JitteredSendQueueService` (`resume_tailoring_enabled=True`) with clean fallback to the uploaded PDF when Proof Cards/summary are absent, plus `GET /api/v1/dashboard/resume/tailor-preview` and authenticated PDF preview download in `OnboardingView.tsx`.
- **Phase 3 Channels: WhatsApp Business Cloud API & Branded Carrier RCS (`SimplyRCS`):**
  - Added `WhatsAppAdapter` (`backend/app/adapters/whatsapp.py`) + `/api/v1/webhooks/whatsapp/webhook` (`GET` challenge + `POST` `X-Hub-Signature-256` HMAC verification, scoped strictly to structured task notifications, approval templates, voice/PDF intake, and button replies per Meta Jan 2026 policy).
  - Added `SimplyRCSAdapter` (`backend/app/adapters/rcs.py`) + `/api/v1/webhooks/rcs/webhook` (rich approval cards, quick-reply postbacks, media attachment downloads, `X-SimplyRCS-Signature` / secret verification) and wired both into `AdapterRegistry` (`main.py`, `workers/__main__.py`), `/api/v1/dashboard/channels/*`, and `ChannelSelector.tsx`.
- **Built-In Growth Loops (`backend/app/domain/growth.py`, `backend/app/services/growth.py`, `backend/app/api/growth.py`, `frontend/src/components/GrowthPanel.tsx`):**
  - Implemented public daily `"Hiring & Funded Startups Today"` digest (`GET /api/v1/growth/digest`) with blurred founder names/emails and authenticated 1-click unlock (`POST /api/v1/growth/digest/{startup_id}/unlock`), referral deep links (`?ref=CODE` capture in `AuthGate.tsx`, redemption in `/api/v1/auth/verify` & `/api/v1/growth/referrals/redeem`), and one-tap anonymized `"Reply Receipt"` metrics + downloadable SVG card (`GET /api/v1/growth/reply-receipt`, `/card.svg`) surfaced in `GrowthPanel.tsx` and `LedgerAnalytics.tsx`.
- **Additive Alembic Migration `20261130_0003`:**
  - `backend/alembic/versions/20261130_0003_matching_requirements_and_referrals.py` (`down_revision = "20261129_0002"`) adds `referral_code`, `referred_by_user_id`, `bonus_days_balance` to `users`, hiring requirement columns to `shared_startups`, and creates `referral_redemptions`.
- **Tests:**
  - Added unit tests `tests/unit/test_matching_guardrails_and_resume_tailor.py`, `tests/unit/test_phase3_channels.py`, `tests/unit/test_growth_domain.py`, updated `tests/unit/test_alembic_migration.py`, added end-to-end `tests/integration/test_part12_guardrails_tailor_channels_growth.py`, and expanded `frontend/tests/TrustDashboard.test.tsx`.


---

## [Admin Part A1] - Admin Security Boundary, RBAC & Append-Only Audit Foundation (2026-12-02)

### What Was Built
- **Isolated Configuration & Security Hardening:**
  - `backend/app/core/config.py`: Added isolated `ADMIN_JWT_SECRET`, `ADMIN_ENCRYPTION_KEY`, `ADMIN_COOKIE_NAME` (`outreach_admin_session`), `ADMIN_JWT_TTL_SECONDS`, `ADMIN_MAGIC_CODE_TTL_SECONDS`, `ADMIN_ALLOWED_EMAILS`, and `ADMIN_TOTP_ISSUER`, plus startup validation ensuring `ADMIN_JWT_SECRET != SECRET_KEY`, `ADMIN_ENCRYPTION_KEY != OAUTH_ENCRYPTION_KEY`, and `ADMIN_COOKIE_NAME != SESSION_COOKIE_NAME`.
  - `.env.example`: Documented all seven `ADMIN_*` environment variables.
  - `backend/app/core/hardening.py`: Routed `/admin-api/auth/*` to the strict auth rate-limit bucket, `/admin-api/*` to the API rate-limit bucket, and enforced `Cache-Control: no-store` on all `/admin-api/*` responses.
- **Pure Domain Contracts, Secret Redaction & RFC 6238 TOTP:**
  - `backend/app/domain/enums.py` & `backend/app/domain/admin.py`: Added `AdminRole` (`SUPER_ADMIN`, `SUPPORT`, `OPS`), `FeatureFlagScope` (`GLOBAL`, `TENANT`), recursive `redact_secrets()`, pure-Python RFC 6238 TOTP (`generate_totp_secret`, `compute_totp_code`, `verify_totp_code`, `build_totp_provisioning_uri`), `AdminTokenClaims`, `AdminContext`, `AdminUserView`, `AuditLogView`, and `FeatureFlagView` (exported via `backend/app/domain/__init__.py`).
- **ORM Schema, Database Triggers & Additive Alembic Migration:**
  - `backend/app/db/models.py`: Added `AdminUser`, `AuditLog`, `FeatureFlag` (with `ck_feature_flags_scope_tenant_consistency`), and the `_install_audit_log_immutability_triggers` SQLAlchemy `after_create` hook installing dialect-specific triggers that block `UPDATE` and `DELETE` on `audit_logs` in both SQLite and PostgreSQL.
  - `backend/alembic/versions/20261202_0004_admin_security_and_audit_foundation.py`: Created additive migration (`down_revision = "20261130_0003"`) creating `admin_users`, `audit_logs` + `prevent_audit_logs_mutation()` / `trg_audit_logs_immutable`, and `feature_flags`, with clean `downgrade()`.
- **Isolated Admin Services, Repositories & `/admin-api/*` Endpoints:**
  - `backend/app/services/admin_audit.py`: Implemented transactional `record_audit_log()` (enforcing non-empty reason >= 3 chars, applying `redact_secrets()`, flushing inside the caller's `AsyncSession`).
  - `backend/app/db/admin_repositories.py`: Added `AdminRepository` for operator lookups/upserts, encrypted TOTP persistence, feature flag upserts, and audit log filtering.
  - `backend/app/services/admin_auth.py`: Implemented `AdminSecretCipher` and `AdminAuthService` issuing/verifying HS256 Admin JWTs (`iss="outreach-admin"`, `aud="outreach-admin-api"`), single-use allowlisted login codes with 5-attempt lockout, pending TOTP enrollment secrets, and Redis-backed JWT revocation.
  - `backend/app/api/admin/{__init__.py,deps.py,auth.py,governance.py}` & `backend/app/main.py`: Mounted `admin_router` at `/admin-api` (`auth/{request-code,verify,logout,me,totp/setup,totp/enable}`, `admin-users`, `audit-logs`, `flags`), wired `wire_admin_services()` during FastAPI lifespan, and enforced `require_admin_role(...)` RBAC.
- **Verification & Security Tooling:**
  - Added `tests/unit/test_admin_part_a1.py`, `tests/integration/test_admin_a1_security_and_audit.py`, expanded `tests/unit/test_config.py`, `tests/unit/test_alembic_migration.py`, and updated `scripts/casa_security_check.py`.

### Behind the Scenes (HLD & LLD Summary)
- **Dual Security Planes:** Customer endpoints under `/api/v1/*` verify customer `HMAC-SHA256` tokens using `SECRET_KEY` and cookie `outreach_session`. Admin endpoints under `/admin-api/*` verify `HS256` Admin JWTs signed with `ADMIN_JWT_SECRET`, checked against `iss="outreach-admin"` and `aud="outreach-admin-api"`, cookie `outreach_admin_session` (`Path=/admin-api`, `HttpOnly`, `SameSite=Lax`), live `ADMIN_ALLOWED_EMAILS` membership, and an active row in `admin_users`.
- **Operator Login & TOTP 2FA State Machine:** Allowlisted email requests a 6-digit OTP (`/admin-api/auth/request-code`, stored in Redis for `ADMIN_MAGIC_CODE_TTL_SECONDS`, 5-attempt lockout) -> exchanges OTP (+ 6-digit TOTP if `totp_secret_encrypted` is set) at `/admin-api/auth/verify`. The very first allowlisted operator auto-bootstraps as `SUPER_ADMIN`; subsequent allowlisted newcomers default to `SUPPORT` until promoted by a `SUPER_ADMIN`.
- **Transactional Audit Trail:** Every state-changing admin handler executes domain mutation and `record_audit_log(...)` inside the same `sessions.acquire()` transaction. `redact_secrets()` strips sensitive keys (`api_key`, `secret`, `token`, `totp`, `password`, etc.) and inline credentials (`Bearer ...`, `whsec_...`, `gAAAAA...`) before flushing to `audit_logs`. Database triggers reject any SQL `UPDATE` or `DELETE` against `audit_logs`.

### Why It Was Done This Way (Architectural Decisions)
- **Strict Cryptographic & Cookie Isolation:** Using dedicated signing (`ADMIN_JWT_SECRET`), encryption (`ADMIN_ENCRYPTION_KEY`), and path-scoped `HttpOnly` cookies (`ADMIN_COOKIE_NAME` with `Path=/admin-api`) guarantees zero blast-radius overlap if customer credentials leak or if customer browsers make cross-route requests.
- **Database-Level Append-Only Enforcement:** Trigger-level immutability in PostgreSQL and SQLite ensures even application bugs, raw SQL maintenance scripts, or compromised app roles cannot rewrite or delete historical forensics.
- **Atomic Mutation + Audit Commit:** Binding `record_audit_log()` to the same `AsyncSession` transaction guarantees no silent un-audited mutations on success and no orphan audit entries on rollback.
- **Zero-Dependency Standard-Library Crypto & TOTP:** Implementing RFC 7519 HS256 JWTs and RFC 6238 TOTP directly on Python's `hmac`, `hashlib`, `base64`, and `struct` modules eliminates extra package attack surface while keeping deterministic clock testing simple.

### Why NOT the Alternative Way (Rejected Approaches)
- **Rejected: Adding an `is_admin` claim or column to customer `users` / JWTs:** A bug or secret exposure in customer magic links, webhooks, or CSRF surfaces could elevate a tenant session into cross-tenant operator access. Separating `admin_users`, `ADMIN_JWT_SECRET`, and `/admin-api/*` removes that escalation path completely.
- **Rejected: Application-only audit logging (`log_audit_event()` outside DB transaction or in plain logs):** Best-effort async fire-and-forget audit helpers can drop entries after DB commit on crash or leave false audit rows when a transaction rolls back, and log streams can be truncated or rotated away without DB-enforced integrity.
- **Rejected: Storing TOTP secrets under `OAUTH_ENCRYPTION_KEY`:** Rotating or sharing OAuth encryption keys for customer Gmail credentials should never decrypt internal admin MFA seeds, and compromising admin DB backups must not assist customer token decryption.

---

## [Admin Part A2] - Tenant Operations, Billing Reconciliation & Safe Impersonation (2026-12-02)

### What Was Built
- **Additive Schema & Alembic Migration (`backend/alembic/versions/20261202_0005_admin_tenant_ops_billing_referrals.py`, `backend/app/db/models.py`):**
  - Extended `billing_webhook_events` (`BillingWebhookEventLog`) with `payload_json`, `error_message`, `received_at`, and index `ix_billing_webhook_events_status_received`.
  - Added `tenant_quota_overrides` (`TenantQuotaOverride`: `tenant_id` PK, `daily_send_cap_override`, `trial_expires_at_override`, `workspace_mode_override`, `is_suspended`, `suspension_reason`, `updated_at`).
  - Added `referral_ledger` (`ReferralLedger`: `id`, `referrer_tenant_id`, `referred_tenant_id` unique, `referral_code`, `status`, `commission_cents`, `fraud_flags_json`, `ip_address`, `created_at`).
  - Added `users.last_ip_address` (`User.last_ip_address`) captured during verified customer logins and referral redemptions.
- **Domain Contracts, Fraud Heuristics & Quota Enforcement (`backend/app/domain/enums.py`, `backend/app/domain/admin.py`, `backend/app/domain/email_dispatch.py`, `backend/app/domain/__init__.py`):**
  - Added `BillingWebhookStatus`, `ReferralLedgerStatus`, `ImpersonationMode`, `DISPOSABLE_EMAIL_DOMAINS`, `canonicalize_email_identity()`, `is_disposable_email_domain()`, `detect_referral_fraud_flags()`, and strict Pydantic v2 view schemas (`TenantSearchHitView`, `TenantDetailView`, `TenantQuotaOverrideView`, `BillingWebhookEventView`, `BillingResyncResultView`, `ReferralLedgerView`, `ImpersonationTokenView`).
  - Updated `compute_warmup_status()`, `WarmupRateLimiter.get_status()`, `JitteredSendQueueService.dispatch_job()`, `MatchingService.process_user_morning_drop()`, `WorkspaceRepository.resolve_effective_plan_tier()`, `BillingService.get_user_entitlement()`, `/api/v1/auth/me`, and `/api/v1/dashboard/{overview,ledger,billing}` to enforce `daily_send_cap_override` (clamped at 50/day max without overwriting the underlying workspace cap), `trial_expires_at_override` expiry, and `is_suspended` (blocking dispatch and cancelling queued jobs).
- **Channel Reverse Lookup, Repositories & Admin Services (`backend/app/services/channel_identity.py`, `backend/app/db/repositories.py`, `backend/app/db/admin_repositories.py`, `backend/app/services/billing.py`, `backend/app/services/admin_billing.py`, `backend/app/services/growth.py`):**
  - Added `ChannelIdentityStore.find_tenants_by_external_id()` across Redis and in-memory stores to match Telegram IDs, Slack team/user IDs (including `save_slack_installation`), and E.164/normalized phone numbers.
  - Added `AdminTenantRepository`, `AdminBillingRepository`, and `AdminReferralRepository`, plus `AdminBillingService` supporting Dodo/Paddle live API subscription reconciliation (with `subscription_id` validation and cross-provider `superseded_downgrade` protection) and audited webhook payload replay.
  - Updated `BillingService.process_webhook()` to persist secret-redacted `payload_json` and failure diagnostics, and updated `GrowthRepository.redeem_referral_code()` to write `referral_ledger` entries with automatic fraud flag evaluation.
- **Safe Impersonation & Middleware Guard (`backend/app/core/security.py`, `backend/app/services/web_auth.py`, `backend/app/api/auth.py`, `backend/app/main.py`):**
  - Extended `SessionTokenClaims` and `RequestContext` with `impersonated_by`, `impersonator_email`, and `impersonation_mode`, added `WebSessionService.issue_impersonation_token()` (strictly capped at 900s / 15 minutes, `READ_ONLY` default), exposed `impersonation` state on `GET /api/v1/auth/me`, and wired `is_impersonation_mutation_blocked()` into both `request_context_middleware` (`main.py`) and `get_authenticated_context()` (`web_auth.py`).
- **Admin Endpoints & Verification (`backend/app/api/admin/{tenants.py,billing.py,referrals.py,__init__.py}`, `scripts/casa_security_check.py`, `tests/unit/test_admin_part_a2.py`, `tests/unit/test_alembic_migration.py`, `tests/integration/test_admin_a2_tenant_billing_referrals_impersonation.py`):**
  - Exposed `/admin-api/tenants*` (unified search, detail, `extend-trial`, `override-cap`, `workspace-mode`, `suspend`, `unsuspend`, `impersonate`), `/admin-api/billing*` (`webhooks`, `webhooks/{id}/retry`, `resync/{tenant_id}`), and `/admin-api/referrals*` (list, `scan`, `{id}/decision` with bonus-day clawback on `VOID`).

### Behind the Scenes (HLD & LLD Summary)
- **Unified Search Flow:** `GET /admin-api/tenants?q=...` queries Redis `ChannelIdentityStore.find_tenants_by_external_id(q)` (indexed `channel:ext_idx:*` sets plus fallback scans over `channel:connected:*`, `channel:bind:*`, and `channel:team_user:*`) in parallel with SQL filters on `users.id`, `workspaces.id`, `users.email`, `users.full_name`, and `users.referral_code`, then aggregates workspace mode, connected channels, rule counts, and `sent_emails` totals without ever exposing OAuth tokens.
- **Override & Suspension Propagation:** `tenant_quota_overrides` is checked at read time (`WorkspaceRepository.resolve_effective_plan_tier`, `WarmupRateLimiter.get_status`, `/api/v1/auth/me`, `/api/v1/dashboard/{overview,ledger,billing}`), morning-drop time (`MatchingService`), and send time (`JitteredSendQueueService.dispatch_job`) without mutating underlying `workspaces.daily_cap` during temporary cap overrides, while `suspend` / `unsuspend` also toggles `users.is_active` atomically inside the same audited transaction so background workers (`list_active_workspaces`) and customer auth routes immediately enforce the hold.
- **MoR Reconciliation & Webhook Queue:** Incoming Dodo/Paddle webhooks persist `redact_secrets(raw_payload)` into `billing_webhook_events.payload_json`. `POST /admin-api/billing/resync/{tenant_id}` calls the configured Dodo or Paddle `/subscriptions/{subscription_id}` REST endpoint, updates `billing_subscriptions`, `users.plan_tier`, `workspaces.daily_cap`, and Redis `BillingStore` cache, and appends `BILLING_RESYNCED` to `audit_logs`.
- **Safe Impersonation Guard:** `POST /admin-api/tenants/{tenant_id}/impersonate` defaults to `READ_ONLY` (15-minute max TTL) and restricts `ELEVATED` to `SUPER_ADMIN`. Customer requests under `/api/v1/*` pass through `request_context_middleware` and `get_authenticated_context()`, blocking `POST`/`PUT`/`PATCH`/`DELETE` (except `/api/v1/auth/logout`) and OAuth initiation `GET`s with HTTP `403` (`IMPERSONATION_READ_ONLY`) unless `impersonation_mode == "ELEVATED"`.

### Why It Was Done This Way (Architectural Decisions)
- **Additive Extension of `billing_webhook_events` Instead of a Duplicate Table:** Reusing the existing Part 11 `billing_webhook_events` table via additive columns (`payload_json`, `error_message`, `received_at`) preserves existing idempotency guarantees while giving operators full queue inspection and replay capabilities.
- **Dual-Layer Impersonation Guard (Middleware + Dependency):** Enforcing `READ_ONLY` impersonation checks in `request_context_middleware` (`main.py`) as well as `get_authenticated_context()` (`web_auth.py`) prevents future customer routes or non-standard handlers from accidentally allowing mutations under a read-only support session.
- **Clamping `daily_send_cap_override` at 50/day:** Applying a hard platform safety ceiling even when operators raise a tenant's daily cap protects shared Gmail OAuth sender reputation and prepares cleanly for Part A4 deliverability circuit breakers.

### Why NOT the Alternative Way (Rejected Approaches)
- **Rejected: Full-Access Customer Impersonation Tokens Without `READ_ONLY` Default:** Issuing unrestricted customer sessions for support debugging creates high risk of accidental outbound emails or billing changes; defaulting to 15-minute `READ_ONLY` sessions guarded by middleware eliminates accidental mutations while still allowing `SUPER_ADMIN` elevation when explicitly audited.
- **Rejected: Storing Raw Unredacted MoR Webhook Payloads or Impersonation Tokens in `audit_logs`:** Raw webhook metadata or bearer tokens in audit tables create credential leakage vectors; redacting payloads via `redact_secrets()` and logging only `session_jti` / metadata keeps forensics complete and secret-free.
- **Rejected: Blocking Referral Redemptions Synchronously on Soft Heuristics Like IP Matching:** Hard-blocking signups from shared office/university NAT IPs causes false-positive user friction; logging `ReferralLedger` rows with `FLAGGED` status lets legitimate users onboard while giving operators 1-click `VOID` with automatic bonus-day clawback for confirmed abuse.


---

## [Standalone Separation, Production Hardening & Responsive UI] - Dual `job/` & `gtm/` SaaS Stacks (2026-12-04)

### 1. What Was Built
- **Complete Two-Project Repository Split (`job/` & `gtm/`, commit `8951444`):**
  - Replaced the shared `backend/` and `frontend/` layout with two completely standalone, independently buildable project folders: `job/` (`PRODUCT_LINE=job_seeker`, API `:8000`, Next.js `:3000`, Postgres `:5432`, Redis `:6379`) and `gtm/` (`PRODUCT_LINE=product_marketer`, API `:8001`, Next.js `:3001`, Postgres `:5433`, Redis `:6380`).
  - Provisioned dedicated `backend/`, `frontend/`, `tests/`, `scripts/`, `pyproject.toml`, `uv.lock`, `alembic.ini`, `Dockerfile`, `docker-compose.yml`, `Makefile`, `.gitignore`, `.env.example`, and `README.md` inside both `job/` and `gtm/`, with root `Makefile`, `README.md`, `ARCHITECTURE.md`, and `CONTRIBUTING.md` updated accordingly.
- **SaaS Production-Readiness & Full Redis Isolation (`job/` & `gtm/`):**
  - Propagated `settings.redis_key_prefix` (`job_seeker:` / `product_marketer:`) across every Redis-backed store and worker (`JitteredSendQueueService`, `WarmupRateLimiter`, `FollowUpEngineService`, `FollowUpApprovalHandler`, `ReplyBriefActionHandler`, `GmailInboxWatcherService`, `WeeklyRecrawlWorker`, `MorningDropWorker`, `RedisBillingStore`, `RedisDebounceBuffer`, `RedisChannelIdentityStore`, `RedisHITLSessionRegistry`, and `WebSessionService`).
  - Hardened backend & frontend Dockerfiles (`uv export --no-emit-project`, non-root users, `STOPSIGNAL SIGTERM`, `NO_PROXY=127.0.0.1,localhost`, proxy-safe loopback healthchecks, standalone Next.js `node server.js`) and Compose manifests (`init: true`, `no-new-privileges:true`, bounded `json-file` log rotation, worker `--healthcheck` probes).
  - Enforced `Cache-Control: no-store` on `/api/v1/growth/referrals` and `/api/v1/growth/reply-receipt`, blocked `ELEVATED` impersonation tokens when `TenantQuotaOverride.is_suspended` is active, added Next.js `global-error.tsx`, `sitemap.ts`, and `robots.txt` routes with safe empty `NEXT_PUBLIC_SITE_URL` fallbacks, and added matrix CI in `.github/workflows/ci.yml`.
- **Cross-Device Responsive UI Refinements (`job/frontend/` & `gtm/frontend/`):**
  - Upgraded form primitives (`ui/input.tsx`, `AuthGate.tsx`) to `text-base sm:text-sm min-h-10` to eliminate iOS Safari focus zoom while keeping compact desktop styling, and added `scroll-padding-top: 5.5rem` plus `.no-scrollbar` in `globals.css`.
  - Added collapsible mobile/tablet navigation menus (`LandingPage.tsx`), compact mobile sticky headers & 2-column telemetry grids (`TrustDashboard.tsx`), `snap-x` swipeable tabs (`ui/continuous-tabs.tsx`), stacked mobile card-rows (`block md:table`) with full-width filters in `LedgerAnalytics.tsx`, sticky capability columns in `BillingPanel.tsx` & comparison tables, and `h-[100dvh]` safe-area slide-over drawers.
- **Documentation & Verification:**
  - Updated `ARCHITECTURE.md` (Admin Parts A1–A2, two-project split, CI, responsive UI) and `CHANGELOG.md`.
  - Verified independently across `job/` and `gtm/`: Python `ruff format`/`ruff check`, strict `mypy` (103 source files each), `casa_security_check.py`, `alembic heads` (`20261202_0005`), `docker compose config -q`, `196 passed` pytest tests per project, and `npm run typecheck`, `lint`, `test` (`23 passed` in `job/frontend`, `20 passed` in `gtm/frontend`), and Next.js production `build` in both frontends.
