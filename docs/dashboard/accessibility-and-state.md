# Static dashboard accessibility and state behaviour

The static research dashboard is served from `site/index.html`, with presentation
in `site/assets/site.css` and data rendering in `site/assets/app.js`. The browser
loads published JSON snapshots; it does not connect to the provider APIs or the
research database.

## Navigation and document structure

- A keyboard-visible skip link moves focus to `main#main-content`.
- The primary navigation links to real section landmarks. The active section is
  exposed with `aria-current="location"` where `IntersectionObserver` is available.
- Each top-level research section has a heading referenced by `aria-labelledby`.
  The side-by-side indicator and alert panels are separate sections, not an
  unnamed section containing multiple peer headings.
- Tables use scoped column or row headers. The indicator table explains that
  change is measured against the previous available observation, that units vary
  by indicator, and that Z-score is based on a rolling five-year transformed
  series.
- Observation, knowledge and snapshot-generation dates use `<time>` elements
  where rendered. Provider observation dates are dates, not assumed publication
  timestamps.

## Asynchronous loading and failures

The top-bar snapshot status is a concise polite live region. Data containers
expose `aria-busy` while the published JSON files are loading. A successful
snapshot replaces the initial loading content. When any required JSON fetch
fails, the page switches its dynamic panels to an explicit unavailable state
rather than leaving them indefinitely labelled as loading.

The current loader uses `Promise.all` for the five required snapshot files. A
failure in any one of them makes the dashboard snapshot unavailable, even if
some of the other files loaded successfully. This is an intentional all-required-
files behaviour for this version, not per-panel partial loading.

Provider cards distinguish available, stale, degraded, failed, paused, running,
and not-yet-run states through both text and colour. Do not use colour alone to
communicate provider health.

The current alert export contains rule tier, title, description, message and
fired-series details. It does not contain an alert-fired timestamp. The page
therefore identifies affected series but does not invent an alert time.

## Charts and data alternatives

The historical SVG chart has a descriptive accessible name and description. A
collapsible, keyboard-operable data table exposes the plotted observation dates
and values without requiring users to interpret the graphic. The values are
standardised composite readings expressed in standard deviations. The existing
history-basis text explains the vintage selection rule and reminds readers that
latest-vintage history is not point-in-time backtest evidence.

## JavaScript-disabled access

A `<noscript>` panel explains that the interactive dashboard requires JavaScript
and provides direct links to the latest report and published JSON/CSV exports.
This is a direct-access fallback, not a second fully rendered dashboard.

## Safe rendering

Dynamic text inserted into HTML is escaped by the `safe()` helper. Dates and
report paths are escaped before insertion into text or attributes; archive paths
are constrained to their expected `reports/` or `data/` prefixes and reject
parent-directory segments. Keep these controls in place when adding new dynamic
fields. Prefer `textContent` when HTML markup is not required. Do not render
provider-controlled strings as raw HTML.

## Verification

The static markup and accessibility contract tests live in
`apps/worker/tests/test_dashboard_accessibility.py`:

```bash
pytest -q apps/worker/tests/test_dashboard_accessibility.py
node --check site/assets/app.js
node --test site/tests/dashboard.test.js
```

The Python tests check landmark targets, live status regions, busy-state hooks, table
header scope, chart data alternatives, no-script access and focus styling. The Node
tests exercise successful rendering and the failed-snapshot state using a small DOM mock.
Both test sets run in the repository CI workflow. They do not replace keyboard, screen-reader, responsive
layout or browser testing. Those checks should be repeated after material UI
changes.


## Provider attribution and publication rights

Provider cards keep ingestion freshness and legal/data-use rights as separate statuses. An available or fresh provider is not necessarily cleared for public display or redistribution. Each card exposes the provider's commercial-use and redistribution conditions, citation requirement, official terms link and the per-series citations included in the current snapshot. A citation marked incomplete is not presented as a complete attribution.

The page reads this information from `data/provider_health.json`. The full provenance is available in `data/source_attribution.json`, while `data/publication_rights.json` contains the release decision used by the GitHub Pages deployment gate. The snapshot's derived values and composite lineage are also included in the macro-state and history exports.
