# BIS central bank policy rates

## Configured coverage

Macro Cockpit currently retrieves the BIS `WS_CBPOL` daily central bank policy-rate dataflow for seven reference areas:

| Internal series | BIS reference area |
|---|---|
| `BIS_US` | `US` |
| `BIS_XM` | `XM` (euro area) |
| `BIS_JP` | `JP` |
| `BIS_GB` | `GB` |
| `BIS_AU` | `AU` |
| `BIS_CA` | `CA` |
| `BIS_CH` | `CH` |

The adapter requests the latest 2,000 observations from the BIS SDMX API v2 using the SDMX-JSON 1.0.0 response format, with `FREQ=D` and the configured `REF_AREA`. The request size is not treated as proof of completeness. The response must contain one dataset, one daily series, the expected reference area, one `TIME_PERIOD` dimension and an observation map whose indexes reconcile exactly with that dimension.

## Observation validation and calendar

- `OBS_STATUS=A` is accepted as a normal observation and must contain a finite numeric value.
- `OBS_STATUS=M` is treated as an explicit BIS missing observation and omitted from the numeric series. BIS may include a placeholder numeric field on an observation marked `M`; the status is authoritative.
- Unknown statuses, malformed observation arrays, invalid status indexes, malformed dates, duplicate dates, non-finite normal values and incomplete observation-index maps fail the entire market response.
- Weekend dates are excluded. This avoids treating calendar-day carry-forward values in some BIS markets as additional trading sessions when the research engine uses a 252-session convention.
- Each market must retain at least 1,260 valid weekday observations. If any configured market fails, the provider returns no series, preventing a partial seven-market provider batch from being ingested.
- Only a fully validated response is cached. The cache key is versioned (`bis:cbpol:v3`) so older permissively parsed data is not reused.

This minimum is an operational floor, not a guarantee that every market has exactly five years of economically comparable observations. Holiday calendars differ and the latest observation dates can differ by market.

## Methodology and point-in-time limitations

The BIS response includes series-level metadata such as `COMPILATION`, `SOURCE_REF`, `SUPP_INFO_BREAKS` and `TITLE`, plus observation attributes including `OBS_STATUS`, `OBS_CONF` and `OBS_PRE_BREAK`. These describe the selected rate, its source and known breaks. The current ingestion schema stores the numeric observations and `first_observed` vintage, but does not persist the full BIS metadata alongside each series. The metadata must therefore be consulted in the BIS source response and reviewed before interpreting cross-country comparisons. The seven rates should not be assumed to be identical instruments or perfectly comparable through time.

The adapter does not receive a provider-native historical vintage/revision series. The `first_observed` vintage is the UTC date Macro Cockpit first retrieves a value. It is system knowledge history, not the original BIS publication date or the date on which BIS revised a value. It must not be described as provider publication history.

## Licensing and operational approval

BIS statistics and API terms require attribution and restrict how BIS data may be represented in commercial products. The commercial subscription implications, attribution wording and any redistribution conditions require legal review before BIS is approved for commercial production. The API is not treated as a guaranteed-completeness or guaranteed-availability feed.

## Validation status

- Live read-only adapter probe: all seven configured markets returned successfully with the revised 2,000-observation request.
- The probe retained 1,429 US, 1,428 euro-area, 2,000 Japan, 1,935 UK, 2,000 Australia, 1,729 Canada and 2,000 Switzerland weekday observations.
- No weekend observations remained; dates were unique within each series.
- Automated provider tests cover missing statuses, malformed values, index reconciliation, duplicate dates, country mismatch, insufficient history, cache versioning and all-or-nothing provider results.
- These checks do not constitute a production ingestion validation. No Neon writes or production BIS run are authorized by this audit/PR.

## Attribution and commercial-use condition

BIS statistics must be attributed to BIS when reproduced, must not imply BIS endorsement or affiliation, and may be used in a commercial publication/product only where their inclusion does not result in an additional charge to subscribers or other users. The API is provided as-is and may be suspended.

Because Macro Cockpit may be distributed through a paid subscription, the commercial no-additional-charge condition needs review against the actual subscription and feature model. The seven configured BIS series are therefore marked conditional and blocked from public/commercial release pending pricing/use-model clarification. See [`packages/series-registry/rights.json`](../../packages/series-registry/rights.json) and [the source-rights audit](../licensing/source-rights-audit.md).

Official reference: [BIS Data Portal legal terms](https://data.bis.org/help/legal).
