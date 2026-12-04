# Architecture Overview: Autonomous Voice-First Outreach Agent SaaS (`job/` and `gtm/`)

> **Single Source of Truth:** [`outreach_agent_saas_knowledge_base.md`](./outreach_agent_saas_knowledge_base.md)
> **Build Playbook:** [`antigravity_build_skill_part_by_part_master_prompt.md`](./antigravity_build_skill_part_by_part_master_prompt.md)
> **Decision & Progress Log:** [`CHANGELOG.md`](./CHANGELOG.md)

---

## 1. System Vision & Architectural Principles

This repository hosts two completely separate, independently buildable SaaS projects derived from the same hexagonal outreach architecture:

- **`job/` (Job Outreach Copilot):** `PRODUCT_LINE=job_seeker`, API `:8000`, Next.js UI `:3000`, Postgres `:5432`, Redis `:6379`. Discovers freshly funded/hiring startups, enforces candidate seniority/experience/location guardrails, attaches tailored 1-page PDF resumes, and drafts personalized founder cold emails from the user's real Gmail.
- **`gtm/` (GTM & Product Marketing Outreach Copilot):** `PRODUCT_LINE=product_marketer`, API `:8001`, Next.js UI `:3001`, Postgres `:5433`, Redis `:6380`. Monitors launch/funding/intent triggers and drafts personalized B2B sales, partnership, beta-user, or creator-collab outreach with A/B playbook analytics.

### Core Engineering Invariants
1. **Complete Project Isolation (`job/` vs. `gtm/`):** Each top-level project owns its own `backend/`, `frontend/`, `tests/`, `scripts/`, `pyproject.toml`, `uv.lock`, `alembic.ini`, `Dockerfile`, `docker-compose.yml`, `Makefile`, and `.env.example`, with zero cross-project imports.
2. **Hexagonal / Clean Architecture (inside both `job/` and `gtm/`):**
   - `backend/app/domain/`: Pure business models, invariants, and state machines (zero framework or SDK imports).
   - `backend/app/agents/` & `backend/app/memory/`: Application orchestration (LangGraph workflows, LangMem 3-layer memory, crawlers).
   - `backend/app/db/` & `backend/app/services/`: Infrastructure adapters (PostgreSQL + `pgvector`, Redis, Gmail API, Groq STT, Exa/Jina/Firecrawl).
   - `backend/app/adapters/` & `backend/app/api/`: Inbound/outbound transport (FastAPI, Slack, Telegram, Sendblue, WhatsApp, SimplyRCS, billing webhooks, admin API).
3. **Channel-Agnostic Brain:** LangGraph workflows and memory tools never import Slack, Telegram, Sendblue, WhatsApp, or SimplyRCS SDKs directly.
4. **Tenant Isolation by Construction:** Every DB query and LangGraph store namespace is scoped by `user_id` / `workspace_id`, injected strictly from authenticated context (`RequestContext` / `RunnableConfig`), never from LLM tool arguments.
5. **Encrypted Credentials at Rest:** OAuth refresh tokens and Admin TOTP secrets are encrypted via `TokenCipher` (`MultiFernet`) supporting zero-downtime key rotation.

---

## 2. Repository Structure

```text
applier/
├── CHANGELOG.md                                # Living part-by-part build & ADR decision log
├── ARCHITECTURE.md                             # Maintained system overview & onboarding guide
├── CONTRIBUTING.md                             # Contributor & security onboarding guide
├── Makefile                                    # Top-level orchestrator delegating to job/ and gtm/
├── job/                                        # Standalone Job Outreach Copilot project
│   ├── alembic.ini
│   ├── docker-compose.yml                      # Postgres (5432), Redis (6379), API (8000), Workers, UI (3000)
│   ├── Dockerfile
│   ├── Makefile
│   ├── pyproject.toml
│   ├── uv.lock
│   ├── .env.example
│   ├── backend/                                # Alembic migrations + app/ (job_seeker)
│   ├── frontend/                               # Next.js 15 / React 19 UI (port 3000)
│   ├── scripts/                                # CASA security check & ZAP baseline
│   └── tests/                                  # Standalone unit + integration suite
└── gtm/                                        # Standalone GTM Outreach Copilot project
    ├── alembic.ini
    ├── docker-compose.yml                      # Postgres (5433), Redis (6380), API (8001), Workers, UI (3001)
    ├── Dockerfile
    ├── Makefile
    ├── pyproject.toml
    ├── uv.lock
    ├── .env.example
    ├── backend/                                # Alembic migrations + app/ (product_marketer)
    ├── frontend/                               # Next.js 15 / React 19 UI (port 3001)
    ├── scripts/                                # CASA security check & ZAP baseline
    └── tests/                                  # Standalone unit + integration suite
```

---

## 3. High-Level System Topology (Parts 1–10)

```mermaid
flowchart LR
    WebApp["Next.js Trust Front-Door (job/frontend & gtm/frontend)"] -->|"Signed Session / Bearer + HttpOnly Cookie"| API["FastAPI App + Security Headers + Rate Limiter"]
    Slack["Slack (Events / Block Kit / OAuth2)"] -->|"HMAC-SHA256"| API
    Telegram["Telegram (Updates / Inline Keyboards)"] -->|"Secret Token"| API
    Sendblue["Sendblue (iMessage / RCS / SMS + Verify)"] -->|"HMAC-SHA256 / Secret"| API
    MoR["Dodo Payments / Paddle (MoR Billing)"] -->|"Standard Webhooks / Paddle-Signature"| API
    GoogleOAuth["Google OAuth2 (/api/v1/oauth/google/*)"] -->|"Encrypted Tokens"| API
    ExaMon["Exa Monitors Webhook"] -->|"X-Exa-Signature HMAC"| API
    API -->|"Sync PlanTier & Daily Quotas"| Billing["BillingService (FREE / WEEKLY_SPRINT / JOB_PRO / GROWTH)"]
    API -->|"Verify & Resolve Tenant"| Identity["ChannelIdentityStore (Encrypted Bot Tokens + Verify Codes)"]
    API -->|"BUTTON_ACTION (Immediate)"| Intake["MessageIntakeService"]
    API -->|"MESSAGE Burst"| Intake
    API -->|"Ingest Startups"| Discovery["SharedDiscoveryService"]
    Intake -->|"First message ack"| Adapters["AdapterRegistry (Slack / Telegram / Sendblue)"]
    Intake -->|"HITL Button Resume"| Bridge["OutreachHITLChannelBridge"]
    Intake -->|"Audio (.ogg / .m4a / .caf)"| STT["Groq Whisper Turbo"]
    Intake -->|"PDF + Resume Bytes"| PDF["pypdf Extractor + TenantMemoryStore"]
    Intake -->|"RPUSH + 4s Sliding ZSET"| Redis[("Redis 7 Alpine")]
    Worker["DebounceWorker (--mode debounce)"] -->|"WATCH/MULTI Pop MergedTurn"| Redis
    Worker -->|"MergedTurn"| Bridge
    Bridge -->|"General Chat"| Agent["ConversationalMemoryAgent (LangGraph)"]
    Bridge -->|"Command(resume=decision)"| HITL["OutreachHITLService (thread_id=lead_{id})"]
    HITL -->|"Micro-Audit + Top-2 Proofs + Playbook"| Drafter["ZeroSlopDrafterService"]
    HITL -->|"ApprovedSendPayload"| SendQueue["JitteredSendQueueService (4-12m ZSET + Warmup)"]
    SendQueue -->|"ZSET + Quota Reservations"| Redis
    SendWorker["SendQueueWorker (--mode send-queue)"] -->|"Claim Due Jobs"| SendQueue
    SendWorker -->|"RFC 2822 MIME + PDF"| Gmail["Gmail API v1 (messages.send)"]
    SendWorker -->|"EmailThread + SentEmail"| Repos
    FollowUpWorker["FollowUpWorker (--mode followup)"] -->|"Day +3/+7/+12 ACTIVE Threads"| FollowUp["FollowUpEngineService (Unused Proofs)"]
    FollowUp -->|"followup_auto_send=True"| SendQueue
    FollowUp -->|"followup_auto_send=False (HITL)"| Adapters
    InboxWatcherWorker["InboxWatcherWorker (--mode inbox-watcher)"] -->|"history.list + threads.get"| InboxWatcher["GmailInboxWatcherService"]
    InboxWatcher -->|"FOUNDER_REPLY -> Prep Brief + Calendar"| ReplyPrep["ReplyPrepService + GoogleCalendarService"]
    ReplyPrep -->|"Instant Brief + 2 Reply Drafts"| Adapters
    InboxWatcher -->|"USER_MANUAL_REPLY / OOO_PAUSED"| SendQueue
    InboxWatcher -->|"BOUNCED -> Global Invalidate + Co-Founder"| Waterfall
    InboxWatcher -->|"Day +5 Unreplied -> 2-Line DM Card"| Adapters
    Drafter -->|"Homepage / Changelog / Repo"| Crawler
    Drafter -->|"Layer 1/2/3"| Repos
    HITL -->|"OutboundCard (Plain Body + Highlights)"| Adapters
    Agent -->|"query_applications"| Repos["db/repositories.py (Tenant-Scoped Async Repos)"]
    Agent -->|"ingest_user_link"| Pipeline["LinkIngestionPipeline"]
    Agent -->|"update_profile_tool / search_memory_tool"| Memory["memory/ (TenantMemoryStore, LangGraphPersistenceManager)"]
    Agent -->|"OutboundCard"| Adapters
    Recrawl["WeeklyRecrawlWorker (--mode recrawl)"] -->|"Stale >7d Links"| Pipeline
    Pipeline -->|"GitHub / Jina / Firecrawl / Crawl4AI / Exa"| Crawler["CrawlerRouter"]
    Crawler -->|"ExtractedDocument"| Distiller["LLMProofCardDistiller"]
    Distiller -->|"Atomic ProofCardSchema"| Memory
    MorningDrop["MorningDropWorker (--mode morning-drop)"] -->|"TZ Window + Redis Idempotency"| Matcher["StartupMatchingService"]
    Matcher -->|"Layer 1 + Layer 2"| QueryGen["SynthesizedQueryGenerator"]
    QueryGen -->|"3-5 Narrow Queries"| Discovery
    Feeds["YC / Product Hunt / Funding Feeds"] --> Discovery
    Discovery -->|"summary_embedding + upsert"| Repos
    Matcher -->|"1-30 / 31-200 / 200+ Role Router"| Waterfall["ContactWaterfallService"]
    Waterfall -->|"Bytemine/Prospeo/Apollo/Hunter + Career Page + Verifier"| Repos
    Matcher -->|"14-Day Saturation Cap + 7-Day Retry + Cosine Rank"| Repos
    API --> Memory
    API --> Repos
    Memory -->|"AsyncPostgresSaver + AsyncPostgresStore"| PG[("PostgreSQL 16 + pgvector")]
    Repos -->|"SQLAlchemy 2.0 Async + Alembic"| PG
```

### 3.1 Three-Layer Memory Model (Part 2)
- **Layer 1 (Canonical Profile & Rules):** `UserProfileSchema` in `LangGraph` `AsyncPostgresStore` namespace `("users", user_id, "workspaces", workspace_id, "profile")` + `user_rules` SQL table (`UNIQUE(workspace_id, category)` for overwrite-in-place semantics).
- **Layer 2 (Proof-Point KB):** Atomic `ProofCardSchema` records in `AsyncPostgresStore` namespace `("users", user_id, "proof_points")` keyed by deterministic `proof_id`.
- **Layer 3 (Application & Outreach Ledger):** Strict relational tables (`leads`, `email_threads`, `sent_emails`) plus `shared_startups`, `shared_contacts`, and `founder_saturation_log` (14-day anti-spam cap).

### 3.2 Channel-Agnostic Messaging & 4s Debounce Layer (Part 3)
- **Domain Contracts (`domain/channels.py`):** `NormalizedInboundEvent`, `OutboundCard` (keeping `body` plain text while adapters render `highlighted_phrases` natively), and `MergedTurn`.
- **Adapters (`adapters/`):** `ChannelAdapter` ABC + `AdapterRegistry` with `SlackAdapter` (OAuth 2.0 multi-workspace install, Events API, Block Kit) and `TelegramAdapter` (HTML highlights, inline keyboards, in-place edits, native `.ogg` download).
- **4-Second Sliding Debouncer (`services/debouncer.py` & `workers/debounce_worker.py`):** Buffers `MESSAGE` bursts in `inbox:{tenant_id}:{chat_id}`, triggers `"reading it now 👀"` once on burst start, transcribes voice via Groq `whisper-large-v3-turbo` and PDFs via `pypdf`, and flushes quiet chats via `WATCH`/`MULTI`/`EXEC`.

### 3.3 Multi-Source Link Collector & Proof-Point KB (Part 4)
- **Domain Contracts (`domain/crawler.py`):** SSRF-guarded `normalize_source_url()`, `classify_source_url()`, `parse_github_url()`, `ExtractedDocument`, `DistilledProofBatch`, `LinkIngestionResult`, and `RecrawlSummary`.
- **Pluggable Crawler Router (`memory/crawlers.py`):** `GitHubAPIExtractor` (GraphQL pinned repos + REST `/repos`, `/languages`, `/readme`, `/releases`), `JinaReaderExtractor` primary web extractor with thin/JS-wall detection cascading into `FirecrawlExtractor` (`/v1/scrape` + `/v1/map`) and self-hosted `Crawl4AIExtractor`, plus `ExaContentsExtractor` for LinkedIn/press.
- **Structured Distiller & Upsert (`memory/distiller.py`, `memory/pipeline.py`, `memory/store.py`):** `LLMProofCardDistiller` extracts validated atomic `ProofCardSchema` records, and `TenantMemoryStore.replace_proof_cards_for_source()` upserts by deterministic `proof_id` while pruning stale cards for the same `source_url`.
- **Weekly Re-Crawl Worker (`workers/recrawl_worker.py`):** `WeeklyRecrawlWorker` (`python -m app.workers --mode recrawl`) scans active tenant workspaces every 7 days across Layer 1 `active_links` and Layer 2 cards with distributed Redis locks.

### 3.4 Onboarding, Rules-That-Replace & Conversational Memory Agent (Part 5)
- **Domain Contracts (`domain/agent.py`):** `OnboardingField`, `OnboardingAssessment`, `assess_onboarding_completeness()` (dual-mode 5-field completeness check producing concise 1–3 line follow-ups), `ProfilePatch`, `RuleUpdateEcho`, `format_overwrite_confirmation()`, `ApplicationRecordSummary`, and `AgentTurnResult`.
- **Strict Tenant Runtime Context (`agents/context.py`):** `extract_tenant_context(config)` extracts and validates UUID `(user_id, workspace_id)` strictly from `RunnableConfig["configurable"]`, rejecting missing or spoofed contexts with `TenantAccessError`.
- **4 Secure Tools (`agents/tools.py`):** `query_applications` (Layer 3 SQL + optional `pgvector`/lexical topic search), `ingest_user_link` (Part 4 crawler/distiller + `active_links` sync), `update_profile_tool` (Layer 1 overwrite-in-place + `user_rules` slot upserts with 1-line confirmation echoes), and `search_memory_tool` (LangMem `create_search_memory_tool` over Layer 2 Proof Cards + `prune_proof_id` deletion).
- **LangMem Profile Sync & Graph (`agents/profile_manager.py`, `agents/conversational.py`):** `LangMemProfileSync` configures `langmem.create_memory_manager(..., schemas=[UserProfileSchema], enable_inserts=False, enable_updates=True)` while `ConversationalMemoryAgent` (`agent -> tools -> finalize` LangGraph `StateGraph`) guarantees 1-line confirmation echoes, compact canonical system prompts with zero stale-rule bloat, and seamless `DebounceWorker` wiring (`workers/__main__.py`).

### 3.5 Shared Startup Discovery, Contact Waterfall & Anti-Saturation Engine (Part 6)
- **Domain Contracts (`domain/discovery.py`):** SSRF-guarded `normalize_startup_domain()` & `normalize_startup_website()`, `infer_employee_band()`, `route_target_roles()` (`1-30` → Founder/CTO; `31-200` → Hiring Manager/Head of Growth; `200+` → Team Lead/Champion), `score_role_fit()`, `matches_hard_exclusions()`, `cosine_similarity()`, and timezone window helpers (`is_within_morning_drop_window()`, `local_day_start_utc()`).
- **Dual-Mode Synthesized Query Generator (`services/query_generator.py`):** `SynthesizedQueryGenerator` reads Layer 1 `UserProfileSchema` + Layer 2 `ProofCardSchema`s to synthesize 3–5 narrow startup discovery queries tailored to `JOB_HUNT` or `PRODUCT_MARKETING` (with deterministic fallback when LLM is unconfigured).
- **Shared Discovery Connectors & Exa Webhook (`services/discovery_connectors.py`, `api/webhooks/exa.py`):** `ExaSearchConnector`, `YCDirectoryIngestor`, `ProductHuntIngestor`, `FundingFeedIngestor`, and `POST /api/v1/webhooks/exa/monitors` (HMAC-SHA256 verified) populate `shared_startups` centrally via `SharedDiscoveryService` with `summary_embedding`.
- **Verified-Only Contact Waterfall (`services/contact_waterfall.py`):** `ContactWaterfallService` checks `shared_contacts` cache first, runs `BytemineProvider` → `ProspeoProvider` → `ApolloProvider` → `HunterProvider` → `CareerPageContactScraper` (`company_email` fallback), enforces non-bounced `VERIFIED` status + mandatory `email_source` URL via `EmailVerifier`, and assigns 7-day `retry_until` for unresolved startups.
- **Anti-Saturation Matcher & Morning Drop Worker (`services/matching.py`, `workers/morning_drop_worker.py`):** `StartupMatchingService` ranks shared startups against user Layer 2 Proof-Card embeddings via cosine similarity, enforces the 14-day `founder_saturation_cap` (`FounderSaturationLog`, default max 3 users) with secondary co-founder routing, promotes/expires 7-day `RETRYING_CONTACT` leads, and runs via `MorningDropWorker` (`python -m app.workers --mode morning-drop` / `make run-morning-drop`) respecting user timezone and `daily_cap`.

### 3.6 Zero-Slop Email Drafter, Auto-Highlighter & LangGraph HITL Loop (Part 7)
- **Domain Contracts (`domain/drafting.py`):** `HITLDecisionKind`, `HITLActionId` (compact <=64-byte Telegram callback IDs), `DEFAULT_EMAIL_PLAYBOOKS`, `MicroAuditHook`, `DraftLLMOutput`, `GeneratedDraft`, `ClassifiedFeedback`, `ApprovedSendPayload`, `HITLReviewOutcome`, `sanitize_plain_body()`, `strip_trailing_signoff()`, `apply_programmatic_signoff()`, `filter_highlighted_phrases()`, `contains_slop_phrase()`, and `build_draft_preview_card()`.
- **Problem-First Micro-Audit & Typed Drafter (`services/micro_audit.py`, `services/drafter.py`, `db/repositories.py`):** `MicroAuditService` inspects startup homepages/changelogs/GitHub via `CrawlerRouter` using the budget `router_model`; `ZeroSlopDrafterService` checks Layer 3 Ledger (`has_existing_outreach()`) to block duplicates, retrieves top 2 Layer 2 Proof Cards + exact `source_url`, applies Layer 1 `writing_rules` + `EmailTypeRepository` playbooks using the strong `drafter_model`, strips accidental HTML/closing tags, and appends saved `sign_off` deterministically in Python.
- **Durable LangGraph HITL Graph & Channel Bridge (`agents/outreach_hitl.py`, `services/hitl_router.py`):** `build_outreach_hitl_graph()` models `draft_node → review_interrupt_node → classify_feedback_node` with explicit conditional edges to `apply_one_off_edit_node`, `update_global_rule_node`, `switch_email_type_node`, `toggle_resume_node`, `dispatch_send_node`, and `skip_lead_node` (zero `while True` around `interrupt()`), keyed by `thread_id = f"lead_{lead_id}"`. `OutreachHITLChannelBridge` connects `SlackAdapter`/`TelegramAdapter` button taps (`MessageIntakeService.set_action_handler`) and voice/text replies (`DebounceWorker`), editing draft cards in-place while keeping `plain_body` free of HTML tags.

### 3.7 Gmail OAuth2, Warm-Up Dispatcher & 3 / 4 / 5-Day Follow-Up Engine (Part 8)
- **Domain Contracts (`domain/email_dispatch.py`):** `PLAN_DAILY_SEND_CAPS`, `WarmupStatus`, `QueuedEmailJob`, `EnqueueSendOutcome`, `GmailSendResult`, `FollowUpLLMOutput`, `GeneratedFollowUp`, `FollowUpActionId` (`fup_send`, `fup_skip`), `compute_warmup_day()`, `compute_warmup_status()`, `compute_jittered_send_time()`, `compute_next_followup_at()`, `format_reply_subject()`, `build_references_header()`, `build_rfc2822_message()`, and `build_followup_preview_card()`.
- **Minimal-Scope Google OAuth2 & RFC 2822 Sender (`services/gmail_oauth.py`, `api/oauth_google.py`, `services/gmail_sender.py`):** `GET /api/v1/oauth/google/authorize`, `/callback`, and `POST /revoke` issue single-use Redis CSRF states (`GETDEL`), request minimal scopes (`gmail.send`, `gmail.readonly`) ready for CASA Tier 2 review, and store `TokenCipher`-encrypted tokens in `oauth_credentials`. `GmailAPIClient` auto-refreshes expired tokens, attaches optional workspace resume PDFs from `TenantMemoryStore` (`assets_namespace`), sends strict plain-text RFC 2822 MIME payloads, and reads back authoritative `Message-ID` headers.
- **Warm-Up Rate Limiter & Jittered Queue (`services/send_queue.py`, `workers/send_queue_worker.py`):** `WarmupRateLimiter` enforces Day 1–3 (`3/day`), Day 4–7 (`7/day`), and Week 2+ (`min(plan_cap, workspace.daily_cap)`, blocking `FREE` tier at `0/day`) across both sent and queued-today reservations in workspace local timezone. `JitteredSendQueueService` randomizes send timestamps by 4–12 minutes in Redis (`send_queue:due` ZSET + atomic `WATCH`/`MULTI`/`EXEC` claiming) and `SendQueueWorker` (`--mode send-queue` / `make run-send-queue`) dispatches due jobs while recording `EmailThread` + `SentEmail` and scheduling Day +3 / +7 / +12 follow-ups.
- **Just-in-Time 3 / 4 / 5-Day Follow-Up Engine (`services/followup_engine.py`, `workers/followup_worker.py`):** `FollowUpWorker` (`--mode followup` / `make run-followup`) scans `ACTIVE` threads due at Day +3, +7 (+4d), and +12 (+5d), pulls chronological `SentEmail` history and filters Layer 2 Proof Cards to unused proofs (`proof_id NOT IN proof_points_used[]`), generates a concise 2–3 line reply (`Subject: Re:`, `In-Reply-To`, `References`, programmatic `sign_off`), and routes through either `JitteredSendQueueService` (`followup_auto_send=True`) or Slack/Telegram HITL approval cards (`FollowUpApprovalHandler`).

### 3.8 4-Case Gmail Inbox Watcher, Reply Prep Briefs & Social Fallback (Part 9)
- **Domain Contracts (`domain/inbox_watcher.py`):** `InboxEventCase` (`FOUNDER_REPLY`, `USER_MANUAL_REPLY`, `OOO_PAUSED`, `BOUNCED`), `ReplySentiment`, `ReplyBriefActionId` (`rep_send_1`, `rep_send_2`), `InboxMessageSnapshot`, `InboxClassificationResult`, `CalendarSlot`, `ReplyPrepBrief`, `SocialFallbackDM`, `InboxWatcherRunSummary`, `is_bounce_message()`, `is_ooo_auto_reply()`, `extract_ooo_return_date()` (ISO, numeric US/EU, month-name, date ranges, relative durations/weekdays, and Dec→Jan year rollover), `classify_inbox_message_deterministic()`, `compute_free_calendar_slots()`, `build_reply_prep_card()`, and `build_social_fallback_card()`.
- **Gmail Polling, Google Calendar & Reply Prep (`services/gmail_sender.py`, `services/calendar_service.py`, `services/reply_prep.py`):** `GmailAPIClient` adds `get_profile()`, `list_history()` (with HTTP 404 expired-`historyId` recovery), `get_thread(fmt="full")`, and `parse_gmail_message()` (decoding nested MIME + `message/delivery-status` DSN parts). `GoogleCalendarService` queries `calendar/v3/freeBusy` when authorized (falling back cleanly to suggested business-hour slots when Calendar scope is absent). `ReplyPrepService` builds 60-second Reply Prep Briefs (company/funding summary, founder context, 3 likely questions, and 2 one-tap reply drafts wired through `ReplyBriefActionHandler` in `OutreachHITLChannelBridge`) plus 2-line LinkedIn/X DM cards.
- **4-Case State Machine & Social Fallback Worker (`services/inbox_watcher.py`, `workers/inbox_watcher_worker.py`):** `GmailInboxWatcherService` (`--mode inbox-watcher` / `make run-inbox-watcher`) monitors `ACTIVE` and `OOO_PAUSED` threads: (1) `FOUNDER_REPLY` marks `REPLIED`, cancels queued follow-ups in Redis & SQL, and pushes the instant Reply Prep Brief; (2) `USER_MANUAL_REPLY` detects the user's own Gmail address outside `sent_emails`, marks `USER_HANDLING`, and cancels follow-ups; (3) `OOO_PAUSED` extracts the return date, pauses until `return_date + 1 day`, and auto-resumes when due; (4) `BOUNCED` globally flags `shared_contacts.is_bounced=True`, resolves an unsaturated verified co-founder via `ContactWaterfallService`, and triggers a fresh HITL approval card. For `ACTIVE` threads unreplied after Follow-Up #1 + `social_fallback_delay_days`, pushes a 2-line LinkedIn/X DM card with a direct profile URL button (`url=...`) once per thread.

### 3.9 Web App Trust Front-Door, Sendblue (iMessage/RCS), MoR Billing & CASA Hardening (Part 10)
- **Domain Contracts (`domain/billing.py`, `domain/saas.py`):** `BillingProvider` (`dodo`, `paddle`), `SubscriptionStatus`, `PlanEntitlement`, `PLAN_ENTITLEMENTS` (`FREE` 0/day, `WEEKLY_SPRINT` 10/day, `JOB_PRO` 15/day, `GROWTH` 30/day), `BillingSubscriptionRecord`, `BillingWebhookEvent`, `CheckoutSessionResult`, `normalize_e164_phone()`, `generate_verification_code()`, `extract_verify_code()`, `SendblueVerifyChallenge`, `LedgerRowView`, and `DashboardAnalyticsSummary`.
- **Web App Trust Front-Door (`frontend/`, `services/web_auth.py`, `api/auth.py`, `api/dashboard.py`):** Signed HMAC-SHA256 session tokens (`Bearer` + `HttpOnly` cookie) with Redis OTP magic-link verification and token revocation (`POST /api/v1/auth/*`). Tenant-isolated `/api/v1/dashboard/*` endpoints power the Next.js 15 App (`frontend/`) for Gmail OAuth connect/revoke, `JOB_HUNT` / `PRODUCT_MARKETING` mode-adaptive UX & workspace switching, SSRF-guarded link ingestion, PDF resume upload, custom `email_types` playbook editing, live Layer 3 CRM Application Ledger & reply analytics (`GET /api/v1/dashboard/ledger/threads/{thread_id}` click-through sent-email thread viewer & `POST .../complete` sequence stop), and **"Pick Your Daily Copilot Channel"** selection.
- **Sendblue Adapter (`adapters/sendblue.py`, `api/webhooks/sendblue.py`):** Supports `iMessage`, `RCS`, and `SMS` with HMAC-SHA256 / `sb-signing-secret` webhook verification, inbound-first 6-character `Sendblue Verify` phone linking (`POST /api/v1/dashboard/channels/sendblue/verify-code`), SSRF-guarded audio/PDF `media_url` downloading into Groq Whisper Turbo + 4s debouncing, and clean plain-text card rendering (`POST /api/send-message`).
- **Merchant of Record Billing (`services/billing.py`, `api/webhooks/billing.py`):** `verify_dodo_webhook_signature()` (Standard Webhooks + `X-Dodo-Signature`), `verify_paddle_webhook_signature()` (`Paddle-Signature` `ts=...;h1=...`), Redis-backed idempotent webhook deduplication, checkout creation, and real-time PostgreSQL `User.plan_tier` + `Workspace.daily_cap` synchronization enforced by `WarmupRateLimiter`.
- **Production & Google CASA Tier 2 Hardening (`core/hardening.py`, `scripts/casa_security_check.py`, `scripts/casa_zap_baseline.sh`, `CONTRIBUTING.md`):** Adds OWASP security headers (`X-Content-Type-Options`, `X-Frame-Options`, `Content-Security-Policy`, `Referrer-Policy`, `Permissions-Policy`, `Strict-Transport-Security`, and `Cache-Control: no-store` on `/api/v1/auth/*` and `/api/v1/oauth/*`), Redis-backed fixed-window rate limiting (`429` + `Retry-After`, exempting `/health` & `/ready`), webhook `Content-Length` payload caps (`413`), and automated CASA preflight + OWASP ZAP baseline scripts.

---

## 4. Local Quickstart (Inside Either `job/` or `gtm/`)

1. **Enter the project you want to build or run (`job/` or `gtm/`):**
   ```bash
   cd job   # or: cd gtm
   ```
2. **Copy environment config:**
   ```bash
   cp .env.example .env
   cp frontend/.env.example frontend/.env.local
   ```
3. **Install dependencies (`uv` + `npm`):**
   ```bash
   uv sync --all-groups
   cd frontend && npm install && cd ..
   ```
4. **Start local PostgreSQL (`pgvector`) and Redis:**
   ```bash
   docker compose up -d postgres redis
   ```
5. **Apply database migrations:**
   ```bash
   uv run alembic upgrade head
   ```
6. **Run quality checks (backend + CASA preflight + frontend):**
   ```bash
   uv run ruff format --check backend tests scripts
   uv run ruff check backend tests scripts
   uv run mypy
   uv run pytest -v
   uv run python scripts/casa_security_check.py
   cd frontend && npm run typecheck && npm run lint && npm test && npm run build
   ```
7. **Boot the API server, Next.js Trust Front-Door & background workers:**
   - **Job (`job/`):** API on `:8000`, Frontend on `:3000`
   - **GTM (`gtm/`):** API on `:8001`, Frontend on `:3001`
   ```bash
   uv run uvicorn app.main:app --app-dir backend --reload --host 0.0.0.0 --port 8000  # 8001 in gtm/
   cd frontend && npm run dev
   uv run python -m app.workers --mode debounce
   uv run python -m app.workers --mode morning-drop
   uv run python -m app.workers --mode send-queue
   uv run python -m app.workers --mode followup
   uv run python -m app.workers --mode inbox-watcher
   uv run python -m app.workers --mode recrawl
   ```

---

## 5. Build Progress (Parts 1–12 + Admin Parts A1–A2 + Standalone Production Split)

- **Implemented (Parts 1–12):** Core foundation, PostgreSQL + `pgvector` schema & 3-layer memory, Slack & Telegram adapters with 4s Redis debouncer + Groq Whisper STT + `pypdf`, multi-source link crawler & Proof-Card distiller + weekly re-crawl, conversational LangGraph onboarding & Rules-That-Replace agent, dual-mode startup discovery + verified-only contact waterfall + 14-day anti-saturation + Morning Drop worker, zero-slop drafter + micro-audit + durable LangGraph HITL approval loop, minimal-scope Google OAuth2 + warm-up jittered Gmail dispatcher + Day +3/+7/+12 follow-up engine, 4-case Gmail inbox watcher + 60-second Reply Prep Briefs + Google Calendar free slots + manual-send Social Fallback DMs, Next.js Trust Front-Door, Sendblue (`iMessage`/`RCS`/`SMS`), WhatsApp Business Cloud API & Branded Carrier (`SimplyRCS`) Phase 3 adapters with inbound-first `Verify`, strict candidate seniority/experience/location matching guardrails + LLM Two-Sided Fit Check, dynamic per-startup 1-page tailored PDF resume attachments (`job/`), built-in Growth Loops (blurred public daily digest + 1-click unlock, referral deep links, anonymized Reply Receipt cards), Merchant of Record billing webhooks (Dodo Payments / Paddle), and Google CASA Tier 2 production hardening.
- **Implemented (Admin Control Plane Parts A1–A2):** Isolated `/admin-api/*` plane (`ADMIN_JWT_SECRET`, `ADMIN_ENCRYPTION_KEY`, `HttpOnly` cookie isolation, RBAC `SUPER_ADMIN` / `OPS` / `SUPPORT`, RFC 6238 TOTP), append-only `audit_logs` with DB immutability triggers (`20261202_0004`), `feature_flags`, tenant search + overrides (`tenant_quota_overrides`, `20261202_0005`), MoR billing webhook retry & live resync, `referral_ledger` fraud detection & bonus-day clawback, and 15-minute `READ_ONLY` safe impersonation middleware guards.
- **Implemented (Standalone `job/` & `gtm/` Separation + SaaS Production Hardening):** Complete split into independent `job/` (`:8000` / `:3000`, `job_seeker`) and `gtm/` (`:8001` / `:3001`, `product_marketer`) codebases with full `redis_key_prefix` isolation, non-editable production Dockerfiles, Compose security/logging/healthcheck hardening, matrix CI (`.github/workflows/ci.yml`), and multi-device responsive UI refinements across mobile, tablet, and desktop. (Admin Parts A3–A5 remain gated on user approval.)

### 3.10 Part 11 Persistence Gaps: Playbook Analytics Migration & SQL Billing Table (2026-11-29)
- **Alembic migration `20261129_0002`** (additive, `down_revision = "20261128_0001"`): adds `email_type_slug VARCHAR(64) NULL` + composite index on `email_threads`; adds `email_type_slug VARCHAR(64) NULL` on `sent_emails`; creates `billing_subscriptions` (PK `id UUID`, `user_id → users.id CASCADE`, unique `(user_id, provider)`, indexes on `(provider, customer_id)` and `(provider, subscription_id)`) and `billing_webhook_events` (PK `id UUID`, unique `(provider, event_id)`) tables with `created_at`/`updated_at` server defaults.
- **A/B Playbook Analytics End-to-End:** `OutreachHITLService` -> `JitteredSendQueueService` (`enqueue_approved_send()`, `dispatch_job()`) -> `SendQueueWorker` -> `ApplicationLedgerRepository.record_sent_email()` tag both `email_threads` and `sent_emails` with `email_type_slug` (with Day +3/+7/+12 follow-ups and bounce-recovery co-founder drafts preserving the thread's slug). `ApplicationLedgerRepository.get_dashboard_ledger_and_analytics()` groups `email_threads` by `email_type_slug` and computes per-slug `sent_count`, `reply_count`, and `reply_rate_pct` for `DashboardAnalyticsSummary.playbook_breakdown`, rendered in the Next.js Trust Front-Door (`LedgerAnalytics.tsx`, alongside per-row playbook badges).
- **SQL Billing Subscription Table & `main.py` Wiring:** `BillingSubscription` and `BillingWebhookEventLog` ORM models persist subscription state and idempotency audit logs durably in PostgreSQL via `BillingRepository` (with `begin_nested()` `IntegrityError` recovery on concurrent `upsert_subscription()` inserts and active-subscription prioritization across provider switches). `SqlRedisBillingStore` (`services/billing.py`) is wired in `wire_web_and_billing_services()` (`main.py`) as the SQL-primary durable store with Redis read-through caching (per-provider + primary keys): writes go to PostgreSQL first, then Redis indexes are populated; `BillingService.process_webhook()` scopes provider fallbacks per `(user_id, provider)`, protects active paid tiers from stale cancellations on superseded providers, and wraps subscription persistence inside the webhook release-on-failure guard.
- **Test coverage:** `tests/unit/test_alembic_migration.py` verifies migration head `20261129_0002` and metadata columns/tables; `tests/integration/test_part11_persistence.py` verifies `SqlRedisBillingStore` + FastAPI billing webhooks across full Redis wipes, provider switches + stale cancellations + `IntegrityError` upsert recovery + failure claim release, and full HITL -> `SendQueueWorker` -> `FollowUpEngineService` -> `/api/v1/dashboard/ledger` `playbook_breakdown` propagation; `frontend/tests/TrustDashboard.test.tsx` verifies Playbook A/B analytics and per-row slug UI rendering.

### 3.11 Part 12 Experience Guardrails, Tailored PDFs, Phase 3 Channels & Growth Loops (2026-11-30)
- **Strict Candidate Eligibility, Experience & Location Guardrails (`domain/discovery.py`, `services/matching.py`, `services/discovery_connectors.py`, `agents/`):**
  - Added `years_of_experience` (`float | None`) and `seniority_level` (`SeniorityLevel`: `intern` / `new_grad` / `early_career` / `mid` / `senior` / `staff_plus`) to `UserProfileSchema`, auto-inferred via `infer_candidate_experience_from_text()` during PDF resume uploads (`/api/v1/dashboard/onboarding/resume` & chat intake) and editable through conversational tools and `OnboardingView.tsx`.
  - Extended discovery ingestion & `SharedStartup` (`required_seniority`, `min_years_experience`, `target_roles`, `remote_ok`) using `parse_startup_hiring_requirements()`.
  - Added deterministic `evaluate_candidate_eligibility()` gating (`leads_skipped_eligibility`), configurable `matching_min_similarity_score` cutoff (`0.15` default from settings, `leads_skipped_low_fit`), and optional lightweight LLM Two-Sided Fit Check (`_check_two_sided_fit`) in `StartupMatchingService`.
- **Dynamic Per-Startup 1-Page Tailored PDF Resume (`services/resume_tailor.py`, `services/send_queue.py`, `api/dashboard.py`):**
  - Implemented `rank_proof_cards_for_startup()` and pure-Python Type1 PDF generator `render_single_page_resume_pdf()` inside `TailoredResumeService` (`resume_tailoring_enabled=True` in `JitteredSendQueueService.from_settings()`), dynamically prioritizing Proof Cards & skills matching the target startup's stack with clean fallback to the uploaded PDF. Added `GET /api/v1/dashboard/resume/tailor-preview`.
- **Phase 3 Channels: WhatsApp Cloud API & Branded Carrier SimplyRCS (`adapters/whatsapp.py`, `adapters/rcs.py`, `api/webhooks/whatsapp.py`, `api/webhooks/rcs.py`, `frontend/src/components/ChannelSelector.tsx`):**
  - Added `WhatsAppAdapter` (strictly scoped to structured task notifications, approval templates, voice/PDF intake, and button replies per Meta Jan 2026 policy; GET subscription handshake + `X-Hub-Signature-256` HMAC verification) and `SimplyRCSAdapter` (rich approval cards, quick-reply postbacks, media download, `X-SimplyRCS-Signature` / secret verification) into `AdapterRegistry` across API and workers plus `/api/v1/dashboard/channels/whatsapp/verify-code` and `/api/v1/dashboard/channels/rcs/verify-code`.
- **Built-In Growth Loops (`domain/growth.py`, `services/growth.py`, `api/growth.py`, `db/repositories.py`, `frontend/src/components/GrowthPanel.tsx`):**
  - Added public daily `"Hiring & Funded Startups Today"` digest (`GET /api/v1/growth/digest`) with blurred founder info + authenticated 1-click unlock (`POST /api/v1/growth/digest/{startup_id}/unlock`), referral deep links (`?ref=CODE` captured in `AuthGate.tsx`, redeemed on `/api/v1/auth/verify` or `/api/v1/growth/referrals/redeem`, crediting referrer & referee bonus days backed by `referral_redemptions`), and one-tap anonymized `"Reply Receipt"` stats & downloadable SVG card (`/api/v1/growth/reply-receipt`, `/card.svg`).
- **Alembic migration `20261130_0003`** (`down_revision = "20261129_0002"`): adds `referral_code`, `referred_by_user_id`, `bonus_days_balance` on `users`; `required_seniority`, `min_years_experience`, `target_roles`, `remote_ok` on `shared_startups`; and creates `referral_redemptions`.
- **Test coverage:** Added `tests/unit/test_matching_guardrails_and_resume_tailor.py`, `tests/unit/test_phase3_channels.py`, `tests/unit/test_growth_domain.py`, updated `tests/unit/test_alembic_migration.py` (head `20261130_0003`), added `tests/integration/test_part12_guardrails_tailor_channels_growth.py`, and expanded `frontend/tests/TrustDashboard.test.tsx`.

### 3.12 Isolated Admin Control Plane (Parts A1 & A2, 2026-12-02)
- **Alembic migrations `20261202_0004` & `20261202_0005`** (`head`): add `admin_users`, append-only `audit_logs` (protected by SQLite & PostgreSQL `BEFORE UPDATE OR DELETE` triggers), `feature_flags`, `users.last_ip_address`, extended `billing_webhook_events` queue fields, `tenant_quota_overrides`, and `referral_ledger`.
- **Strict Security Isolation (`core/config.py`, `services/admin_auth.py`, `api/admin/*`):** `/admin-api/*` enforces isolated HS256 JWT signing (`ADMIN_JWT_SECRET`), Fernet encryption (`ADMIN_ENCRYPTION_KEY`), path-scoped cookies (`outreach_admin_session`), RBAC (`SUPER_ADMIN`, `OPS`, `SUPPORT`), allowlisted email OTP + optional RFC 6238 TOTP, recursive `redact_secrets()`, and atomic `record_audit_log()`.
- **Tenant Ops, Billing Reconciliation, Referrals & Safe Impersonation:** Unified cross-channel tenant search, non-destructive cap/trial/suspension overrides, Dodo/Paddle subscription resync & webhook replay, referral fraud detection/voiding, and 15-minute `READ_ONLY` impersonation tokens guarded by both middleware and auth dependencies.

### 3.13 Standalone `job/` & `gtm/` Projects, CI & Responsive UI (2026-12-03 – 2026-12-04)
- **Complete Two-Project Separation (`job/` vs. `gtm/`):** Each product directory bundles its own `backend/`, `frontend/`, `tests/`, `scripts/`, `pyproject.toml`, `uv.lock`, `alembic.ini`, Dockerfiles, Compose stack, and `.env.example`, with `PRODUCT_LINE` enforcement and full `redis_key_prefix` keyspace isolation across workers, queues, HITL state, billing caches, and channel stores.
- **Container & CI Hardening:** Non-editable `uv export --no-emit-project` backend images, Next.js standalone `node server.js` images, proxy-bypassed healthchecks, Compose `no-new-privileges` & log rotation, `Cache-Control: no-store` on `/api/v1/growth/referrals` & `/reply-receipt`, root `global-error.tsx`, `sitemap.ts`, `robots.txt`, and matrix CI in `.github/workflows/ci.yml`.
- **Multi-Device Responsive Frontend Polish:** Zoom-safe `16px` mobile inputs (`text-base sm:text-sm`), collapsible landing mobile/tablet menu, compact sticky dashboard header, swipeable `snap-x` tab navigation, mobile CRM card-rows (`block md:table`) in `LedgerAnalytics.tsx`, sticky comparison table columns, and `100dvh` safe-area slide-over drawers.
