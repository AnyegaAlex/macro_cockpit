# TickMacros consolidation record

Date: 2026-12-03

Canonical repository: `/Users/alex/Desktop/macro_cockpit`
Canonical remote: `AnyegaAlex/macro_cockpit`

## Preservation completed

Before migration work, complete Git bundles were created for the canonical
repository and the legacy dashboard repository. The workspace archive also
preserves local ignored outputs, generated reports, Parquet feature stores,
the legacy cache, the empty refactor scaffold and the uncommitted requirements
change. No `.env` file or virtual environment was included.

Backup location:

`/Users/alex/Desktop/macro_cockpit_consolidation_backup_20261203`

The legacy repository's commit history is now reachable in the canonical
repository through:

- Branch: `archive/legacy-macro-minimal-dashboard`
- Tag: `legacy-macro-minimal-dashboard-history-2026-12-03`

The canonical working branch is
`consolidation/tickmacros-research-engine`. It is pushed to the canonical
remote and remains unmerged.

## File migration map

| Original source | Canonical destination | Treatment |
|---|---|---|
| `TickMacros/macro-minimal-dashboard/macro_cockpit_v2.py` | `packages/macro-engine/src/macro_engine/legacy_dashboard.py` | Copied as a compatibility engine; originals retained |
| `.../fisher_robustness.py` | `packages/macro-engine/research/experiments/fisher_robustness.py` | Copied as an exploratory research experiment |
| `.../h.py` | `packages/macro-engine/research/experiments/fisher_monthly_correlation.py` | Copied as an exploratory monthly correlation test; import path updated |
| `.../backtest_fisher.py` | `packages/macro-engine/research/legacy/backtest_fisher.py` | Copied and import path updated; not approved for production research |
| `.../backtest_reports/` | Local consolidation backup | Preserved outside the public repository pending provenance and licensing review |
| `.../macro_reports/` | Local consolidation backup | Preserved outside the public repository; includes historical reports and feature-store files |
| `.../.macro_cache/` | Local consolidation backup | Preserved locally; must not be published |
| `TickMacros/macro_cockpit/` | Not migrated | Inspection found 35 zero-byte files; no working implementation to absorb |
| `TickMacros/tests/` and `TickMacros/baseline/` | Not used as tests/baseline | Files were zero-byte placeholders, not executable tests or a valid baseline |

## Canonical components retained

The newer repository remains authoritative for:

- FRED/ALFRED vintage-aware ingestion.
- Immutable PostgreSQL observation storage.
- Ingestion-run tracking and validation.
- FastAPI read API.
- Database migrations and runtime roles.
- CI, backup and restore-drill foundations.

The older dashboard's six-provider catalogue and calculation/reporting code
are retained in the new macro-engine package as the first compatibility step.

## Corrections applied in the migrated engine

The copied engine includes these targeted changes, each covered by regression
tests:

1. `TOTRESNS` is declared monthly.
2. Falling USDJPY (yen strengthening) contributes negatively to the risk-on
   score.
3. Regime classification requires valid Growth and Inflation composites.
4. Unknown transformation names raise an error instead of silently falling
   back to level.
5. Live alerts are suppressed when the latest observation is stale or dated
   in the future.

These changes have not been applied to the preserved original source.

## Integrated ingestion and research path

The worker registry now includes six providers and 150 configured series:
FRED/ALFRED, Yahoo Finance, BIS, IMF, CFTC and OECD. The five non-FRED adapters
use the same validation and immutable PostgreSQL observation writer as FRED.
Their stored vintage is explicitly first_observed, meaning the UTC date
Macro Cockpit first retrieved the value. It is not claimed to be the source's
historical publication date.

The build-site path reads only the canonical PostgreSQL store. It filters
both observation and vintage dates by the requested as_of, selects the
latest eligible value for each observation date, and injects those series into
the migrated calculation and HTML renderer. The old compatibility CLI remains
available for legacy direct-fetch workflows, but it is not the publication
path and must not be used as a point-in-time backtest.

Derived composite history is labelled as latest-vintage history. A genuine
historical backtest must run calculations separately for an explicit historical
knowledge date and use only values then available.

## Static outputs and automation

The worker exports macro-state, provider-health and composite-history JSON,
plus a derived composite-history CSV. Raw provider-level series exports remain
disabled by default. Timestamped HTML reports and matching macro-state JSON
snapshots are stored in research_snapshot; the publisher retains and
materialises the newest 500 reports and provides historical HTML/JSON links.
The worker database role requires SELECT, INSERT and DELETE on that table,
plus USAGE on its sequence; apply the updated infra/sql/roles.sql after
migration 0005.

An opt-in weekday GitHub Actions workflow now exists for provider ingestion,
static build, preview artifact upload and a separately gated Pages deployment.
It is not running in production: the schedule remains disabled until
ENABLE_SCHEDULED_RESEARCH_RUNS=true, and Pages remains disabled until the
non-commercial showcase and publication approval variables are deliberately
set. Required repository secrets, default-branch workflow activation, Pages
configuration, provider redistribution rights and data-quality review remain
outstanding.

---

## Local PostgreSQL 16 integration validation

Date: 2026-12-03

The ingestion, API and archive tests were run against a temporary PostgreSQL
16.16 container. It was bound to 127.0.0.1 only, used the disposable
cockpit_test database, and had no persistent host volume. It was not connected
to the production Neon database.

| Test group | Result |
|---|---:|
| Worker suite, including vintage ingestion, provider adapters and archive persistence | 57 passed |
| API suite | 24 passed |
| Shared runtime suite | 10 passed |
| Macro-engine suite | 6 passed |
| Dedicated archive test | 2 passed |

The archive test verified a fresh migration to schema 0005, safe report-path
validation, persistence of two distinct timestamped HTML reports, historical
index reconstruction and their matching downloadable JSON state snapshots.
The worker and API test fixtures both reset the schema from base and migrate
back to head; the API suite therefore exercised a full downgrade from 0005
and recreation through 0005.

The updated infra/sql/roles.sql was applied to the disposable database.
worker_rw successfully inserted and deleted a research_snapshot row using
the generated sequence. api_rw was denied SELECT on research_snapshot as
intended.

Ruff lint and formatting passed for the API and worker using their own
pyproject configurations. Strict mypy passed for both the worker and API.
The first API check was a cold analysis of 980 modules and completed with zero
errors in 48.1 seconds. The exact CI command was then rerun with its populated
cache and completed with zero errors in 0.67 seconds across 21 API source and
test files. Strict mode and the Pydantic plugin were retained without
relaxation.

The container and downloaded PostgreSQL 16 image were removed after
validation. No migration was applied to a production database. The statement
that no code was committed or pushed refers to the point when PostgreSQL
integration validation finished; the API typing check was completed afterward.
