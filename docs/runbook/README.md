# Operator runbook

This runbook covers provisioning, migrations, ingestion, backup/restore and extending the data set. Use a disposable database for tests and a specifically approved non-production database for controlled ingestion.

## Environment variables

| Variable | Used by | Notes |
|---|---|---|
| `API_DATABASE_URL` | API | Pooled URL, role `api_rw`; read-only. |
| `WORKER_DATABASE_URL` | Worker | Pooled URL, role `worker_rw`; ingestion and archive writes. |
| `DATABASE_URL` | Worker compatibility fallback | Prefer `WORKER_DATABASE_URL`; do not use the worker role for the API. |
| `DATABASE_URL_DIRECT` | Alembic, backup scripts, role administration | Direct owner URL. Migrations must not use a pooled host. |
| `TEST_DATABASE_URL` | pytest | Disposable database; its name must contain `test` because fixtures reset its schema. |
| `FRED_API_KEY` | Worker | Required for FRED ingestion; never logged. |
| `IMF_SDMX_SUBSCRIPTION_KEY` | Worker | Required only when IMF access has been approved and IMF is enabled. |
| `ENABLE_IMF` | Worker | IMF remains disabled unless explicitly set to true. |
| `SENTRY_DSN`, `ENVIRONMENT` | API, worker | Error monitoring configuration. |
| `SERIES_REGISTRY_PATH` | Worker | Optional registry path override. |
| `NEON_STORAGE_LIMIT_BYTES` | Worker | Storage warning/error threshold. |
| `R2_BUCKET`, `R2_ENDPOINT`, AWS credentials | Backup scripts | R2-compatible object storage credentials. |
| `AGE_RECIPIENT`, `AGE_IDENTITY_FILE` | Backup/restore | Public backup recipient and private restore identity file. |

## 1. Provision database and runtime roles

Provision PostgreSQL and create a dedicated database for the research environment. Use the database provider's direct connection string for administrative work and pooled endpoints for runtime services.

Apply migrations, then create or refresh runtime roles:

```bash
export DATABASE_URL_DIRECT='postgresql://...direct-endpoint...'
alembic -c infra/migrations/alembic.ini upgrade head

psql "$DATABASE_URL_DIRECT" -v ON_ERROR_STOP=1 \
  -v api_password="$API_PW" -v worker_password="$WORKER_PW" \
  -f infra/sql/roles.sql
```

Build pooled URLs for `worker_rw` and `api_rw`, store them in their respective secret managers, and never commit them.

Check that the API role can read the registry but cannot write:

```bash
psql "$API_DATABASE_URL" -c "SELECT count(*) FROM series"
psql "$API_DATABASE_URL" -c "BEGIN; DELETE FROM series; ROLLBACK;"
```

The second command should fail with a permission error. Do not run destructive checks against a database containing valuable data.

## 2. Apply migrations

Apply the current migration head with the direct database URL:

```bash
DATABASE_URL_DIRECT=... alembic -c infra/migrations/alembic.ini upgrade head
alembic -c infra/migrations/alembic.ini current
```

The current migration sequence is 0001 through 0006. The current head is `0006_ingestion_checkpoints`. Never infer the head from an older runbook example.

Downgrading migrations can destroy data. In particular, migration 0002 changes the observation table and can drop stored observations when rolled back. Take and verify a backup before any downgrade.

## 3. Run and re-run ingestion

Run worker commands from `apps/worker` with `WORKER_DATABASE_URL` and the required provider credentials configured:

```bash
cd apps/worker
python -m app.main sync-fred
python -m app.main sync-fred --series DGS5 --series DGS10
python -m app.main sync-fred --series DFF
python -m app.main sync-all --source yahoo
```

`sync-fred` selects all active FRED series by default. `--series` can be repeated to select a controlled subset. `sync-all` accepts repeated `--source` values to select providers.

Use a controlled, explicitly approved non-production database for provider validation. A successful local test does not authorize a production ingestion run. Never reset cursors or delete observations to recover from a failed run. Inspect the failed batch/run, correct the cause and retry through the normal pipeline.

The FRED adapter has series-specific execution paths. See [FRED / ALFRED source notes](../sources/fred.md) before changing batch scopes or interpreting batch counts.

## 4. Inspect ingestion state

Inspect recent runs and their per-provider/series details:

```sql
SELECT run_id, source_id, status, started_at, finished_at,
       rows_fetched, rows_inserted, rows_skipped_missing,
       rows_skipped_future, error, detail
FROM ingestion_run
ORDER BY run_id DESC
LIMIT 10;
```

Inspect batches and checkpoints using the current schema before attempting recovery. A failed parent batch must not be manually marked successful. Confirm observation rows, batch status and cursor state together.

## 5. Back up and restore

Use an R2-compatible bucket and an age key pair. Keep the private identity file in a password manager; only the public recipient key belongs in server configuration.

The backup script requires `pg_dump`, `psql`, `age` and AWS CLI compatibility:

```bash
DATABASE_URL_DIRECT=... AGE_RECIPIENT=age1... R2_BUCKET=... R2_ENDPOINT=... \
AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... scripts/ops/backup.sh nightly
```

The restore drill restores into a dedicated scratch database and destroys its existing contents first:

```bash
RESTORE_DATABASE_URL=<scratch direct url> RESTORE_CONFIRM_DESTROY=yes \
AGE_IDENTITY_FILE=./age-identity.txt R2_BUCKET=... R2_ENDPOINT=... \
AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... scripts/ops/restore-drill.sh nightly
```

Use a dedicated Neon branch or disposable database. A successful drill prints `restore drill PASSED`. Do not use a production database as the restore target.

## 6. Extend the data set

To add a FRED series:

1. Add the series to `packages/series-registry/series.json` with the correct source code, unit, frequency and vintage method.
2. Run a controlled `sync-fred --series <CODE>` against a non-production database.
3. Verify counts, vintage attribution, missing values and cursor state.
4. Add fixtures/tests where the provider response shape or edge cases are new.

To add another provider, implement the source contract in `apps/worker/app/sources/`, register the source and series, add fixture-based tests, and document its vintage and availability semantics under `docs/sources/`.

Before adding observation dates beyond the existing partition range, create the required observation-date partition through the reviewed migration/administrative procedure.

## Not a production approval

This runbook describes operational procedures. It does not authorize provider access, production ingestion, raw-data redistribution or public deployment. Confirm provider terms, target database identity, least-privilege credentials and publication rights separately before each controlled production action.
