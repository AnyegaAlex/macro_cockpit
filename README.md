# Macro cockpit

Vintage-correct macro data store, ingestion worker, and read API. Every value is stored with its
observation date and the vintage date on which it became known, so any read can be answered as of a
past date.

Status: Phase 0 (foundation). Phases 0.5 to 10 are not started. See `docs/runbook/README.md` for
operations and `docs/architecture/data-model.md` for the schema.

## Layout

| Path | Purpose |
|---|---|
| `apps/api` | FastAPI read API. `GET /v1/series/{id}/observations?as_of=` |
| `apps/worker` | Ingestion CLI. `sync-fred`, `cost-check` |
| `packages/mc-runtime` | Shared Python runtime: engine, JSON logging, Sentry, test helpers |
| `packages/series-registry` | `series.json`, the manifest of tracked series |
| `infra/migrations` | Alembic migrations |
| `infra/sql` | `roles.sql`, runtime database roles and grants |
| `scripts/ops` | `backup.sh`, `restore-drill.sh` |
| `scripts/dev` | `record_fred_fixtures.py` |
| `docs` | Runbook, architecture, source notes |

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
pip install -e "packages/mc-runtime[testing]" -e "apps/worker[dev]"
(cd apps/worker && pytest)
```

The api and worker both use a top level package named `app`, so each needs its own virtualenv.
The test fixtures run `alembic downgrade base` then `upgrade head` on `TEST_DATABASE_URL`.
That destroys all data in it, so the database name must contain "test".

Run the services against a migrated database:

```bash
export DATABASE_URL_DIRECT=postgresql://USER:PASSWORD@localhost:5432/cockpit
alembic -c infra/migrations/alembic.ini upgrade head

export DATABASE_URL=$DATABASE_URL_DIRECT FRED_API_KEY=...
(cd apps/worker && python -m app.main sync-fred)
(cd apps/api && uvicorn app.main:create_app --factory --port 8080)
```

## Conventions

- Observation rows are never updated or deleted. A revision is a new row with a new `vintage_date`.
  A database trigger rejects UPDATE and DELETE.
- Every read of `observation` filters on `vintage_date <= as_of`.
- Numeric values are serialised as strings in JSON.
- No em dashes in code, comments, or UI text.
