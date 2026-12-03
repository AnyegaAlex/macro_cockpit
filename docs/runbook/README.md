# Operator runbook

Procedures are written for a person running the system without help. Each has a check that shows it
worked. Phase 0 procedures only: provision, migrate, ingest, back up and restore, extend.

## Environment variables

| Variable | Used by | Notes |
|---|---|---|
| `API_DATABASE_URL` | api | Neon pooled URL (host contains `-pooler`), role `api_rw`; read-only. |
| `WORKER_DATABASE_URL` | worker | Neon pooled URL, role `worker_rw`; ingestion and archive writes. |
| `DATABASE_URL` | worker CLI, legacy fallback | Prefer `WORKER_DATABASE_URL`; do not use the worker role for the API. |
| `DATABASE_URL_DIRECT` | alembic, backup scripts, roles.sql | Neon direct URL, owner role. Alembic refuses a pooled host. |
| `TEST_DATABASE_URL` | pytest | Database name must contain "test". Wiped by tests. |
| `FRED_API_KEY` | worker | Never logged. |
| `SENTRY_DSN` | api, worker | Required when `ENVIRONMENT=production`. |
| `ENVIRONMENT` | api, worker | `development`, `test`, or `production`. |
| `SERIES_REGISTRY_PATH` | worker | Set in the Docker image. |
| `NEON_STORAGE_LIMIT_BYTES` | worker | Default 536870912. |
| `R2_BUCKET`, `R2_ENDPOINT`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | scripts/ops | R2 S3 credentials. |
| `AGE_RECIPIENT`, `AGE_IDENTITY_FILE` | scripts/ops | Public key for backups, private key file for restores. |
| `RESTORE_DATABASE_URL`, `RESTORE_CONFIRM_DESTROY` | restore-drill.sh | Scratch database that is wiped. |

## 1. Provision the database and runtime roles

1. Create a Neon project on PostgreSQL 16 in a region close to the compute host. Dump and restore
   need the same major version, and the scripts fail if the client and server majors differ.
2. Copy the direct connection string to `DATABASE_URL_DIRECT` and the pooled one for later.
3. Migrate (procedure 2).
4. Create the roles, choosing two long random passwords:

   ```bash
   psql "$DATABASE_URL_DIRECT" -v ON_ERROR_STOP=1 \
     -v api_password="$API_PW" -v worker_password="$WORKER_PW" -f infra/sql/roles.sql
   ```

5. Build two runtime URLs from the pooled host: `WORKER_DATABASE_URL=postgresql://worker_rw:$WORKER_PW@<pooled-host>/<db>?sslmode=require`
   and `API_DATABASE_URL=postgresql://api_rw:$API_PW@<pooled-host>/<db>?sslmode=require`.
   Store them in the respective service secret managers, never in git.
6. Re-run `roles.sql` after any migration that adds a table.

Check: `psql "<api_rw url>" -c "SELECT count(*) FROM series"` succeeds and
`psql "<api_rw url>" -c "DELETE FROM series"` fails with "permission denied".

## 2. Apply migrations

Local or one off:

```bash
pip install -e "packages/mc-runtime[testing]"
DATABASE_URL_DIRECT=... alembic -c infra/migrations/alembic.ini upgrade head
```

CI: run the `migrate` workflow (manual, needs approval on the `production` environment).

Roll back one step: `alembic -c infra/migrations/alembic.ini downgrade -1`. Downgrading 0002 drops the
`observation` table and all its data. Take a backup first (procedure 4).

Check: `alembic -c infra/migrations/alembic.ini current` prints `0002 (head)`.

## 3. Run and re-run ingestion

Manual run:

```bash
cd apps/worker
WORKER_DATABASE_URL=<worker_rw url> FRED_API_KEY=... python -m app.main sync-fred
python -m app.main sync-fred --series DGS10 --series fred.PAYEMS   # subset
```

The command exits non-zero if any series failed. Runs are idempotent: re-running inserts only new
vintages.

Automated research runs use `.github/workflows/ingest-and-publish.yml` on GitHub Actions.
The workflow builds the static research site daily at 07:15 Africa/Nairobi, including weekends,
when `ENABLE_SCHEDULED_RESEARCH_RUNS=true` in the `research` environment.

Provider ingestion is a separate opt-in. Set `ENABLE_SCHEDULED_INGESTION=true` only when scheduled
provider fetching is approved. It defaults to disabled, so the daily build reads the existing
research database without automatically contacting providers. Manual workflow dispatch retains the
`run_ingestion` and `ingestion_source` inputs. Raw-series export requires both
`PUBLISH_RAW_SERIES=true` and `RAW_SERIES_PUBLICATION_APPROVED=true`; leave the approval gate unset
until redistribution rights have been reviewed. Scheduled Pages publication has an additional
opt-in gate, `ENABLE_SCHEDULED_PAGES_PUBLICATION=true`, and also requires the non-commercial
showcase and Pages approval variables. Leave that gate unset until public output and publication
approvals have been reviewed. Manual publication still requires an explicit `publish=true` dispatch
input and the existing approval variables.

Check the last runs:

```sql
SELECT run_id, status, started_at, rows_fetched, rows_inserted, rows_skipped_missing, error
FROM ingestion_run ORDER BY run_id DESC LIMIT 5;
```

If a series failed, `ingestion_run.detail` holds per series results.

| Error text | Meaning | Action |
|---|---|---|
| `SourceError ... HTTP 400` | Wrong FRED series code | Fix `source_code` in `series.json`. |
| `SourceError ... HTTP 429` or 5xx after retries | FRED unavailable | Re-run later. |
| `DataValidationError` | Response violates a storage rule | Read the message, inspect the payload with `scripts/dev/record_fred_fixtures.py`. |
| `VintageConflictError` | FRED reports a different value for a stored vintage | Do not delete rows. Record the series and date in an incident note and decide whether to keep the stored value. |
| `FRED_API_KEY is not set` | Missing secret | Set the secret and re-run. |

## 4. Back up and restore

Prerequisites: an R2 bucket, an R2 API token with object read and write, an age key pair
(`age-keygen -o age-identity.txt`). Keep `age-identity.txt` in a password manager. Only the public key
(`age1...`) goes to servers as `AGE_RECIPIENT`.

R2 lifecycle rules (dashboard): expire `backups/nightly/` after 30 days, `backups/weekly/` after 365
days, keep `backups/monthly/`.

Backup (also scheduled by `.github/workflows/backup.yml`):

```bash
DATABASE_URL_DIRECT=... AGE_RECIPIENT=age1... R2_BUCKET=... R2_ENDPOINT=... \
AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... scripts/ops/backup.sh nightly
```

Requires `pg_dump` 16, `psql`, `age`, and the AWS CLI. Each backup uploads `<stamp>.dump.age` and
`<stamp>.manifest.json`. The manifest holds a digest of all observation rows written by finished runs.

Restore drill (monthly): restore the newest backup into a scratch database and compare the digest.

```bash
RESTORE_DATABASE_URL=<scratch direct url> RESTORE_CONFIRM_DESTROY=yes \
AGE_IDENTITY_FILE=./age-identity.txt R2_BUCKET=... R2_ENDPOINT=... \
AWS_ACCESS_KEY_ID=... AWS_SECRET_ACCESS_KEY=... scripts/ops/restore-drill.sh nightly
```

The scratch database is wiped first. Use a dedicated Neon branch. A pass prints `restore drill PASSED`.
Any other outcome exits non-zero.

The `restore-drill` workflow automates this and needs the age private key as the secret `AGE_IDENTITY`.
That keeps the key on GitHub. Delete the schedule and run the drill by hand if that is not acceptable.

Real restore after data loss: create a new Neon branch or project, run `restore-drill.sh` logic against
it (steps: download, decrypt, `pg_restore --no-owner`), then run `roles.sql`, then repoint the
runtime URLs. Neon point in time restore (7 days on the free tier) is the faster first option.

## 5. Extend the data set

Add a FRED series:

1. Add an entry to `packages/series-registry/series.json`. `series_id` is `fred.<CODE>`.
2. Run `python -m app.main sync-fred --series <CODE>` (the run syncs the registry first).
3. Check `GET /v1/series/fred.<CODE>/observations`.

Add an observation partition (needed before data dated 2036 appears; do this in 2034):

```sql
SELECT create_observation_partition(2036);
```

Add a new source: add a file in `apps/worker/app/sources/` implementing `Source`
(`fetch`, `parse`, `validate`, `to_observations`), add the source and its series to `series.json`,
add a fixture based test, and write `docs/sources/<source>.md`.

## Free tier limits

| Resource | Limit | Check |
|---|---|---|
| Neon storage | 0.5 GB | `python -m app.main cost-check` logs a warning at 80 percent and an error at 100 percent |
| Neon compute | 192 hours per month | Neon console only. Not read by any script in Phase 0. |
| Upstash, Resend, R2 | see `docs/architecture` roadmap | Not used yet. |

## Not configured in Phase 0

- Better Stack log drain and uptime monitor. Point the monitor at `GET /health` (does not touch the
  database). Do not use `/health/ready` for a 3 minute monitor because it wakes Neon each time.
- Sentry projects. Create one per service and set `SENTRY_DSN`. The shared runtime explicitly disables user identity, request/response bodies, GraphQL and AI payloads, database query data, and queue payloads; it retains denylist scrubbing for stack-frame variables, headers, cookies, and URL query parameters. Keep the `data_collection` settings in `mc_runtime.sentry` aligned with the reviewed PII policy.
- API deployment is separate from the scheduled research build and remains undecided.
- Authentication. The API is unauthenticated until Phase 6 and serves public series only.
