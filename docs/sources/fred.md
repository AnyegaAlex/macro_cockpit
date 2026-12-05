# Source: FRED / ALFRED

Adapter: `apps/worker/app/sources/fred.py`.

FRED/ALFRED is the canonical provider-native vintage source. The adapter uses the FRED `series/vintagedates` endpoint to discover actual vintage dates and `series/observations` with `output_type=3` to retrieve new and revised observations for those vintages.

## General retrieval strategy

1. Enumerate the series' vintage dates in ascending order, paging the vintage-date endpoint and validating its dates and reported count.
2. Compare discovered dates with the last successfully committed `last_vintage_date` cursor. Only newer vintages are scheduled.
3. Create bounded parent batches. The normal maximum is 20 vintage dates per observations request. DFF is deliberately single-vintage; its initial vintage receives a special partitioned fetch described below.
4. Request observations with the exact selected `vintage_dates` and `output_type=3`. Page each response independently.
5. Convert FRED's wide vintage matrix columns (for example `SERIES_ID_YYYYMMDD`) into canonical rows with the exact date suffix as `vintage_date`.
6. Validate the response, normalize values and preserve the source vintage before handing the complete parent batch to the ingestion pipeline.

The adapter does not use broad real-time date windows to manufacture vintage dates. FRED's real-time boundary behaviour can clip earlier-known values and produce misleading attribution.

## Series-specific execution

| Series | Vintage batching | Observation pagination | Special handling |
|---|---|---|---|
| DGS5, DGS10 | Bounded multi-vintage batches, up to 20 vintages | 1,000 rows per page | Sparse `output_type=3` responses may end with a correctly offset empty page before FRED's reported full-series count; this is accepted only for these series after rows have been returned and the response offset matches the request. |
| DFF | One vintage per parent batch | 1,000 rows per page | The first vintage, `2005-06-28`, is fetched in annual observation-date partitions. All partitions are combined before the original parent batch is returned. |
| Other FRED series | Bounded multi-vintage batches, up to 20 vintages | Configured page limit, up to 100,000 | Standard wide-matrix normalization and pagination. |

DGS5/DGS10 use the same parent-batch persistence and cursor mechanism as other FRED series. The series-specific page and sparse-response handling does not alter their vintage attribution.

## DFF initial-vintage partitioning

The initial DFF vintage is unusually large and previously timed out as a single observations request. Only this exact vintage is partitioned:

- Vintage: `2005-06-28`.
- Observation-date coverage: `1954-07-01` through `2005-06-28`.
- Partitioning: calendar-year windows, including partial first and final years (52 windows in total).
- Each request retains `series_id=DFF`, `output_type=3` and the exact `vintage_dates=2005-06-28`.
- Later DFF vintages remain on the ordinary single-vintage request path.

The partitions are an internal fetch strategy, not separate ingestion batches. The adapter collects and validates every page in every annual window before returning one combined result under the existing parent batch key:

```text
fred-vintages:2005-06-28:2005-06-28
```

The ingestion pipeline therefore sees one parent batch. Its observations, successful batch status and cursor advancement are committed through the existing transaction. If any partition fails, no partial result is returned for persistence; the parent batch fails and can be retried without advancing the cursor.

## Validation and failure behaviour

| Condition | Handling |
|---|---|
| Vintage-date response is malformed or its count changes while paging | Fail the series; do not persist incomplete history. |
| Observation count changes between pages, page offsets are inconsistent, or a required page is missing | Fail the parent batch. |
| DFF partition contains a row outside its observation-date bounds or with the wrong vintage | Fail the complete initial-vintage parent batch. |
| Duplicate `(obs_date, vintage_date)` keys appear across DFF partitions | Fail the complete parent batch. |
| FRED returns `.` for a missing value | Skip the row and increment the missing-value counter. |
| A stored key is returned with a different value | Raise `VintageConflictError`; never overwrite the existing observation. |
| HTTP 429, 5xx or transport failure | Retry according to the adapter's bounded retry policy; a final failure leaves the batch eligible for retry. |
| Other HTTP 4xx | Fail without retry; include the provider error detail without exposing the API key. |

A failed parent batch must not advance the series cursor or leave partial observations from that batch.

## Operational scopes

The manual research workflow supports these FRED scopes:

- `all_fred_series`: the normal complete FRED registry selection.
- `dgs5_dgs10`: only DGS5 and DGS10.
- `dff`: only DFF.

These scopes are for controlled operations. The scheduled `sync-all` path is not restricted to one of these manual scopes. See [the Actions runbook](../runbook/static-site-and-actions.md).

## Fixtures and tests

FRED fixtures under `apps/worker/tests/fixtures/fred/` are synthetic normalized response examples, not recordings of live provider payloads. Tests cover vintage discovery, bounded batching, wide-matrix normalization, pagination, retry behaviour, malformed responses, DGS sparse-page handling and DFF partition atomicity.

## Attribution, licensing and use restrictions

FRED rights are not uniform across series. Use the per-series suggested citation and original-source note. The current configured set has 83 series. A read-only metadata review on 2026-12-05 identified ten with copyright notices; the other 73 are not assigned a public-domain classification by this audit.

Three configured series are tagged `Copyrighted: Pre-Approval Required`: `BAMLC0A0CM`, `BAMLH0A0HYM2` and `CSUSHPINSA`. The ICE BofA notes additionally state that the data are for internal use and require prior written permission for reproduction or third-party publication/distribution. The remaining seven copyright-notice series are tagged `Copyrighted: Citation Required`: `CHNGDPNQDSMEI`, `CLVMNACSCAB1GQEA19`, `JPNRGDPEXP`, `MICH`, `MORTGAGE30US`, `UMCSENT` and `VIXCLS`. These labels do not override the separate API terms or any original-source conditions.

The current FRED API terms include restrictions on API use in connection with software/system or AI development and on storing, caching, archiving, providing stored content to third parties or incorporating content into a database/other medium. They also require a prominent non-endorsement notice and, for applications for other users, a link to and agreement with the API terms. These clauses may conflict with Macro Cockpit's architecture. Obtain written clarification and any necessary licences before public/commercial distribution; do not treat attribution as permission.

The ten manually formatted series-level citation examples in the registry are provisional and must be checked against the exact Suggested Citation from each current FRED Cite tab before being represented as final citations. The other 73 series do not have a verified original-source classification or citation in this audit. The machine-readable source and series findings are in [`packages/series-registry/rights.json`](../../packages/series-registry/rights.json). The full status and evidence are in [the source-rights audit](../licensing/source-rights-audit.md).

Official references: [FRED full terms](https://fred.stlouisfed.org/legal/terms/), [FRED API terms](https://fred.stlouisfed.org/docs/api/terms_of_use.html), [FRED citation guidance](https://fred.stlouisfed.org/help/graphs/share-my-fred-graph/cite/).
