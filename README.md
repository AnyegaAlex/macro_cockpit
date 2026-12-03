# Macro cockpit

Vintage-correct macro data store, ingestion worker, and read API. Every value is stored with its
observation date and the vintage date on which it became known, so any read can be answered as of a
past date.

Status: vintage-aware ingestion foundation, six-provider registry, macro research engine
compatibility, and database-backed static research publishing are implemented on
`consolidation/tickmacros-research-engine`. Local integration, lint, and strict type checks are
run on the branch, and GitHub Actions pull-request validation runs on each update. The scheduled
research workflow remains inactive until its protected `research` environment, pinned non-production
database endpoint, and restricted credentials are configured and verified. No production schedule
or public Pages deployment is enabled. See
`docs/runbook/static-site-and-actions.md`, `docs/architecture/vintage-semantics.md`, and
`docs/architecture/data-model.md`.

## Layout

| Path | Purpose |
|---|---|
| `apps/api` | FastAPI read API. `GET /v1/series/{id}/observations?as_of=` |
| `apps/worker` | Ingestion CLI. `sync-fred`, `sync-all`, `build-site`, `cost-check` |
| `apps/worker/app/publish` | Vintage-filtered report generation, exports and durable HTML archive |
| `packages/mc-runtime` | Shared Python runtime: engine, JSON logging, Sentry, test helpers |
| `packages/series-registry` | `series.json`, the manifest of tracked series |
| `packages/macro-engine` | Migrated macro calculations and legacy dashboard compatibility package |
| `infra/migrations` | Alembic migrations |
| `infra/sql` | `roles.sql`, runtime database roles and grants |
| `scripts/ops` | `backup.sh`, `restore-drill.sh` |
| `scripts/dev` | `record_fred_fixtures.py` |
| `site` | Static Macro Cockpit frontend (generated data and reports are ignored build outputs) |
| `docs` | Runbook, architecture, source notes and migration records |

## Local development

Requirements: Python 3.12, PostgreSQL 16.

```bash
createdb cockpit_test
export TEST_DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/cockpit_test

python -m venv .venv-api && . .venv-api/bin/activate
pip install -e "packages/mc-runtime[testing]" -e "apps/api[dev]"
(cd apps/api && pytest)
pytest packages/mc-runtime/tests
deactivate

python -m venv .venv-worker && . .venv-worker/bin/activate
pip install -e "packages/mc-runtime[testing]" -e "packages/macro-engine[test,parquet]" -e "apps/worker[dev]"
(cd apps/worker && pytest)
```

The API reads `API_DATABASE_URL`; the worker reads `WORKER_DATABASE_URL`. Both retain `DATABASE_URL` as a compatibility fallback. Use pooled URLs for runtime traffic and `DATABASE_URL_DIRECT` only for migrations and administrative tasks. The API role is read-only; the worker role has only the ingestion and bounded archive permissions it needs. The api and worker both use a top level package named `app`, so each needs its own virtualenv.
The test fixtures run `alembic downgrade base` then `upgrade head` on `TEST_DATABASE_URL`.
That destroys all data in it, so the database name must contain "test".

Run the services against a migrated database:

```bash
export DATABASE_URL_DIRECT=postgresql://OWNER:PASSWORD@HOST/cockpit_research?sslmode=require
alembic -c infra/migrations/alembic.ini upgrade head

# Runtime URLs must use the pooled endpoint and their dedicated least-privilege roles.
export API_DATABASE_URL=postgresql://api_rw:PASSWORD@HOST-pooler/cockpit_research?sslmode=require
export WORKER_DATABASE_URL=postgresql://worker_rw:PASSWORD@HOST-pooler/cockpit_research?sslmode=require
export DATABASE_URL=$WORKER_DATABASE_URL FRED_API_KEY=...
(cd apps/worker && python -m app.main sync-fred)
(cd apps/api && API_DATABASE_URL="$API_DATABASE_URL" uvicorn app.main:create_app --factory --port 8080)
```

## Macro research and static site

The former TickMacros dashboard is retained in `packages/macro-engine`. The worker now adapts the migrated Yahoo Finance, BIS, IMF, CFTC and OECD providers to the canonical ingestion contract. FRED/ALFRED remains on its native-vintage adapter. See `docs/migration/tickmacros-consolidation.md` for provenance and preserved-history details.

`python -m app.main sync-all` ingests configured providers. `python -m app.main build-site` builds the static frontend and research exports from the vintage-filtered PostgreSQL store. Each generated timestamped HTML report and matching macro-state JSON snapshot is persisted in `research_snapshot`. The latest 500 HTML reports and JSON downloads are reconstructed into `site/reports/` and `site/data/snapshots/`.

The website is a read-only research display. The derived composite history is explicitly labelled as latest-vintage history, not a point-in-time backtest. Raw provider-level CSV/JSON exports are disabled by default. See `docs/architecture/vintage-semantics.md` for the difference between provider-native vintages and first-observed system dates.

The GitHub Actions build workflow is opt-in for scheduled research previews and uses only a dedicated `_research` or `_staging` database with the restricted `worker_rw` role through the protected `research` environment. It does not fall back to the production `DATABASE_URL` secret. Pages deployment remains disabled unless the repository approval variables are deliberately set after confirming the use is a non-commercial showcase and all source redistribution rights have been reviewed. GitHub Pages must not be used to host a commercial SaaS or online business.

## Conventions

- Observation rows are never updated or deleted. A revision is a new row with a new `vintage_date`.
  A database trigger rejects UPDATE and DELETE.
- Every read of `observation` filters on `vintage_date <= as_of`.
- Numeric values are serialised as strings in JSON.
- No em dashes in code, comments, or UI text.
