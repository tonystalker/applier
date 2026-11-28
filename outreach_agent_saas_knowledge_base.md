# Autonomous Voice-First Outreach Agent SaaS — Master Knowledge Base

> **Document Purpose:** Single Source of Truth (SSOT) capturing the complete product specification, behavioral teardown, system architecture, 3-layer memory design, channel strategy, unit economics, and production compliance requirements for building a global, dual-mode (Job Hunt + Product Marketing) autonomous outreach SaaS modeled on—and extending beyond—Backdoor AI (`textbackdoor.com` / `backdoorai.app`).

---

## 1. Executive Summary & Product Vision

### 1.1 Product Origin & Benchmark
**Backdoor AI** (`textbackdoor.com` / `backdoorai.app`) productized the manual founder cold-outreach workflow into a chat-first experience:
- Users send their resume/LinkedIn over WhatsApp or iMessage.
- Every morning, the agent discovers relevant startups from funding, launch, and hiring signals (no formal job board listing required).
- It drafts personalized cold emails to verified founders, sends them directly from the user's Gmail only upon explicit approval ("nothing goes out until you say send"), schedules automatic in-thread follow-ups if ghosted, and alerts the user the moment a founder replies.
- Priced globally starting at **$29/month** (~$1.10/day on some tiers).

### 1.2 Our Strategic Positioning
We are building a **global, channel-agnostic, voice-first, human-in-the-loop (HITL) outreach agent SaaS** with two core strategic advantages:
1. **Dual-Use Workspace Modes on One Codebase:**
   - **Job Hunt Mode:** Discovers freshly funded/hiring startups and pitches candidate proof to founders, CTOs, or hiring managers.
   - **Product Marketing / Outbound Mode:** Monitors launch, funding, and intent triggers (e.g., Product Hunt launches, new YC/Seed rounds, hiring pain points) and drafts personalized B2B sales, partnership, beta-user, or creator-collab outreach from the user's Gmail.
2. **Value & Margin Advantage:**
   - Undercuts legacy/incumbent job-search and outbound agents ($29–$90/month) with a **70–85% gross margin** achieved through a **shared startup enrichment cache**, smart LLM tier routing, and channel-agnostic transport adapters.
   - Targets higher-spending **US and European markets** as the primary revenue base (where users pay $19–$49+/month for clear workflow value), while optionally supporting automated Purchasing Power Parity (PPP) discounts globally.

---

## 2. 1-to-1 Behavioral Blueprint (Replicating & Enhancing Backdoor UX)

What makes this product feel like a real executive assistant—rather than a generic cold-email wrapper—is a strict set of chat UX mechanics and a resilient Gmail state machine.

### 2.1 Core Behavioral Matrix

| Behavior | Exact UX Mechanics | Engineering Implementation |
| :--- | :--- | :--- |
| **Multi-Message Intake** | User drops a resume PDF, pastes a LinkedIn/GitHub URL, and records a 15-second voice note back-to-back. Agent replies **once** coherently. | **Redis 4-second sliding debounce buffer** per `(tenant_id, chat_id)`. Every inbound message appends parsed text/PDF/transcript to `inbox:{chat_id}` and resets a 4s timer. When quiet, batch pops into one LangGraph turn. |
| **Instant "First Look"** | Immediate warm acknowledgment (`reading it now 👀`) + quick summary while deep crawling runs asynchronously. | Fast synchronous reply on webhook receipt; GitHub/portfolio/web enrichment dispatched to background async task queue. |
| **Voice-First Input** | Users onboard, update preferences, and edit drafts via natural voice notes. | Native `.ogg` / audio bytes sent directly to **Groq `whisper-large-v3-turbo`** (216x real-time, native `.ogg` support without FFmpeg, $0.04/hour). |
| **"Rules That Replace"** | User says *"never mention X"*, *"keep emails under 4 lines"*, or *"use this new sign-off."* Old conflicting rules are overwritten—never piled up. | Categorized rule slots (`tone`, `length`, `exclusions`, `cta_style`, `sign_off`, `daily_cap`) stored via upsert/overwrite semantics. |
| **Deterministic Sign-Off** | Emails never double-sign or drift on closing formatting. | LLM instructed to output **body only** with zero closing/signature; Python appends the user's saved `sign_off` block programmatically before preview and dispatch. |
| **Morning Startup Drops** | Daily curated batch (default 10, adjustable up to 20) from funding/launch/hiring signals—no active job posting required. | Scheduled morning cron per user timezone querying the shared startup cache, filtered by hard exclusions, role/ICP fit, and saturation caps. |
| **Verified-Only Contacts + Source Transparency** | Never guesses `first@domain.com`. Shows exact `source_url` for every contact. Retries missing contacts for 7 days before asking user. | Multi-provider enrichment waterfall saving `email_source`. Missing contacts enter `RETRYING_CONTACT` queue polled daily for 7 days. |
| **Auto-Highlighted Draft Previews** | 5-second mobile review: personalization spans are visually bolded/underlined in chat so users spot hallucinations immediately. | LLM returns structured JSON (`subject`, `plain_body`, `highlighted_phrases[]`). Adapter highlights phrases in chat (HTML/Block Kit) while **always sending stripped `plain_body`** to Gmail. |
| **Plain-English & Voice HITL Approval** | User replies *"send it"*, *"shorter and mention my Go project"*, *"never say hope you're well"*, or taps inline buttons + optional PDF resume toggle. | Intent router classifies replies into `SEND_FOUNDER`, `SEND_COMPANY`, `EDIT_ONE_OFF`, `SAVE_GLOBAL_RULE`, `SWITCH_EMAIL_TYPE`, `TOGGLE_RESUME`, or `SKIP`. Resumes paused LangGraph `interrupt()` thread. |
| **Just-in-Time 3 / 4 / 5-Day Follow-Ups** | Automated bumps at Day +3, +7 (+4d), and +12 (+5d) inside the **same Gmail thread**, written when due using **new unused proof points**. | Never pre-generated on Day 0. Sends with `threadId`, `Subject: Re: ...`, `In-Reply-To`, and `References`. Tracks `proof_points_used[]` per thread. |
| **4-Case Gmail Inbox Watcher** | Instant reply alerts, respects manual user takeover, reschedules OOO replies, and auto-recovers from bounces. | Background worker polling `history.list` / `threads.get` every 5–10 minutes classifying new messages into 4 deterministic states. |

### 2.2 The 4-Case Gmail Inbox Watcher State Machine
Every `ACTIVE` email thread is monitored by a background poller inspecting messages newer than `last_checked_msg_id`:

1. **`FOUNDER_REPLY` (Positive, Neutral, or Rejection):**
   - Immediately transition thread to `REPLIED`.
   - Cancel all pending follow-up jobs.
   - Push an instant alert to the user's active messaging channel containing the reply snippet + an auto-generated **60-second Reply Prep Brief** + 2 suggested replies with free Google Calendar slots.
2. **`USER_MANUAL_REPLY` (Manual Takeover):**
   - Detected when a new message's `From` address matches the user's Gmail address AND its `message_id` is NOT in our system's `sent_emails` ledger.
   - Immediately transition thread to `USER_HANDLING` and cancel automated follow-ups—the agent gracefully steps out of the way.
3. **`OOO_PAUSED` (Out-of-Office Auto-Reply):**
   - Detected via headers (`Auto-Submitted: auto-replied`, `X-Auto-Response-Suppress`, `Precedence: bulk`) or a fast lightweight LLM classifier.
   - Extract the recipient's return date from the email body and reschedule `next_followup_at = return_date + 1 day`.
4. **`BOUNCED` (Delivery Failure):**
   - Detected via `mailer-daemon` / `postmaster` sender or DSN (`Delivery Status Notification`) headers.
   - Mark the bounced `contact_email` globally invalid in the shared cache.
   - Automatically query the contact waterfall for a **co-founder or secondary hiring/growth lead** at the same company, draft a fresh email, and send a new approval card to the user.

### 2.3 LangGraph `interrupt()` Engineering Gotcha
- **Critical Rule:** Never wrap `interrupt()` inside a Python `while True:` loop within a single LangGraph node. When LangGraph resumes from a Postgres checkpoint (`AsyncPostgresSaver`), it replays the interrupted node from the top.
- **Correct Pattern:** Model the review cycle (`draft_node` → `review_interrupt_node` → conditional edge → `apply_edit_or_rule_node` → `draft_node` OR `send_gmail_node` OR `skip_node`) as distinct graph nodes connected by explicit conditional edges.

---

## 3. Differentiating Features Beyond Backdoor AI

To command strong conversion in US/European markets and power B2B product marketing:

1. **Reusable Custom Email Types (Playbooks):**
   - Users define named playbooks stored as structured JSON configs (e.g., `founder_technical_pitch`, `short_referral`, `product_beta_invite`, `b2b_partnership`, `follow_up`).
   - Each playbook defines `max_words`, `tone`, `structure`, and `highlight_targets`. Users switch playbooks by voice (*"Switch to Short Audit for this one"*) or button tap.
2. **Company-Size Role Routing:**
   - **1–30 employees:** Target Founder / Co-Founder / CTO.
   - **30–200 employees:** Target Hiring Manager / VP Engineering / Head of Growth.
   - **200+ employees:** Target Team Lead / Champion / Alumni (instead of spamming CEOs who never screen individual outreach).
3. **"Problem-First" Micro-Audit Hooks:**
   - Generic *"congrats on your launch"* openers get deleted. A lightweight crawler inspects the target startup's landing page, public changelog, docs, or GitHub repo to propose one concrete, verifiable observation in the opening sentence.
4. **Per-Founder Saturation Cap (Anti-Spam Moat):**
   - Cap matches to **2–3 highest-fit users per founder per 14-day window**.
   - Protects every user's Gmail deliverability, prevents founder spam reports, and serves as a strong marketing differentiator (*"Exclusive Matching—we never flood founders"*).
5. **Instant Reply Prep Brief + Calendar Integration:**
   - On founder reply, deliver a 1-screen brief (company summary, latest funding/news, founder's public posts, 3 likely questions, and 2 one-tap reply drafts pre-populated with free Google Calendar slots).
6. **Manual-Send Social Fallback:**
   - If a prospect does not respond after Follow-Up #1, push a ready-to-paste 2-line LinkedIn or X DM with the direct profile URL to the user's chat—achieving multi-channel reach with zero browser-automation ban risk.
7. **Dynamic 1-Page Resume Tailoring (Job Mode) & Campaign A/B Analytics (Growth Mode):**
   - Optional dynamic reordering of projects/skills in a clean PDF resume per startup stack.
   - Reply-rate tracking per playbook, subject style, and send window for Growth ($39/mo) users.

---

## 4. The 3-Layer Agent Memory & Link Ingestion Architecture

A single vector database cannot handle exact operational queries (*"Which YC startups did I email last week?"*) or clean preference overrides (*"Change my portfolio URL"*). All memory lives inside **PostgreSQL (+ `pgvector`)**, split into three strict layers:

### 4.1 The Three Memory Layers

| Layer | Purpose | Storage Mechanism | Update Semantics |
| :--- | :--- | :--- | :--- |
| **Layer 1: Canonical Profile & Rules** | Identity, active links, target roles/ICP, exclusions, daily cap, sign-off, tone/length rules | LangGraph `PostgresStore` via LangMem **Profile Pattern** (`enable_inserts=False`, `enable_updates=True`) backed by strict Pydantic `UserProfileSchema` | **Overwrite in-place.** New preference replaces old slot; zero contradiction drift. |
| **Layer 2: Proof-Point & Link KB** | Atomic facts, projects, metrics, repos, case studies, product capabilities extracted from user URLs/files | LangGraph `PostgresStore` with vector embeddings enabled on namespace `("users", user_id, "proof_points")` | **Upsert by `source_url`.** Atomic proof cards (one project/metric per record) rather than giant blobs. Weekly background re-crawl. |
| **Layer 3: Application & Outreach Ledger** | Every matched startup, contacted person, exact subject/body sent, `proof_points_used[]`, Gmail `thread_id`, status | Relational PostgreSQL tables (`applications`, `email_threads`, `sent_emails`) + optional `pgvector` pitch embedding | **Deterministic state machine** driven strictly by dispatcher & Gmail watcher. |

### 4.2 Multi-Source Link Collector Pipeline
Whenever a user drops a URL during onboarding or in conversation:
- **GitHub Profiles / Repos:** Query GitHub REST API directly (pinned repos, READMEs, languages, releases).
- **Portfolios, Product Sites, Blogs, Changelogs:**
  - Primary fast path: **Jina Reader** (`https://r.jina.ai/<url>`) for clean Markdown.
  - JS-heavy / multi-page fallback: **Firecrawl** (`/map`, `/extract`) or self-hosted **Crawl4AI** (Playwright, Apache 2.0) at scale.
- **LinkedIn / Press / Podcasts:** **Exa Contents** ($1 per 1,000 pages) or PDF upload to avoid fragile login scrapers.
- **Distillation into Atomic Proof Cards:**
  ```json
  {
    "proof_id": "gh_bitcask_go",
    "source_url": "https://github.com/user/bitcask-go",
    "category": "project",
    "headline": "Built a Bitcask-inspired key-value storage engine in Go",
    "concrete_details": "Append-only log, in-memory hash index, segment compaction, HTTP API + CLI",
    "tags": ["go", "storage", "distributed-systems", "backend", "devtools"],
    "last_crawled_at": "2026-11-22T10:00:00Z"
  }
  ```

### 4.3 Link-Driven Startup Discovery & Zero-Slop Drafting
1. **Synthesized Discovery Queries:** Instead of searching generic titles (*"software engineer"*), the agent synthesizes 3–5 hyper-specific queries from the user's Canonical Profile + top Proof Cards (e.g., *"seed-stage developer infrastructure startups building storage engines in Go"*).
2. **Discovery Feeds:** Queries execute against **Exa Search / Exa Monitors** ($2 per 1,000 requests), YC company directory, Product Hunt daily launches, and funding news feeds. Results are stored in a **shared central startup cache** and ranked per user by cosine similarity against their Layer-2 Proof-Point embeddings.
3. **Context-Aware Drafting Loop:**
   - Query Layer 3 Ledger first to guarantee no duplicate outreach to the same company.
   - Vector-search Layer 2 Proof Cards (`limit=2`) matching the startup's exact product/tech stack.
   - Pull the exact supporting `source_url` from the winning Proof Card.
   - Apply Layer 1 `writing_rules` + active `email_type`, generate JSON (`subject`, `plain_body`, `highlighted_phrases`), and programmatically append `sign_off`.

### 4.4 Agent Tools & Security Safeguards
Expose 4 explicit tools to the conversational LangGraph agent:
1. `query_applications(company, status, days_back, topic_query)` — deterministic SQL + optional semantic ranking over Layer 3.
2. `ingest_user_link(url, user_note)` — crawls URL, distills Proof Cards, upserts to Layer 2.
3. `update_profile_tool` (LangMem manage tool) — overwrites Layer 1 profile/rules in place.
4. `search_memory_tool` (LangMem search tool) — inspects/recalls Layer 2 proof cards.

**Mandatory Safeguards:**
- **Tenant Isolation:** Inject `user_id` strictly from authenticated FastAPI/webhook context (`RunnableConfig`), NEVER trusting an LLM-generated `user_id` argument.
- **Destructive Update Confirmation:** Always echo a 1-line confirmation whenever a profile field or rule is overwritten.

---

## 5. Channel Strategy, UX Comparison & Launch Economics (Global Focus)

### 5.1 Market Reality (US & Europe vs. Global)
Because higher-spending **US and European users** define our core revenue target ($19–$49+/month), channel choice must align with Western trust and daily messaging habits—not just minimizing API cost.

| Channel | Regional Strength | UX Verdict | Policy / Technical Constraints |
| :--- | :--- | :--- | :--- |
| **Web App (Front Door)** | Global (Essential for US/EU trust) | Best for Gmail OAuth, billing, resume/playbook management, and analytics. | Zero platform lock-in. Mandatory trust anchor before asking for Gmail permissions. |
| **Slack App** | US & Europe B2B / Tech / Founders | **Highest interactive UX** (Block Kit cards, buttons, modals, threads, streaming edits). | **$0 API & messaging cost.** Direct OAuth install Day 1. Marketplace listing requires 10+ active workspaces + 2–6 week review. |
| **Sendblue (iMessage / RCS / SMS)** | **US** (Apple Messages 50%, RCS 80%) | **Highest consumer "Personal Assistant" trust** in the US; blue bubbles, voice memos, zero app install. | **$0 setup, $100/mo flat** per AI Agent line (inbound-first via `Sendblue Verify`, up to 1,000 contacts/day, ships in <1 hr). Limited EU SMS fallback ergonomics. |
| **SimplyRCS (Branded Carrier RCS)** | US-first (80% reach) | Verified brand logo/checkmark + rich cards & quick-reply buttons natively on iOS & Android. | **~$1,050–$1,250+ upfront** carrier/sender/10DLC fees + **2–4 weeks** vetting + $0.0039–$0.015/msg + carrier fees. EU requires separate aggregator (Sinch/Twilio). |
| **WhatsApp Business API** | **UK & Western Europe** (65–85% reach), India, LatAm | Strongest daily habit outside North America. | Rigid 24-hour template window for proactive morning drops. **Jan 2026 Meta Policy:** General-purpose AI chatbots banned; must strictly scope flows to structured task-oriented SaaS notifications/approvals. |
| **Telegram + Mini App** | Tech power users, Eastern Europe, India, Global | **Best chat power-tool UX** (HTML highlights, in-place draft editing, native Mini App dashboard, $0 API). | Weak daily habit in mainstream US/Western Europe; friction of installing an extra app hurts US/EU conversion. |

### 5.2 Recommended Phased Channel Architecture
Design the backend **100% channel-agnostic** behind a normalized `ChannelAdapter` interface (`InboundEvent` / `OutboundCard`):
- **Phase 1 (Launch — Day 1):** **Web App** (trust anchor, OAuth, playbooks, dashboard) + **Slack App** ($0 cost, instant US/EU B2B & tech adoption) + **Telegram** ($0 power-user option).
- **Phase 2 (US Consumer / Job Seeker Growth — <1 hr integration):** Add **Sendblue ($100/mo)** using inbound-first `Sendblue Verify` onboarding (breaks even at 4–6 paying users).
- **Phase 3 (Scale — $3K–$5K+ MRR):** Add **WhatsApp Business API** (strictly scoped task workflow for UK/EU) and **Branded Carrier RCS** (SimplyRCS for US + Sinch/Twilio for EU).

---

## 6. Global Pricing, Unit Economics & Shared Cache Strategy

### 6.1 Global Pricing Tiers (USD)

| Tier | Price | Target Audience | Key Limits & Features |
| :--- | :--- | :--- | :--- |
| **Free** | $0 | Acquisition funnel | Daily matched startups + founder names + 1 copy-paste draft/day (no Gmail send). |
| **Weekly Sprint** | $7 / week | Urgent job seekers | 10 founder emails/day, Gmail send + 3/4/5-day follow-ups, voice edits (undercuts Teal $13/wk & Jobright $17.99/wk). |
| **Job Seeker Pro** | $15–$19 / month | Global job hunters | Up to 15 emails/day, custom playbooks, auto-highlighted previews, reply prep briefs, resume attachment. |
| **Growth / Product Marketing** | $39 / month | Indie founders, B2B sales, marketers | Multi-campaign workspaces, 30 emails/day across 2 inboxes, intent trigger feeds, A/B playbook analytics, Slack integration. |

*(Optional: Auto-apply 30–40% Purchasing Power Parity discounts at checkout for lower-income geographies via Merchant of Record.)*

### 6.2 Variable Monthly COGS per Active User (~300 Emails + Follow-Ups)
- **Messaging Transport:** $0.00 (Slack/Telegram) or ~$1.50–$4.00 amortized (Sendblue/RCS at scale).
- **Voice STT (Groq Whisper Turbo):** ~$0.02 (30 min/user/mo at $0.04/hr).
- **LLM Routing & Drafting:** ~$0.50–$1.20 (route classification/extraction/OOO checks to budget models like Gemini Flash-Lite / OpenAI nano; reserve frontier models strictly for final outreach copy).
- **Lead & Email Enrichment:** ~$0.60–$1.40 via **Shared Startup Enrichment Cache** (scrape funding/launch news and verify founder emails *once* centrally; match across many tenants).
- **Payment Processing + Global Tax (MoR):** ~$1.20–$1.60 (Dodo Payments: 4% + $0.40 + international/sub fees; Paddle: 5% + $0.50).
- **Cloud Infra (Amortized):** ~$0.30–$0.50 (FastAPI + Postgres + Redis on Cloud Run / VPS).
- **Total Variable COGS:** **~$2.60–$4.70/user** (Slack/Telegram) or **~$4.50–$7.50/user** (with native texting), preserving **70–85% gross margins**.

---

## 7. Production Compliance, Deliverability & Scaling Bottlenecks

1. **Google OAuth & CASA AL1 (Tier 2) Security Audit:**
   - Unverified Gmail apps are capped at **100 total users** with an unverified-app warning screen.
   - Restricted scopes (`gmail.readonly`, `gmail.modify`) require an annual **Google CASA AL1 (Tier 2)** assessment (~$499–$1,000/yr through labs like ValueMentor, Secusy, or TAC Security; 4–8 weeks turnaround).
   - **Rollout Strategy:** Validate with the first 50–80 paying beta users under the 100-user cap, run OWASP ZAP pre-scans against FastAPI endpoints, and fund CASA from early MRR (never pay $10/user/mo for third-party email proxy APIs that destroy unit economics).
2. **Global Tax & Payments (Merchant of Record):**
   - Use **Dodo Payments** (supports Indian entities directly without a US LLC, handles global tax in 220+ countries) or **Paddle** from Day 1 to offload US state sales tax and EU VAT compliance.
3. **Gmail Sender Reputation & Anti-Spam Guardrails:**
   - Enforce per-user **warm-up ramps**: Days 1–3 max 3 emails/day; Days 4–7 max 7/day; Week 2+ up to plan cap (15–30/day).
   - **Send Jitter:** Randomize dispatch timestamps by 4–12 minutes instead of blasting batches simultaneously.
   - **Mandatory Email Verification:** Verify every enriched email before sending; fall back to `company_email` or retry queue on low-confidence/catch-all addresses.
4. **Built-In Growth Loops:**
   - Public daily *"Hiring & Funded Startups Today"* digest (founders blurred → 1-click unlock in app/bot).
   - Referral deep links (*both get 14–30 free days*) + 25–30% affiliate commissions.
   - One-tap anonymized *"Reply Receipt"* shareable image cards (*"12 emails sent → 3 founder replies in 4 days"*).