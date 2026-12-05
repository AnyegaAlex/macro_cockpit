# Static research site and GitHub Actions runbook

## Components

- `apps/worker sync-all`: runs FRED/ALFRED and the configured Yahoo Finance, BIS, IMF, CFTC and OECD adapters.
- `apps/worker build-site`: reads the canonical PostgreSQL observation store, builds the migrated macro report, exports derived research outputs, persists report snapshots and reconstructs the report archive.
- `site/`: static HTML, CSS and JavaScript frontend. Generated `site/data/` and `site/reports/` are build outputs and are not committed.
- `.github/workflows/ingest-and-publish.yml`: manual research build, gated scheduled workflow and Pages deployment.

## Dashboard behaviour and accessibility

The browser dashboard is implemented in `site/index.html`, `site/assets/site.css`
and `site/assets/app.js`. It reads the static JSON/CSV outputs produced by the
publisher; provider requests and database access remain server-side. The page
provides a skip link, landmark navigation, accessible table headers, a data-table
alternative for the composite chart, explicit snapshot failure states and a
`noscript` panel with direct links to the latest report and snapshot exports.

The top-bar status is a polite live region. Dynamic data containers expose
`aria-busy` during initial loading. Provider health uses textual states as well
as colour. If any of the five required JSON snapshot files fails to load, the
current `Promise.all` loader displays an unavailable state for the dashboard
rather than presenting a partial snapshot.

The historical chart's data table contains the exact plotted observation dates
and standardised composite values. The indicator table defines change as the
move from the previous available observation, with units dependent on the
indicator, and defines its Z-score as a rolling five-year measure of the
transformed series. Alert exports do not currently carry a fired-at timestamp;
the dashboard displays the affected series without implying a timestamp.

See [dashboard accessibility and state behaviour](../dashboard/accessibility-and-state.md)
for implementation details and the verification commands. Run the focused
markup tests, JavaScript syntax check and dashboard rendering tests after changes
to the static dashboard.

## Data rights and public publication gate

The static publisher resolves citations and rights from `packages/series-registry/rights.json` for the series actually included in the snapshot. It writes `data/source_attribution.json`, `data/publication_rights.json`, and rights/citation metadata into the macro-state, provider-health and composite-history outputs. Generated reports include a Data Sources and Citations section. The composite-history CSV has a companion `composites_history_metadata.json` file.

Raw provider-level CSV/JSON export fails unless every included series has explicit publication approval and recorded evidence in the registry. Before persisting the data-bearing preview artifact, the workflow checks `data/publication_rights.json`. Because this repository is public and GitHub artifacts are available to repository readers, unresolved rights cause the preview upload to be skipped. A scheduled run or manual `publish=true` request fails when clearance is absent. The GitHub Pages deployment job performs a second check before it uploads the Pages artifact. Missing, incomplete or blocked manifests fail closed. With the current audited rights registry, no data-bearing workflow artifact or public deployment is cleared until permissions are reviewed and recorded.

This is a publication, workflow-artifact and raw-export gate. It does not approve or block provider API access, automated collection, database storage, cache retention or internal processing. Those uses need separate provider-specific rights review. Do not interpret a successful research build or source citation as permission.

See [source-rights audit](../licensing/source-rights-audit.md) and [rights registry and publication enforcement](../licensing/rights-registry.md) for current findings and the approval evidence format.

## Database migrations

Apply the current Alembic head before using the worker or publisher. The current migration sequence is 0001 through 0006:

- `0001_init_schema`: initial schema.
- `0002_partition_observations`: partitions the observation table by observation date.
- `0003_vintage_method`: records provider-native versus first-observed vintage semantics.
- `0004_future_rows_counter`: records future forecast rows excluded by source adapters.
- `0005_research_snapshot_history`: persists report HTML, macro-state JSON and metadata for the historical report archive.
- `0006_ingestion_checkpoints`: adds durable batch/checkpoint support for incremental ingestion.

Run migrations with the direct database URL:

```bash
export DATABASE_URL_DIRECT='postgresql://...direct-endpoint...'
alembic -c infra/migrations/alembic.ini upgrade head
```

Use pooled runtime URLs for API and worker connections. After migrations that change runtime table permissions, apply the current `infra/sql/roles.sql` as the database owner. The worker needs its documented ingestion and archive permissions; the API remains read-only.

## Local execution

Install from the repository root:

```bash
python3.12 -m venv .venv-worker
. .venv-worker/bin/activate
pip install -e "packages/mc-runtime[testing]"
pip install -e "packages/macro-engine[test,parquet]"
pip install -e "apps/worker[dev]"
```

Set `WORKER_DATABASE_URL` (or the compatibility fallback `DATABASE_URL`) and the required provider credentials. IMF remains disabled unless `ENABLE_IMF=true` and `IMF_SDMX_SUBSCRIPTION_KEY` are both configured after provider-access and licensing approval.

Run commands from `apps/worker`:

```bash
cd apps/worker
python -m app.main --help
python -m app.main sync-fred --series DGS5 --series DGS10
python -m app.main sync-fred --series DFF
python -m app.main sync-all --source yahoo
python -m app.main build-site
python -m app.main cost-check
```

Ingestion commands write to the configured database. Use a disposable or explicitly approved non-production database for development and validation. To build without contacting providers, run only `build-site`.

## GitHub Actions configuration

The workflow uses a GitHub Actions environment named `research`. Configure the environment with required protection rules and the following environment-scoped settings:

| Variable | Required | Purpose |
|---|---|---|
| `RESEARCH_DATABASE_HOST` | Yes | Exact DNS hostname of the isolated research database endpoint/branch |
| `RESEARCH_DATABASE_NAME` | Yes | Exact database name, ending in `_research` or `_staging` |
| `RESEARCH_ARCHIVE_LIMIT_BYTES` | No | Archive table budget; defaults to 134217728 bytes (128 MiB) |

| Secret | Required | Purpose |
|---|---|---|
| `RESEARCH_DATABASE_URL` | Yes | Dedicated research database connection |
| `FRED_API_KEY` | For FRED ingestion | FRED/ALFRED API access |
| `IMF_SDMX_SUBSCRIPTION_KEY` | Only after approval | IMF SDMX credential; credential presence alone does not enable IMF |

The database guard checks the configured hostname and database name against the URL, rejects localhost/IP targets and roles other than `worker_rw`, verifies the connected database and role, and requires TLS. The workflow does not fall back to a production `DATABASE_URL` secret.

## Workflow triggers and controls

The scheduled trigger is daily at 07:15 Africa/Nairobi. The build job runs for scheduled events only when `ENABLE_SCHEDULED_RESEARCH_RUNS=true`. In the current workflow, a scheduled build runs `python -m app.main sync-all` before the site build. There is no separate scheduled-ingestion input or `ENABLE_SCHEDULED_INGESTION` check in this workflow.

Manual dispatch inputs:

| Input | Default | Behaviour |
|---|---|---|
| `run_ingestion` | `false` | Fetch provider updates before building when true |
| `ingestion_source` | `fred` | Selects `fred`, `yahoo`, `bis`, `cftc`, `oecd` or `all` |
| `fred_series_scope` | `all_fred_series` | FRED-only scope: all FRED series, DGS5/DGS10, or DFF |
| `publish` | `false` | Requests the Pages deployment after a successful manual build |

For a controlled FRED run, set `run_ingestion=true`, `ingestion_source=fred`, and choose the intended FRED scope. Keep `publish=false` unless publication has been separately reviewed and explicitly approved. The `dgs5_dgs10` and `dff` scopes are manual controls; scheduled `sync-all` is not limited by them.

The build job checks database and archive budgets before and after building. A 14-day data-bearing preview artifact is uploaded only when the source-rights manifest has cleared every included series. If rights are unresolved, a manual non-publishing build may succeed without an artifact; scheduled and requested public publication fail closed. The preview artifact is not the durable report archive: report HTML, macro-state JSON and build metadata are persisted in `research_snapshot`, then reconstructed into the site. Those underlying storage/retention activities remain subject to provider terms and are not cleared by the public publication gate.

## Publication boundary and important workflow limitation

The current workflow's deploy condition is:

- Manual dispatch: build succeeded and `publish=true`.
- Scheduled event: build succeeded and `ENABLE_SCHEDULED_RESEARCH_RUNS=true`.

The workflow YAML does **not** currently enforce separate Pages approval variables such as `PAGES_PUBLICATION_APPROVED` or `MACRO_COCKPIT_NONCOMMERCIAL_SHOWCASE`. Those names must not be treated as an effective technical deployment gate. This is a documentation and operational warning, not a code change in this documentation update.

Keep scheduled research runs disabled and manual `publish=false` until publication controls, source redistribution rights and the intended hosting model have been reviewed. GitHub Pages is suitable for a non-commercial project/research showcase, not a commercial SaaS or online business. Use commercial hosting for a commercial deployment.

Raw provider-level CSV/JSON exports are disabled by default. Do not enable them until redistribution rights have been reviewed for each source. Derived composites and reports can also be subject to provider terms.

## Operational safeguards

- A failed provider run exits non-zero; the workflow does not build or publish a new snapshot after failed ingestion.
- An empty database causes the site build to fail rather than publishing an empty dashboard.
- The static site is read-only; credentials are not sent to the browser.
- Never commit `.env` files, API keys, private connection strings, database dumps or provider caches.
- Preserve the environment-scoped research database host/name pins and verify the actual endpoint before running ingestion.
- The research archive budget is separate from the whole-database storage limit and is checked before and after each build.
- The composite history export is latest-vintage history, not point-in-time backtest evidence.

## Commercial production boundary

GitHub Actions and Pages are currently configured as research and validation infrastructure. Do not use a free GitHub-hosted runner as the production data-processing backend for a paid TickFlow service. For commercial release, use an appropriate managed scheduler/worker and commercial hosting. GitHub Actions can remain the CI/CD mechanism.
