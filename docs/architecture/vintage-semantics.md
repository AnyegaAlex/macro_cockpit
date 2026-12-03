# Vintage and availability semantics

Macro Cockpit distinguishes the date an economic or market observation describes
from the date the system first knew a particular value.

## Provider-native vintage

FRED observations use ALFRED's `realtime_start` field as `vintage_date`.
The same observation date can have several values, each with a different
provider vintage. These rows are retained in the immutable `observation`
table. An `as_of` query selects only vintages known on or before the requested
date.

This is the only provider-native revision history currently implemented in
the expanded ingestion path.

## First observed by Macro Cockpit

The migrated Yahoo Finance, BIS, IMF, CFTC and OECD adapters do not currently
supply a complete, trustworthy revision-date history through the legacy
provider interface. Their `vintage_date` is therefore the UTC date when
Macro Cockpit first retrieves a value.

The `series.vintage_method` column records this distinction:

- `provider`: source-native revision/vintage date, currently FRED/ALFRED.
- `first_observed`: system first-observed date, used by the other adapters.

For first-observed series, ingestion inserts a row only when its value differs
from the latest stored value for that observation date. If a value changes
again on the same calendar day, the date-only schema cannot represent an
intraday revision. The first value stored for that day is retained; a changed
value can be added on a later date. Do not interpret these rows as provider
publication dates.

IMF WEO observations dated in the future are treated as forecasts, skipped
from the realised-observation store, and counted in
`ingestion_run.rows_skipped_future`. Forecast distributions will need a
separate model if the product is to expose them.

## Static research output

The static publisher reads observations with both constraints:

- `vintage_date <= as_of`
- `obs_date <= as_of`

For each series and observation date, it selects the latest eligible vintage.
The exported composite chart is labelled **latest vintage currently available
for each observation date**. It is useful for historical context, but it is
not itself a point-in-time backtest. Backtests must request an explicit
historical `as_of` date and use the matching point-in-time observations.

## Provenance carried to exports

The latest-series export (when explicitly enabled) carries the canonical
series ID, source ID and code, observation date, vintage date, vintage method,
unit, frequency, value, age and freshness classification. The provider-health
export reports counts by source and freshness.

Raw provider-level CSV/JSON publication is disabled by default. Derived
composites and HTML reports can also be subject to source-specific licensing
conditions, so public deployment requires a separate rights review.

## Durable report archive

Each successful static build stores its generated HTML report, macro-state
JSON and build metadata in `research_snapshot`. The archive is reconstructed
from that table into `site/reports/` and `site/data/snapshots/` at publish time, retaining the latest
500 report snapshots. The report index links to both the HTML report and its
downloadable JSON state snapshot. This is the durable report source; Actions
artifacts are only short-lived previews.
