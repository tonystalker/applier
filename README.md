# Outreach Copilot Workspace (`job/` & `gtm/`)

This repository is split into two completely standalone, independently buildable projects:

- **[`job/`](./job/README.md)** - **Job Outreach Copilot** (`job_seeker`, API `:8000`, Next.js UI `:3000`, Postgres `:5432`, Redis `:6379`)
- **[`gtm/`](./gtm/README.md)** - **GTM & Product Marketing Outreach Copilot** (`product_marketer`, API `:8001`, Next.js UI `:3001`, Postgres `:5433`, Redis `:6380`)

Each directory has its own `backend/`, `frontend/`, `tests/`, `scripts/`, `pyproject.toml`, `uv.lock`, `alembic.ini`, `Dockerfile`, `docker-compose.yml`, `Makefile`, and `.env.example`, so you can develop, test, containerize, and deploy either product independently.

See [`ARCHITECTURE.md`](./ARCHITECTURE.md) and [`CONTRIBUTING.md`](./CONTRIBUTING.md) for architecture details and local setup instructions.
