# Job Outreach Copilot (`job/`)

Standalone SaaS application for engineers and job seekers running voice-first cold outreach to hiring founders from their own Gmail with explicit 1-tap human approval.

## Architecture & Ports

- **Product Line:** `PRODUCT_LINE=job_seeker` (mode locked to `JOB_HUNT`)
- **API Server:** FastAPI on port `8000` (`/health`, `/ready`, `/api/v1/*`, `/admin-api/*`)
- **Frontend:** Next.js 15 App Router standalone UI on port `3000`
- **Database:** PostgreSQL 16 + `pgvector` on port `5432`
- **Cache & Queues:** Redis 7 on port `6379` (key prefix `job_seeker:`)
- **Background Workers (`python -m app.workers --mode <mode>`):**
  - `debounce`: 4-second sliding burst buffer, Groq Whisper STT, PDF ingestion, LangGraph conversational & HITL routing
  - `morning-drop`: daily matched startup digest & draft generation in workspace local time
  - `send-queue`: warm-up enforced, 4-12 min jittered Gmail dispatch
  - `followup`: Day +3 / +7 / +12 thread-aware follow-ups with unused Proof Cards
  - `inbox-watcher`: 4-case Gmail polling (founder reply, manual reply, OOO auto-pause, bounce recovery)
  - `recrawl`: 7-day scheduled proof link refresh

## Local Development

```bash
cp .env.example .env
cp frontend/.env.example frontend/.env.local

# Backend & test dependencies
uv sync --all-groups

# Start Postgres + Redis
docker compose up -d postgres redis
uv run alembic upgrade head

# Run quality gates
uv run ruff check backend tests scripts
uv run ruff format --check backend tests scripts
uv run mypy
uv run python scripts/casa_security_check.py
uv run pytest -v

# Frontend setup & checks
cd frontend
npm ci
npm run typecheck && npm run lint && npm test && npm run build
```

## Full Containerized Stack

```bash
docker compose up -d --build
```

## Production SaaS Checklist

Before setting `APP_ENV=production` or `APP_ENV=staging`:

1. Generate strong distinct secrets (`SECRET_KEY`, `ADMIN_JWT_SECRET`) and isolated Fernet keys (`OAUTH_ENCRYPTION_KEY`, `ADMIN_ENCRYPTION_KEY`) via `make gen-key`.
2. Replace default `POSTGRES_PASSWORD` and `DATABASE_URL` credentials.
3. Configure `ALLOWED_ORIGINS`, `FRONTEND_URL`, `BASE_URL`, and `NEXT_PUBLIC_API_BASE_URL` / `NEXT_PUBLIC_SITE_URL` with exact HTTPS origins (wildcard `*` is rejected).
4. Configure `RESEND_API_KEY` for customer and admin OTP email delivery, `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`, and MoR webhook secrets (`DODO_WEBHOOK_SECRET` / `PADDLE_WEBHOOK_SECRET`).
5. Run `uv run python scripts/casa_security_check.py` and `./scripts/casa_zap_baseline.sh` prior to deployment.
