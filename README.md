# Macro Cockpit

Macro Cockpit is a point-in-time macro data and research platform. It combines a vintage-aware PostgreSQL observation store, provider ingestion workers, a read API, and a static research publisher.

The core data distinction is between **observation date** (the period a value describes) and **vintage date** (when that value became available to the system). This allows historical queries to exclude information that was not yet known at the requested date. The strength of that historical claim depends on the provider's vintage semantics; see [Vintage and availability semantics](docs/architecture/vintage-semantics.md).

## Project status

The canonical implementation is on `main`. The current repository contains:

- A canonical PostgreSQL schema with immutable observation rows, ingestion checkpoints and run/batch tracking.
- Six configured provider integrations: FRED/ALFRED, Yahoo Finance, BIS, IMF, CFTC and OECD. IMF remains explicitly gated by provider approval and credentials.
- A FRED/ALFRED adapter that preserves provider vintage dates, uses bounded vintage batches, and supports controlled DGS5/DGS10 and DFF ingestion scopes.
- A CFTC adapter that identifies markets by contract code, combines historical market-name variants, and reconciles paginated responses before accepting the provider fetch.
- A Yahoo Finance adapter that uses exchange-local trading dates, deduplicates same-session timestamps, requests ten years of daily history and enforces a minimum five-year rolling-window sample.
- A migrated macro research engine and a static, read-only research site built from the canonical observation store, with accessible chart data, explicit loading/failure states and direct export access.
- GitHub Actions workflows for CI, controlled research builds, backups and operational checks.

**Production validation is incremental.** DGS5 and DGS10 have completed a controlled production ingestion and independent database verification. The DFF initial-vintage partitioning implementation is merged and CI-validated; its controlled production run and post-run database verification are still pending. Do not interpret this status as approval to run every provider together.

The scheduled research workflow is gated by the `ENABLE_SCHEDULED_RESEARCH_RUNS` repository variable. When enabled, the scheduled path runs `sync-all`, builds the site and follows the workflow's Pages deployment condition. Keep it disabled until the non-production database target, provider permissions, data quality and publication rights have been reviewed. Manual ingestion and publication are separate explicit workflow inputs. A requested public deployment or data-bearing preview artifact is also subject to the versioned source-rights gate.

## Architecture

| Path | Responsibility |
|---|---|
| `apps/worker` | Ingestion CLI, provider adapters, validation, persistence and static-site build |
| `apps/api` | FastAPI read API for canonical series observations |
| `packages/mc-runtime` | Shared database, logging, Sentry and test utilities |
| `packages/series-registry` | Canonical source and series manifest |
| `packages/macro-engine` | Migrated macro calculations and legacy dashboard compatibility |
| `infra/migrations` | Alembic schema migrations |
| `infra/sql` | Runtime database roles and grants |
| `scripts/ops` | Backup and restore-drill scripts |
| `site` | Static HTML, CSS and JavaScript frontend; generated data and reports are build outputs; dashboard behaviour is documented in `docs/dashboard/` |
| `docs` | Architecture, source behaviour, migration records and operator runbooks |

### Data flow

1. The series registry defines providers, source codes, units, frequencies and vintage methods.
2. A worker fetches provider data and validates the response before persistence.
3. The ingestion pipeline writes observations and updates batch/run/checkpoint state transactionally.
4. The API reads the canonical store using an explicit `as_of` knowledge date.
5. The publisher builds static research outputs from the database, not by fetching providers in the browser.

The database observation key is `(series_id, obs_date, vintage_date)`. Existing observation rows are immutable: a revision is represented by a new vintage row, not an update.

## Vintage and availability model

- **Provider-native vintage:** FRED/ALFRED uses the source's vintage date. This is the currently implemented source-native revision history.
- **First observed:** Yahoo Finance, BIS, IMF, CFTC and OECD currently use the UTC date Macro Cockpit first retrieves a value. This is a system retrieval date, not a verified provider publication or historical revision date.
- **Research output:** The published composite history is labelled latest-vintage history. It is not, by itself, evidence of a point-in-time backtest. A historical backtest must rebuild calculations for an explicit historical knowledge date.

Read [the full vintage semantics](docs/architecture/vintage-semantics.md) before interpreting historical results.

## Providers and ingestion

The registry currently defines six sources. Provider availability, permissions and data quality are not equivalent:

| Provider | Adapter / status note | Vintage treatment |
|---|---|---|
| FRED / ALFRED | Native FRED worker | Provider vintage |
| Yahoo Finance | Ten-year daily history, exchange-local session dates and duplicate-session handling; controlled production validation pending | First observed |
| BIS | 2,000-observation SDMX request, explicit missing-status handling, weekday normalization, strict response reconciliation and 1,260-session minimum; production validation and commercial approval pending | First observed |
| IMF | Migrated adapter; explicit enablement and access approval required | First observed |
| CFTC | Contract-code identity, market-name history consolidation and count-reconciled pagination; controlled production validation pending | First observed |
| OECD | Migrated adapter | First observed |

FRED-specific retrieval details, including DGS5/DGS10 batching and DFF's exceptional first vintage, are documented in [FRED / ALFRED source notes](docs/sources/fred.md). CFTC contract identity, historical name changes, completeness checks and point-in-time limitations are documented in [CFTC source notes](docs/sources/cftc.md). Yahoo chart coverage, exchange-local date handling, cache behaviour and first-observed limitations are documented in [Yahoo Finance source notes](docs/sources/yahoo.md). BIS SDMX parsing, calendar normalization, source-methodology limitations and licensing status are documented in [BIS source notes](docs/sources/bis.md).

## Local development

Requirements: Python 3.12 and PostgreSQL for local integration tests. Use a disposable database whose name contains `test`; test fixtures reset its schema.

Install the worker and research engine from the repository root:

```bash
python3.12 -m venv .venv-worker
. .venv-worker/bin/activate
pip install -e "packages/mc-runtime[testing]"
pip install -e "packages/macro-engine[test,parquet]"
pip install -e "apps/worker[dev]"
```

Set the worker's `WORKER_DATABASE_URL` (or the documented compatibility fallback `DATABASE_URL`) and any required provider credentials in your local environment. Do not commit `.env` files or secrets.

Run worker commands from the worker package directory:

```bash
cd apps/worker
python -m app.main --help
python -m app.main sync-fred --series DGS5 --series DGS10
python -m app.main sync-fred --series DFF
python -m app.main sync-all --source yahoo
python -m app.main build-site
python -m app.main cost-check
```

The examples above perform real provider/database operations when configured. Use a disposable or explicitly approved non-production database for tests. Do not run ingestion against production as a development check.

For the API, install its dependencies separately and run it from `apps/api`; both API and worker use a top-level Python package named `app`, so keep their virtual environments and working directories separate.

## GitHub Actions

The primary research workflow is [`.github/workflows/ingest-and-publish.yml`](.github/workflows/ingest-and-publish.yml).

- Manual dispatch defaults to `run_ingestion=false` and `publish=false`.
- Manual provider choices include FRED, Yahoo, BIS, CFTC, OECD and all configured providers. FRED has separate `all_fred_series`, `dgs5_dgs10` and `dff` scopes.
- The scheduled trigger runs daily at 07:15 Africa/Nairobi when `ENABLE_SCHEDULED_RESEARCH_RUNS=true`. In the current workflow, that scheduled path runs `sync-all` before building.
- A successful manual run publishes only when `publish=true`; scheduled publication follows the scheduled workflow condition.

The workflow's database guard expects an isolated research database endpoint and the `RESEARCH_DATABASE_URL`, `RESEARCH_DATABASE_HOST` and `RESEARCH_DATABASE_NAME` configuration described in [the Actions runbook](docs/runbook/static-site-and-actions.md).

**Publication warning:** the current workflow's deploy condition is controlled by the manual `publish` input or the scheduled-run gate. Do not assume that documentation-only approval variables enforce a deployment block. Keep publication disabled until provider redistribution rights, the intended audience and hosting terms have been reviewed. GitHub Pages is for a non-commercial project/research showcase, not a commercial SaaS deployment.

## Documentation

- [Data model](docs/architecture/data-model.md)
- [Vintage and availability semantics](docs/architecture/vintage-semantics.md)
- [Dashboard accessibility and state behaviour](docs/dashboard/accessibility-and-state.md)
- [FRED / ALFRED source behaviour](docs/sources/fred.md)
- [Yahoo Finance source behaviour](docs/sources/yahoo.md)
- [BIS source behaviour](docs/sources/bis.md)
- [CFTC source behaviour](docs/sources/cftc.md)
- [OECD source behaviour](docs/sources/oecd.md)
- [IMF source behaviour](docs/sources/imf.md)
- [Data attribution, licensing and redistribution audit](docs/licensing/source-rights-audit.md)
- [Source rights registry and publication enforcement](docs/licensing/rights-registry.md)
- [Machine-readable rights registry](packages/series-registry/rights.json)
- [Operator runbook](docs/runbook/README.md)
- [Static research site and GitHub Actions runbook](docs/runbook/static-site-and-actions.md)
- [TickMacros consolidation record](docs/migration/tickmacros-consolidation.md)
- [Macro Engine compatibility package](packages/macro-engine/README.md)

## Data rights and attribution

Source attribution, dataset ownership, commercial-use conditions and redistribution permission are tracked separately in `packages/series-registry/rights.json`. The current audit has not cleared any configured provider for public or commercial redistribution. The Pages deployment, data-bearing Actions preview artifact and raw series exports fail closed while the required permissions are unresolved. This does not clear provider API access, database storage, cache retention or internal processing. Read the [source-rights audit](docs/licensing/source-rights-audit.md) and [rights registry enforcement guide](docs/licensing/rights-registry.md) before enabling public exports or commercial publication.

## Operational invariants

- Never update or delete an observation to represent a revision. Insert a new vintage.
- Every point-in-time read must constrain `vintage_date <= as_of`; research publishers also constrain `obs_date <= as_of`.
- Preserve provider vintage attribution. Do not substitute retrieval dates for source publication dates.
- Do not reset ingestion cursors or delete observations to recover from a failed run.
- Use the dedicated least-privilege API and worker roles. Use direct owner credentials only for administrative operations and migrations.
- Keep raw provider-level exports disabled until redistribution rights have been reviewed.
- Never commit API keys, connection strings, database dumps, provider caches or private runtime artifacts.
