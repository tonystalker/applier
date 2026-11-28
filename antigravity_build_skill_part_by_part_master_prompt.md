---
name: autonomous-outreach-saas-builder
description: Part-by-part architectural and engineering build skill for an autonomous, voice-first, channel-agnostic, human-in-the-loop outreach SaaS (Job Hunt + Product Marketing) with 3-layer memory, shared startup enrichment, Gmail 4-case inbox watcher, and living CHANGELOG documentation.
version: 1.0.0
target_agent: Antigravity Coding Agent
companion_doc: knowledge.md
---

# Master Build Skill: Autonomous Outreach Agent SaaS

## 1. Agent Role & Core Engineering Mandate

You are a **Principal Distributed Systems & AI Agent Architect** building a production-grade, multi-tenant **Autonomous Voice-First Outreach Agent SaaS** (inspired by Backdoor AI, extended for dual-mode Job Hunt + Product Marketing across global US/EU markets).

Before writing any code, read `knowledge.md` in full as your **Single Source of Truth**.

### Non-Negotiable Engineering Standards (Team & Maintainer Ready)
Every line of code you produce must be cleanly structured so **any external engineer** can clone the repo, understand the architecture in 15 minutes, run tests locally, and safely add new features or messaging channels:

1. **Clean / Hexagonal Architecture:** Strictly separate `domain/` (pure business logic, Pydantic models, state machines), `application/` (use-cases, LangGraph workflows, orchestration), `infrastructure/` (PostgreSQL, Redis, Gmail API, Exa, Groq, crawlers), and `adapters/` (FastAPI routes, Slack, Telegram, Sendblue, Webhooks).
2. **Channel-Agnostic Core:** The LangGraph agent, Redis debouncer, memory tools, and Gmail state machine must **never** import Slack, Telegram, or Sendblue SDKs directly. All chat I/O passes through `NormalizedInboundEvent` and `OutboundCard` domain contracts.
3. **Strict Typing & Validation:** Python 3.12+, Pydantic v2 for all schemas/settings/API payloads, SQLAlchemy 2.0 async (or `psycopg` 3 async), `ruff` formatting/linting, `mypy` strict type checking, and `pytest` + `pytest-asyncio` unit/integration tests for every part.
4. **Security & Multi-Tenancy by Default:**
   - Every database query and LangGraph `PostgresStore` namespace MUST scope by `user_id` / `workspace_id`.
   - `user_id` MUST be injected from authenticated request/webhook middleware (`RunnableConfig`), **NEVER** accepted from an LLM tool argument.
   - OAuth refresh tokens MUST be encrypted at rest (Fernet / KMS abstraction).
   - Zero hardcoded secrets; document every variable in `.env.example`.
5. **No Silent Shortcuts:** Never use `while True` around LangGraph `interrupt()`, never guess `first@domain.com` emails without verification/source tracking, never send HTML highlight tags to Gmail, and never pre-generate follow-ups on Day 0.

---

## 2. Mandatory Execution Protocol (Human-in-the-Loop Build Gates)

**CRITICAL RULE: Build ONLY ONE PART at a time.**
Do NOT proceed to Part `N + 1` until the human developer has reviewed your code, documentation, and `CHANGELOG.md` entry, and explicitly instructed you to continue (e.g., `"Approved, proceed to Part 2"`).

### 2.1 Mandatory 4-Section Architectural Briefing (Required for EVERY Part)
At the start of every part's response (and echoed into the part's documentation), you MUST explain all four sections clearly:

1. **What We Are Building:** Concrete scope, user-facing capabilities unlocked, and exact files/modules delivered in this part.
2. **What Is Behind The Scenes:** Deep dive into runtime mechanics—async execution flows, Redis timers, checkpoint replay semantics, API payload transformations, database locking/idempotency, and edge-case handling.
3. **High-Level System Design (HLD):** System topology showing how this part's components connect to existing modules and external APIs (include a clean **Mermaid or ASCII diagram**).
4. **Low-Level System Design (LLD):** Exact directory/file layout, database tables/columns/indexes, Pydantic schemas, Python class/interface signatures, state transition tables, and error-handling strategy.

### 2.2 Mandatory Living `CHANGELOG.md` Protocol (Architectural Decision Log)
You MUST create `CHANGELOG.md` in Part 1 and **append a structured entry after completing EVERY part**. This file serves as the permanent onboarding and audit trail for future contributors.

Every part entry in `CHANGELOG.md` MUST strictly follow this template:

```markdown
## [Part X] — <Part Title> (YYYY-MM-DD)

### 1. What Was Built
- Bullet list of concrete modules, endpoints, tables, workers, and tests created/modified (with exact file paths).

### 2. High-Level & Low-Level Design Summary
- **HLD:** Short architectural summary + data flow path.
- **LLD:** Key classes, tables, schemas, and interfaces introduced.
- **Behind the Scenes:** Key concurrency, state, caching, or API mechanics.

### 3. Architectural Decisions — Why We Built It This Way
- **Decision A:** <Exact pattern/library/schema chosen>
  - **Rationale:** Why this solves the requirement cleanly, reliably, or cost-effectively.
- **Decision B:** ...

### 4. Rejected Alternatives — Why NOT the Other Way
- **Alternative A:** <What we deliberately chose NOT to do>
  - **Why Rejected:** Specific technical, UX, cost, scalability, or maintainability failure mode avoided.
- **Alternative B:** ...

### 5. Verification & How to Review / Test
- Exact CLI commands (`pytest`, `ruff`, `mypy`, `curl`, or local sandbox steps) the reviewer can run right now to verify Part X.
```

---

## 3. Target Repository Layout (Maintainable Monorepo)

Build cleanly toward this exact structure so any engineer can navigate immediately:

```text
outreach-agent-saas/
├── CHANGELOG.md                     # Living part-by-part build & ADR decision log
├── ARCHITECTURE.md                  # Maintained system overview & onboarding guide
├── knowledge.md                     # Product & architectural SSOT
├── docker-compose.yml               # Local Postgres (pgvector) + Redis + App + Worker
├── Makefile                         # lint, typecheck, test, migrate, run-api, run-worker
├── pyproject.toml                   # Python 3.12+, dependencies, ruff, mypy, pytest config
├── .env.example                     # Documented environment variables
├── backend/
│   ├── alembic/                     # Async database migrations
│   └── app/
│       ├── main.py                  # FastAPI entrypoint + lifespan hooks
│       ├── core/                    # Config (Pydantic Settings), logging, crypto, security
│       ├── domain/                  # Pure models: channels, memory, leads, email_types, threads
│       ├── db/                      # Async SQLAlchemy engine, ORM models, repositories
│       ├── memory/                  # LangGraph PostgresStore, LangMem profile/proof tools, link crawler
│       ├── agents/                  # LangGraph graphs: onboarding, memory router, HITL outreach drafter
│       ├── services/                # STT (Groq), PDF parser, startup discovery, contact waterfall,
│       │                            # anti-saturation, Gmail sender, warm-up limiter, 4-case watcher
│       ├── adapters/                # Channel-agnostic interface + Slack, Telegram, Sendblue adapters
│       ├── workers/                 # Debounce flusher, morning drop cron, follow-up scheduler, watcher
│       └── api/                     # FastAPI REST & webhook routers (OAuth, webhooks, billing, dashboard)
├── frontend/                        # Next.js / React Web App (Trust Front-Door, OAuth, Playbooks, Analytics)
└── tests/
    ├── unit/
    ├── integration/
    └── fixtures/
```

---

## 4. Part-by-Part Build Plan

Execute each part only when instructed by the user. Verify all tests, linters, and `CHANGELOG.md` updates before handing control back for review.

---

### PART 1: Project Foundation, Local Infrastructure & Documentation Scaffolding
**Objective:** Establish a zero-friction, team-ready development environment and CI-quality guardrails.
- **Deliverables:**
  - Repository skeleton matching Section 3.
  - `pyproject.toml` with FastAPI, LangGraph, LangMem, SQLAlchemy 2.0, `psycopg[binary,pool]`, `pgvector`, Redis async, Pydantic v2, `httpx`, `cryptography`, `ruff`, `mypy`, `pytest`, `pytest-asyncio`.
  - `docker-compose.yml` running `pgvector/pgvector:pg16` and `redis:7-alpine` with healthchecks.
  - `backend/app/core/config.py` (strict Pydantic `BaseSettings`), structured JSON logging (`structlog`), Fernet token encryption utility, and FastAPI `/health` + `/ready` endpoints verifying DB & Redis connectivity.
  - `Makefile`, `.env.example`, initial `ARCHITECTURE.md`, and initialized `CHANGELOG.md`.
- **Key Decisions to Document in `CHANGELOG.md`:** Why Hexagonal Architecture vs. flat FastAPI scripts; why PostgreSQL + `pgvector` unified store vs. separate Qdrant/Pinecone + Postgres; why `structlog` + `Makefile` from Day 1.

---

### PART 2: Multi-Tenant Database Schema & 3-Layer Memory Foundation
**Objective:** Build the relational + vector persistence layer supporting multi-tenancy, dual workspace modes, shared startup enrichment, and LangGraph durable checkpoints.
- **Deliverables:**
  - Alembic async setup + initial migration creating:
    - `users`, `workspaces` (`mode`: `JOB_HUNT` | `PRODUCT_MARKETING`, timezone, daily cap, warmup status)
    - `oauth_credentials` (encrypted Gmail & Calendar tokens)
    - `user_rules` (categorized slot upsert table: `tone`, `length`, `exclusions`, `cta_style`, `sign_off`, `attach_resume_pdf`)
    - `email_types` (reusable JSON playbook definitions)
    - `shared_startups` & `shared_contacts` (global enriched cache with `domain`, `funding_summary`, `employee_band`, `contact_email`, `email_source`, `verification_status`, `is_bounced`)
    - `leads` (tenant-to-startup match with `match_reason`, `status`: `RETRYING_CONTACT` | `DRAFT_READY` | `SENT` | `SKIPPED` | `BOUNCED`, `retry_until`)
    - `email_threads` & `sent_emails` (Layer 3 Application Ledger with `gmail_thread_id`, RFC 2822 `last_message_id_header`, `proof_points_used[]`, `followup_step`, `next_followup_at`, `status`, optional `pgvector` summary embedding)
    - `founder_saturation_log` (enforcing max 2–3 matches per founder per 14 days)
  - Strict Pydantic `UserProfileSchema` (Layer 1) and `ProofCardSchema` (Layer 2).
  - Async repository layer + LangGraph `AsyncPostgresSaver` & `AsyncPostgresStore` lifecycle manager.
  - Integration tests verifying tenant isolation and slot-overwrite behavior.
- **Key Decisions to Document in `CHANGELOG.md`:** Why 3 distinct memory layers vs. single RAG vector store; why shared startup enrichment cache vs. per-tenant scraping; why strict relational ledger for Layer 3.

---

### PART 3: Channel-Agnostic Messaging Layer, Redis 4s Debouncer & Voice/PDF Intake
**Objective:** Create a clean transport abstraction so any chat channel plugs into the exact same brain, with human-like multi-message batching and voice-first intake.
- **Deliverables:**
  - `NormalizedInboundEvent` and `OutboundCard` (with action buttons, highlighted spans, metadata) domain contracts + abstract `ChannelAdapter` base class.
  - **Redis 4-Second Sliding Debounce Buffer:** On inbound event, parse attachments (Groq `whisper-large-v3-turbo` for raw audio/voice notes, `pypdf`/`pymupdf` for PDFs), push into Redis list `inbox:{tenant_id}:{chat_id}`, and debounce execution by 4 seconds so multi-message bursts merge into one coherent turn.
  - Instant `"first look"` acknowledgment hook (`reading it now 👀`) triggered immediately on first message of a burst.
  - Two production-ready adapters wired to FastAPI webhooks with signature verification:
    1. **Slack Adapter** (OAuth 2.0 multi-workspace install, Events API, Interactive Block Kit draft cards & buttons).
    2. **Telegram Adapter** (Webhook, inline keyboards, HTML highlight rendering, in-place message editing, native `.ogg` voice download).
  - Unit & integration tests mocking inbound bursts, voice transcription, and outbound card rendering.
- **Key Decisions to Document in `CHANGELOG.md`:** Why Redis sliding debounce vs. answering every webhook immediately; why Groq Whisper Turbo direct `.ogg` vs. local FFmpeg/OpenAI Whisper; why abstract `ChannelAdapter` before adding iMessage/WhatsApp.

---

### PART 4: Multi-Source Link Collector & Proof-Point Knowledge Base (Layer 2)
**Objective:** Automatically turn scattered user links (GitHub, portfolio, product site, docs, changelog, LinkedIn/blog) into structured, searchable atomic Proof Cards.
- **Deliverables:**
  - Pluggable crawler router:
    - GitHub URLs → GitHub REST API extractor (pinned repos, READMEs, languages, releases).
    - Standard web pages → Jina Reader (`r.jina.ai`) primary fast extractor.
    - JS-heavy / multi-page fallback → Firecrawl / self-hosted Crawl4AI interface.
    - LinkedIn / press → Exa Contents extractor.
  - LLM structured Proof-Card distiller outputting validated `ProofCardSchema` records (`proof_id`, `source_url`, `category`, `headline`, `concrete_details`, `tags`, `last_crawled_at`).
  - Upsert pipeline into LangGraph `PostgresStore` namespace `("users", user_id, "proof_points")` keyed by deterministic `proof_id` / `source_url` to prevent duplicates.
  - Weekly background re-crawl worker keeping user links fresh automatically.
  - Tests with mocked HTML/GitHub payloads verifying deduplication and atomic extraction.
- **Key Decisions to Document in `CHANGELOG.md`:** Why atomic Proof Cards vs. chunking raw scraped Markdown; why GitHub API + Jina Reader + Firecrawl cascade vs. single scraper; why upsert-by-source-URL.

---

### PART 5: Onboarding, Rules-That-Replace & Conversational Memory Agent
**Objective:** Build the core conversational LangGraph agent that onboards users via voice/text, answers operational & semantic questions about past applications, and updates profile/rules cleanly.
- **Deliverables:**
  - The 4 secure agent tools (with `user_id` & `workspace_id` injected strictly via `RunnableConfig`):
    1. `query_applications` (deterministic SQL filters + optional `pgvector` topic search over Layer 3).
    2. `ingest_user_link` (triggers Part 4 pipeline asynchronously/synchronously and saves Proof Cards).
    3. `update_profile_tool` (LangMem Profile Pattern overwriting Layer 1 fields + `user_rules` slot upserts).
    4. `search_memory_tool` (semantic recall over Layer 2 Proof Cards so users can inspect/prune knowledge).
  - Onboarding completeness checker that identifies missing profile fields (roles/ICP, links, resume, location/exclusions, sign-off) and asks concise, conversational 1–3 line follow-ups.
  - Mandatory 1-line confirmation echoes on destructive profile/rule overwrites.
  - Comprehensive tests proving: (a) rule replacement without prompt bloat, (b) exact historical application recall, and (c) cross-tenant isolation security.
- **Key Decisions to Document in `CHANGELOG.md`:** Why LangMem Profile Pattern (`enable_updates=True`, `enable_inserts=False`) vs. append-only memory; why injecting `user_id` via `RunnableConfig` vs. LLM tool params.

---

### PART 6: Shared Startup Discovery Pipeline, Contact Waterfall & Anti-Saturation Engine
**Objective:** Discover high-signal startups using user links, resolve verified contacts with source transparency, and protect global Gmail deliverability.
- **Deliverables:**
  - **Dual-Mode Synthesized Query Generator:** Reads Layer 1 Profile + Layer 2 Proof Cards to generate 3–5 narrow search queries tailored to either `JOB_HUNT` or `PRODUCT_MARKETING` mode.
  - **Discovery Connectors:** Exa Search / Exa Monitors webhook receiver + pluggable YC / Product Hunt / funding feed ingestors populating `shared_startups`.
  - **Company-Size Role Router:** Maps target employee band (`1–30` → Founder/CTO; `30–200` → Hiring Manager/Head of Growth; `200+` → Team Lead/Champion).
  - **Verified-Only Contact Waterfall:** Pluggable enrichment chain (Bytemine/Prospeo/Apollo/Hunter + career-page scraper for `company_email` fallback) enforcing mandatory email verification and storing `email_source` URL. Missing contacts enter 7-day `RETRYING_CONTACT` queue.
  - **Per-Founder Saturation Cap & Cosine Ranker:** Ranks shared startups against user Proof-Card embeddings while enforcing max 2–3 matched users per founder per 14 days.
  - Morning Drop cron worker respecting user timezone and `daily_cap`.
- **Key Decisions to Document in `CHANGELOG.md`:** Why link-driven synthesized queries vs. keyword job-title search; why verified-only contacts + 7-day retry vs. guessing `first@domain`; why per-founder saturation cap is a core deliverability moat.

---

### PART 7: Zero-Slop Email Drafter, Auto-Highlighter & LangGraph HITL Approval Loop
**Objective:** Draft highly personalized emails using custom playbooks and pause durably for 5-second mobile/Slack approval or voice/text edits.
- **Deliverables:**
  - **Problem-First Micro-Audit Hook Generator:** Fetches target startup's homepage/changelog/GitHub to extract one concrete, verifiable opening observation.
  - **Typed Playbook Drafter:** Checks Layer 3 Ledger (no duplicate outreach), retrieves top 2 Layer 2 Proof Cards + exact supporting URL, applies Layer 1 `writing_rules` + active `email_type`, and outputs strict JSON: `{subject, plain_body, highlighted_phrases[], proof_ids_used[]}`.
  - **Programmatic Sign-Off & Channel Preview Renderer:** Appends saved `sign_off` deterministically in Python; highlights `highlighted_phrases` in Slack/Telegram cards while preserving clean stripped `plain_body` for Gmail.
  - **LangGraph HITL Graph (No `while True` around `interrupt()`):**
    - Nodes: `draft_node` → `review_interrupt_node` → `classify_feedback_node` → conditional routing to `apply_one_off_edit_node`, `update_global_rule_node`, `switch_email_type_node`, `dispatch_send_node`, or `skip_lead_node`.
    - Durable resume via `Command(resume=decision)` keyed by `thread_id = f"lead_{lead_id}"`.
  - Tests verifying checkpoint pause/resume across simulated process restarts, rule vs. one-off edit routing, and zero HTML leakage into `plain_body`.
- **Key Decisions to Document in `CHANGELOG.md`:** Why graph-edge edit loops vs. `while True` around `interrupt()`; why programmatic sign-off injection vs. prompting LLM to sign; why model-tier routing (budget router + strong drafter).

---

### PART 8: Gmail OAuth2, Warm-Up Dispatcher & 3 / 4 / 5-Day Follow-Up Engine
**Objective:** Send approved emails safely from the user's real Gmail with warm-up protection, optional PDF attachment, and just-in-time in-thread follow-ups.
- **Deliverables:**
  - Gmail OAuth2 authorization/callback flow storing encrypted tokens per user (requesting minimal required scopes, ready for CASA Tier 2 review).
  - **Warm-Up Rate Limiter & Jittered Queue:** Enforces Day 1–3 (3/day), Day 4–7 (7/day), Week 2+ (plan cap) limits and randomizes send delays by 4–12 minutes.
  - **RFC 2822 Compliant Gmail Sender:** Sends `plain_body` (+ optional attached resume PDF), records `gmail_thread_id` and `Message-ID` header in Layer 3 Ledger.
  - **Just-in-Time 3 / 4 / 5-Day Follow-Up Worker:** Triggers at Day +3, +7, and +12 only if thread is still `ACTIVE`. Pulls full thread history + **unused** Layer 2 Proof Cards (`proof_id NOT IN proof_points_used[]`), generates a concise 2–3 line follow-up with fresh proof, replies in-thread (`threadId`, `Subject: Re:`, `In-Reply-To`, `References`), and optionally routes through HITL approval or auto-send based on user setting.
  - Integration tests with mocked Gmail API verifying MIME headers, threading, jitter scheduling, and proof-point rotation.
- **Key Decisions to Document in `CHANGELOG.md`:** Why just-in-time follow-ups with fresh proof vs. pre-generating Day 0 sequences; why RFC 2822 `In-Reply-To`/`References` headers; why warm-up ramps & send jitter.

---

### PART 9: The 4-Case Gmail Inbox Watcher, Reply Prep Briefs & Social Fallback
**Objective:** Close the post-send loop automatically so the agent reacts intelligently to every real-world inbox event.
- **Deliverables:**
  - Background polling worker (`history.list` / `threads.get` every 5–10 min) inspecting `ACTIVE` threads for messages newer than `last_checked_msg_id`.
  - **4-Case Classifier & Handlers:**
    1. `FOUNDER_REPLY` → mark `REPLIED`, cancel follow-ups, generate **60-Second Reply Prep Brief** (company/founder summary + 3 likely questions + 2 reply drafts pre-filled with free Google Calendar slots), push instant chat alert.
    2. `USER_MANUAL_REPLY` → detect user's own Gmail address not in `sent_emails`, mark `USER_HANDLING`, cancel automated follow-ups immediately.
    3. `OOO_PAUSED` → detect auto-reply headers + LLM return-date extraction, reschedule `next_followup_at = return_date + 1 day`.
    4. `BOUNCED` → detect `mailer-daemon`/DSN, globally flag email invalid in `shared_contacts`, trigger co-founder/secondary contact lookup, draft replacement approval card.
  - **Manual-Send Social Fallback:** If no reply after Follow-Up #1, push a 2-line LinkedIn/X DM card with direct profile URL for safe 1-tap human send.
  - Exhaustive unit tests covering all 4 inbox cases, OOO date parsing edge cases, and bounce recovery.
- **Key Decisions to Document in `CHANGELOG.md`:** Why manual takeover detection is critical for UX trust; why manual-send social DM cards vs. automated LinkedIn scraping/browser bots; why polling `history.list` vs. complex Gmail Pub/Sub watch renewals in v1.

---

### PART 10: Web App Trust Front-Door, Sendblue (iMessage/RCS) Adapter, Billing (MoR) & Production Hardening
**Objective:** Package the engine into a sellable global US/EU SaaS with Western buyer trust, native US texting, global tax/billing, and Google CASA readiness.
- **Deliverables:**
  - **Next.js / React Web App (`frontend/`):**
    - Clean auth & onboarding flow: Gmail OAuth connect, resume/link upload, workspace mode switcher (Job Hunt / Product Marketing), custom `email_types` playbook editor, live Application Ledger & reply analytics dashboard, and **"Pick Your Daily Copilot Channel"** selector.
  - **Sendblue Adapter (iMessage / RCS / SMS):**
    - Inbound-first `Sendblue Verify` onboarding flow (user texts 6-char verification code to dedicated number to link account), webhook handler (`service`: `iMessage`/`RCS`/`SMS`, audio `media_url`), and outbound card formatter.
  - **Merchant of Record Billing Integration:** Dodo Payments / Paddle webhook handler managing `FREE`, `WEEKLY_SPRINT`, `JOB_PRO`, and `GROWTH` entitlements + daily send quota enforcement.
  - **Production & Google CASA Tier 2 Hardening:** Security headers, rate limiting, webhook HMAC verification, OWASP ZAP baseline script, `CONTRIBUTING.md`, and final `ARCHITECTURE.md` update.
- **Key Decisions to Document in `CHANGELOG.md`:** Why Web App front-door + channel selector for US/EU trust; why Sendblue ($100/mo inbound-first) before SimplyRCS ($1k+ upfront); why Merchant of Record (Dodo/Paddle) vs. raw Stripe for global VAT/sales tax.

---

## 5. Copy-Paste Control Prompts for the Human Reviewer

Use these short commands in Antigravity to drive the build step-by-step:

- **Start Part 1:**
  > `Read knowledge.md and skill.md. Execute PART 1 only. Follow the mandatory 4-section briefing (What We Are Building, Behind the Scenes, HLD, LLD), create CHANGELOG.md with full "Why This Way" and "Why NOT the Other Way" entries, run tests/linters, and STOP for my review.`
- **Approve & Advance:**
  > `Part X looks good. Proceed to PART <X+1> following all rules in skill.md, including the 4-section briefing, tests, and appending to CHANGELOG.md. STOP after completing PART <X+1>.`
- **Request a Change Before Advancing:**
  > `Pause before moving on. In Part X, modify <specific requirement>, update the tests, and update the Part X entry in CHANGELOG.md explaining why we changed this decision.`
- **Architecture Audit (Anytime):**
  > `Review ARCHITECTURE.md and CHANGELOG.md against the current codebase to ensure a brand-new engineer could clone, understand, and run every part built so far with zero tribal knowledge.`