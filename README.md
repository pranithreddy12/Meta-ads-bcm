# Automation Platform

Multi-tenant platform for automation products. First product: Meta Ads Autopilot.
Design: `docs/DESIGN.md`. Decisions: `docs/DECISIONS.md`. Current phase: **2, 5 and 6 reopened** (docs/DECISIONS.md).

## Phase 6: supervised and autopilot

The daily optimiser queues pauses and budget changes. In supervised mode each one waits for the
owner's click; in autopilot it is applied at once. Both pass the policy engine again just before
the write. The 90-day simulation runs with 3 clients in `pytest`; for the gate:

    SIM_TENANTS=50 uv run pytest -s tests/test_simulation.py

Alerts, preflight, the warm-up and the upgrade steps: `docs/RUNBOOK.md`.

## Phase 5: launcher and reconciler

An owner turns a ready plan into ads with `POST /tenants/{id}/meta-ads/launches`
(`plan_id`, `daily_budget_minor`). The click is the approval. The worker creates everything
PAUSED, reads it back, compares it with the plan and switches the campaign on last. Every
write passes the policy engine. Nothing is created without first looking for it by name.
Live writes need `META_LIVE_READ=1`, `META_LIVE_WRITE=1` and an allowlisted ad account;
without them the launch goes to the simulator.

## Run

```powershell
Copy-Item .env.example .env   # then fill in the passwords and export the URLs
docker compose up -d
npm --prefix apps/web ci
uv sync
uv run python -m core.migrate                        # needs DATABASE_URL_MIGRATOR
uv run python -m core.niche                          # load niche packs, same URL
uv run uvicorn apps.api.main:app                     # needs DATABASE_URL, CLERK_ISSUER
uv run celery -A apps.worker.main worker -P solo -l info   # needs DATABASE_URL, DATABASE_URL_RELAY, vault keys
uv run celery -A apps.worker.main beat -l info             # separate terminal: the scheduler
uv run python -m apps.watchdog.main                       # its own process: DATABASE_URL_WATCHDOG, vault keys
npm --prefix apps/web run dev                             # needs Clerk keys in apps/web/.env.local
```

For an always-on server use `docker-compose.prod.yml` instead: `docs/RUNBOOK.md`, "The server".

## Test

Database tests need a disposable Postgres and an admin URL. They fail, not skip, without it.
Each run creates a new `test_*` database and changes the `platform_*` role passwords on that
server, so do not point it at the compose database you develop on.

```powershell
docker run -d --name platform-test-db -e POSTGRES_HOST_AUTH_METHOD=trust -p 127.0.0.1:55432:5432 postgres:17
$env:TEST_DATABASE_URL = "postgresql+asyncpg://postgres@127.0.0.1:55432/postgres"
uv run pytest
uv run ruff check .
uv run mypy
```

## Adding a product

Create `products/<key>/` with `manifest.yaml`, `product.py` (exposing `product`, see
`core/contract.py`) and, if it has tables, `migrations/` whose first revision sets
`branch_labels=("<key>",)` and `depends_on="core_0001"`, and calls `core.rls.enable_rls`.
No change in `core/` is needed. `tests/fixtures/products/dummy` is the worked example.

## Ads (phase 4)
`AI_MODE=live` on the API and worker turns the model on; without it no model is called.
Credentials: `ant auth login   # or set ANTHROPIC_API_KEY`, ant CLI:
https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
Images are rendered by an installed Edge or Chromium (`RENDER_BROWSER` to choose).
To review ads from a brief, with the services up, migrated and niche packs loaded (costs money):

    python -m apps.preview_ads briefs/mine.yaml review.html

## Self-serve setup and the operator console
A new client signs up at the web app's root and follows the setup steps, then makes and launches
ads under `/t/<id>/ads`. The operator uses `/operator` (see docs/RUNBOOK.md). Both need
`DATABASE_URL_CONSOLE`.
