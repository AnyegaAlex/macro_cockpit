# Data model

Schema version: migrations 0001 through 0005.

## Tables

| Table | Purpose | Mutable |
|---|---|---|
| `source` | One row per data provider. Synced from `series.json`. | yes |
| `series` | One row per tracked series. Synced from `series.json`. `first_obs` and `last_obs` are refreshed after each insert. | yes |
| `ingestion_run` | One row per worker run, with counters, status, error text, and per series detail (jsonb). | yes, while running |
| `observation` | Values keyed by `(series_id, obs_date, vintage_date)`. | no |
| `research_snapshot` | Timestamped HTML report, macro-state JSON and build metadata. | append-only; older rows pruned beyond the newest 500 |

## observation

| Column | Type | Meaning |
|---|---|---|
| `series_id` | text | Internal id, for example `fred.PAYEMS`. Foreign key to `series`. |
| `obs_date` | date | Period the value describes. Partition key. |
| `vintage_date` | date | Provider-native revision date for provider-vintage series (currently FRED/ALFRED), or UTC system first-observed date for first-observed series. |
| `value` | numeric | The value. Missing values are not stored. |
| `ingestion_run_id` | bigint | Run that inserted the row. Foreign key to `ingestion_run`. |

Primary key: `(series_id, obs_date, vintage_date)`. BRIN index on `obs_date` (32 pages per range).

Partitions by `obs_date`: `observation_hist` (before 2000-01-01), then `observation_2000` through
`observation_2035`. An insert outside that range fails. Add a year with
`SELECT create_observation_partition(<year>)`.

Immutability: a row trigger raises on UPDATE and DELETE. `TRUNCATE` and `DROP TABLE` are not blocked;
they require table ownership, which the runtime roles do not have.

## Vintage read

The value of one observation as known on date `A` is the row with the largest `vintage_date <= A`.
For a whole series:

```sql
SELECT DISTINCT ON (obs_date) obs_date, vintage_date, value
FROM observation
WHERE series_id = :series_id AND vintage_date <= :as_of
ORDER BY obs_date, vintage_date DESC;
```

An observation with no vintage on or before `A` is absent from the result.

## Roles

| Role | observation | series, source, ingestion_run |
|---|---|---|
| owner (Neon owner) | full, used for migrations only | full |
| `worker_rw` | SELECT, INSERT | SELECT, INSERT, UPDATE |
| `api_rw` | SELECT | SELECT |

Roles are created by `infra/sql/roles.sql`, not by migrations, because they need passwords.

## Known limits

- A value that a source later withdraws is not represented. The last stored vintage stays visible.
- Values reported as missing by the source (FRED ".") are dropped and counted in
  `ingestion_run.rows_skipped_missing`.
- `series_id` is a text key. At about 640 000 rows this costs more index space than a surrogate key.
  Revisit if storage nears the free tier limit.


## research_snapshot

Migration 0005 adds an archive table containing the generated HTML report,
the corresponding macro-state JSON and build metadata. Each timestamped report
path is unique. The publisher keeps the newest 500 snapshots, materialises
their HTML under site/reports/, and writes the corresponding JSON downloads
under site/data/snapshots/. GitHub Actions artifacts are temporary previews,
not the historical source of truth.
