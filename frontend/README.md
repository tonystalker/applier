# Outreach Copilot Web App (Trust Front-Door)

Next.js 15 + React 19 + TypeScript + Tailwind CSS trust front-door for the **Autonomous Voice-First Outreach Agent SaaS**.

## Capabilities
- **Magic-Link / 6-Digit Code Auth** (`POST /api/v1/auth/magic-link`, `POST /api/v1/auth/verify`)
- **Gmail OAuth Connect & Revoke** (minimal `gmail.send` + `gmail.readonly` scopes, optional `calendar.readonly`)
- **Workspace Mode Switcher** (`JOB_HUNT` vs. `PRODUCT_MARKETING`)
- **Resume PDF Upload & Proof Link Ingestion** (`POST /api/v1/dashboard/onboarding/resume`, `/links`)
- **Custom `email_types` Playbook Editor** (`GET/PUT/DELETE /api/v1/dashboard/playbooks`)
- **Live Application Ledger & Reply Analytics** (`GET /api/v1/dashboard/ledger`)
- **"Pick Your Daily Copilot Channel" Selector** (Slack OAuth, Sendblue inbound-first `Verify` for iMessage/RCS, Telegram `/start` linking, Web Console)
- **Merchant of Record Billing** (Dodo Payments & Paddle checkout + plan entitlements)

## Local Development

```bash
cp .env.example .env.local
npm install
npm run dev
```

## Quality Checks

```bash
npm run typecheck
npm run lint
npm test
npm run build
```
