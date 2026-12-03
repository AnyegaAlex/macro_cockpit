# Static research site and GitHub Actions runbook

## Components

- `apps/worker sync-all`: runs the canonical FRED/ALFRED worker and configured
  Yahoo Finance, BIS, IMF, CFTC and OECD adapters.
- `apps/worker build-site`: reads only the canonical PostgreSQL observation
  store, builds the migrated macro report, exports JSON/CSV derived research
  outputs, persists the report snapshot, and reconstructs the report archive.
- `site/`: static HTML, CSS and JavaScript frontend. Generated `site/data/`
  and `site/reports/` are ignored by Git because they are build outputs.
- `.github/workflows/ingest-and-publish.yml`: manual research build and
  opt-in scheduled research-preview workflow, plus a gated Pages deployment.

## Database migrations

Before using the new worker or publisher, apply all migrations to the Macro
Cockpit database. The new head includes:

- `0003_vintage_method`: records provider-native versus first-observed vintage
  semantics per series.
- `0004_future_rows_counter`: records future forecast rows excluded by a
  source adapter.
- `0005_research_snapshot_history`: persists report HTML, macro-state JSON
  and metadata for the historical HTML archive.

Run migrations with the direct database URL:

```bash
export DATABASE_URL_DIRECT='postgresql://...direct-endpoint...'
alembic -c infra/migrations/alembic.ini upgrade head
```

The API and worker should use the pooled runtime `DATABASE_URL`.

After applying migration 0005, re-run infra/sql/roles.sql as the database
owner. The worker role needs SELECT, INSERT and DELETE on research_snapshot
and USAGE on its sequence so it can persist reports and enforce the 500-snapshot
retention limit. The API role does not need access to this archive table.


## Local execution

Install the packages from the repository root:

```bash
python3.12 -m venv .venv-worker
. .venv-worker/bin/activate
pip install -e "packages/mc-runtime[testing]"
pip install -e "packages/macro-engine[test,parquet]"
pip install -e "apps/worker[dev]"
```

Set `DATABASE_URL` and `FRED_API_KEY`. IMF is disabled by default and
requires both `ENABLE_IMF=true` and `IMF_SDMX_SUBSCRIPTION_KEY` after provider
licensing and access approval. The other legacy provider adapters are enabled by
default and use their current migrated implementations. Then:

```bash
python -m app.main sync-all
python -m app.main build-site
python -m http.server 8000 --directory site
```

Open `http://localhost:8000`.

To build from the database without fetching live data, run only
`python -m app.main build-site`.

## GitHub Actions configuration

The workflow is deliberately gated. Configure a GitHub Actions environment
named `research` with required reviewer approval and an appropriate deployment
branch policy. Store the dedicated research database URL as the environment
secret `RESEARCH_DATABASE_URL`, not as a repository-level or production
`DATABASE_URL`.

Pin the destination with these additional **environment-scoped variables**. Do
not define them only at repository scope:

| Variable (research environment) | Required | Purpose |
|---|---|---|
| `RESEARCH_DATABASE_HOST` | Yes | Exact DNS hostname of the isolated research database endpoint/branch |
| `RESEARCH_DATABASE_NAME` | Yes | Exact database name, ending in `_research` or `_staging` |
| `RESEARCH_ARCHIVE_LIMIT_BYTES` | No | Archive table budget; defaults to 134217728 bytes (128 MiB) |

The guard compares the URL hostname and database name against these independent
allowlist values, rejects IP/localhost targets and any role other than
`worker_rw`, then connects and verifies `current_database()` and `current_user`
from the PostgreSQL server, and requires the connection to report TLS/SSL enabled.
Use the unique hostname for the non-production branch/endpoint. A suffix and role
check alone do not prove environment isolation.
The workflow does not fall back to the production `DATABASE_URL` secret.

| Secret (research environment) | Required | Purpose |
|---|---|---|
| `RESEARCH_DATABASE_URL` | Yes | Dedicated, non-production PostgreSQL connection |
| `FRED_API_KEY` | For FRED ingestion | FRED/ALFRED API access |
| `IMF_SDMX_SUBSCRIPTION_KEY` | Only after approval | IMF SDMX access; secret presence alone does not enable IMF |

The workflow uses these repository variables:

| Variable | Default | Meaning |
|---|---|---|
| `ENABLE_SCHEDULED_RESEARCH_RUNS` | unset/false | Allows the weekday scheduled ingestion/build job to run |
| `IMF_PROVIDER_APPROVED` | unset/false | Explicitly approves IMF use after licensing and provider-access review |
| `MACRO_COCKPIT_NONCOMMERCIAL_SHOWCASE` | unset/false | Attests that the site is a non-commercial project/research showcase |
| `PAGES_PUBLICATION_APPROVED` | unset/false | Enables Pages deployment after data-rights review |
| `PUBLISH_RAW_SERIES` | unset/false | Enables raw provider-level series CSV/JSON exports |

The scheduled trigger is 07:15 Africa/Nairobi, Monday to Friday. GitHub schedules
run against the latest commit on the default branch. GitHub may disable scheduled
workflows in public repositories after 60 days without repository activity;
check the Actions settings if the schedule stops.

The manual workflow dispatch has two inputs:

- `run_ingestion`: fetch provider updates before building. For a manual run,
  `ingestion_source` defaults to `fred`; select one provider for a controlled
  test or `all` only when the full provider set is approved. Scheduled runs use
  the complete configured provider set.
- `publish`: deploy only when both Pages approval variables are true.

The build job uploads a 14-day preview artifact even when Pages publication is
not enabled. That artifact is not the historical archive. The durable report
archive is stored in PostgreSQL `research_snapshot` and rebuilt into the site
during every successful run. Each historical report entry includes the HTML report and a downloadable JSON file containing that run's macro state and build metadata.

## GitHub Pages restrictions and approval gate

GitHub Pages is intended for static project and research showcases. GitHub
explicitly says Pages must not be used as free hosting for an online business,
e-commerce site, or a website primarily providing commercial SaaS. Do not set
`MACRO_COCKPIT_NONCOMMERCIAL_SHOWCASE=true` for a paid TickFlow product or
commercial customer-facing SaaS. Use commercial hosting for that deployment.

Before setting `PAGES_PUBLICATION_APPROVED=true`, review the redistribution
terms for each provider and decide which derived reports and source values may
be publicly displayed. Raw series downloads remain disabled unless each
provider's rights have been checked. A Pages deployment requires the repository
Pages source to be set to **GitHub Actions** in Settings → Pages.

GitHub Pages deployment has a 1 GB published-site limit and a soft 100 GB/month
bandwidth limit. Keep the report archive bounded and monitor site size.

## Operational safeguards

- A failed provider run exits non-zero. The workflow will not build or deploy
  a new snapshot after a failed ingestion step.
- An empty database causes `build-site` to fail instead of publishing an empty
  dashboard.
- The static site is read-only. No credentials are sent to the browser.
- Do not add `.env`, API keys, provider caches, database dumps or private
  connection strings to the repository or Pages artifact.
- `PUBLISH_RAW_SERIES` must remain false until raw data redistribution is
  approved.
- The environment-scoped database host and name pins must refer to the isolated
  non-production endpoint, not just a database with a research-looking suffix.
- The 128 MiB research archive budget is independent of the whole-database
  storage limit and is checked before and after each build.
- The composite history export is explicitly labelled as latest-vintage
  history, not point-in-time backtest evidence.

## Production boundary

GitHub Actions and Pages here are for development, validation and a
non-commercial research preview. Do not make a free GitHub-hosted runner the
production data-processing backend for a paid TickFlow service. For a commercial
release, run scheduled ingestion on an appropriate managed scheduler/worker
and deploy the static frontend on commercial hosting. GitHub Actions can remain
the CI/CD mechanism.
