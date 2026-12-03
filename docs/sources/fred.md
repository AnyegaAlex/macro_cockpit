# Source: FRED / ALFRED

Adapter: `apps/worker/app/sources/fred.py`. Endpoints:

- `series/vintagedates` to enumerate the actual dates when the series changed.
- `series/observations` with `output_type=3` and `vintage_dates` to retrieve new and revised observations.

## Retrieval strategy

1. Request the complete vintage-date list from `series/vintagedates`, using ascending order and pagination (up to 10,000 dates per page).
2. Validate every returned date and the reported count.
3. Split the dates into batches of 500. FRED documents a maximum of 2,000 vintage dates for JSON observations; the smaller batch also keeps GET URLs bounded.
4. Request each batch from `series/observations` with `vintage_dates` and `output_type=3` (new and revised observations only). Paginate each response independently.
5. FRED returns a wide vintage matrix. Each vintage value is in a dynamically named column, `SERIES_ID_YYYYMMDD` (with a leading underscore for series IDs beginning with a digit). The adapter converts those column names into tall rows and stores the exact suffix date as `vintage_date`.
6. Exact duplicate rows across batches are removed before persistence.

The adapter does not send a broad `realtime_start=1776-07-04` / `realtime_end=9999-12-31` observations request. It also does not split history into narrower real-time windows. FRED can clip `realtime_start` to a requested real-time window, which would assign an artificial vintage date to values already known before that window. The selected output type and exact vintage-date columns avoid that problem.

## Quirks and failure modes

| Behaviour | Handling |
|---|---|
| More than 2,000 vintage dates exist | Enumerate dates first and retrieve observations in batches of 500. |
| FRED returns a wide vintage matrix | Parse only columns matching the requested series ID and an eight-digit vintage date; normalize each value with that exact date. |
| Vintage-date endpoint returns malformed dates or an inconsistent count while paging | Fail the series with `SourceError`; do not persist incomplete history. |
| Observation response count differs between pages, or a page is empty before the count is reached | Fail the series with `SourceError`. |
| `value` is the string `.` for missing data | Row skipped, counted in `rows_skipped_missing`. |
| FRED reports an earliest tracked date later than the observation date for pre-vintage history | Store the vintage date as reported. Backtests using `as_of` before the first tracked date of a series get no data. |
| Same key returned with a different value than stored | `VintageConflictError`. The series fails, other series continue, the run is marked failed. Nothing is overwritten. |
| HTTP 429 or 5xx, transport errors | Retried up to 4 attempts with exponential backoff. |
| HTTP 4xx other than 429 | Not retried. `error_message` from the body is included in the error. |
| Request URLs contain the API key | Transport errors are re-raised without the original message. |

## Fixtures

`apps/worker/tests/fixtures/fred/*.json` are synthetic and follow the normalized observations response format. They are not recorded from the live API. Adapter tests cover vintage-date discovery, bounded batching, wide-matrix normalization, pagination, retry behaviour, malformed responses, and preservation of the original vintage dates.
