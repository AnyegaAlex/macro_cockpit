# Source: FRED / ALFRED

Adapter: `apps/worker/app/sources/fred.py`. Endpoint: `series/observations`.

## What the adapter requests

`realtime_start=1776-07-04`, `realtime_end=9999-12-31`, `sort_order=asc`, `limit=100000`, paging by
`offset`. With the full real-time range, FRED returns one row per distinct value of each observation.
`realtime_start` of that row is stored as `vintage_date`. `realtime_end` is ignored.

## Quirks and failure modes

| Behaviour | Handling |
|---|---|
| `value` is the string "." for missing data | Row skipped, counted in `rows_skipped_missing`. |
| A narrower `realtime_start` clips the returned `realtime_start` to the request window, which would store a wrong vintage date. | Incremental fetches by realtime window are not used. Every run fetches full history. |
| For history that predates vintage tracking, FRED reports the earliest tracked date as `realtime_start`, so `vintage_date` can be later than the date the value was truly first published, and can differ from `obs_date` ordering. | Stored as reported. Backtests using `as_of` before the first tracked date of a series get no data. Not verified against live data in Phase 0. |
| Same key returned with a different value than stored | `VintageConflictError`. The series fails, other series continue, the run is marked failed. Nothing is overwritten. |
| Response `count` differs between pages, or a page is empty before `count` is reached | `SourceError`. |
| HTTP 429 or 5xx, transport errors | Retried up to 4 attempts with exponential backoff. |
| HTTP 4xx other than 429 | Not retried. `error_message` from the body is included in the error. |
| Request URLs contain the API key | httpx and httpcore loggers are set to WARNING. Transport errors are re-raised without the original message. |
| Rate limit of 120 requests per minute | Series are fetched sequentially. Five series use about 5 requests. |

## Fixtures

`apps/worker/tests/fixtures/fred/*.json` are synthetic and follow the documented response format.
They were not recorded from the live API. Replace them with recorded responses using
`scripts/dev/record_fred_fixtures.py` and re-run the tests.
