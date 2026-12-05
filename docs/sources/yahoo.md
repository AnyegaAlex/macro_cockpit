# Yahoo Finance source notes

## Scope

The Yahoo adapter currently covers 14 daily market series: S&P 500 (`^GSPC`), Nasdaq Composite (`^IXIC`), Dow Jones (`^DJI`), DAX (`^GDAXI`), FTSE 100 (`^FTSE`), Nikkei 225 (`^N225`), Hang Seng (`^HSI`), CAC 40 (`^FCHI`), ASX 200 (`^AXJO`), KOSPI (`^KS11`), Euro Stoxx 50 (`^STOXX50E`), US Dollar Index (`DX-Y.NYB`), COMEX gold (`GC=F`) and COMEX silver (`SI=F`).

The adapter requests ten years of daily bars from Yahoo Finance's public chart endpoint. It requires at least 1,260 unique daily observations per series, corresponding to the research engine's five-year daily rolling-window baseline of 5 × 252 observations. A short or malformed response fails the series instead of being cached as a valid history.

## Trading-date handling

Yahoo chart timestamps are interpreted in the exchange timezone supplied by `meta.exchangeTimezoneName`. The stored `obs_date` is the exchange-local calendar date, not the UTC calendar date. This matters for markets whose sessions occur near UTC midnight, including the ASX.

Yahoo can return more than one timestamp for a session, such as a daily bar followed by a later same-session quote. The adapter keeps the valid observation with the latest timestamp for each exchange-local date. Output dates are sorted and unique before entering the common ingestion adapter.

The adapter requires a valid exchange timezone and matching timestamp/close array lengths. It prefers non-null adjusted close, falls back to close when adjusted close is null or unavailable, and rejects non-finite or non-positive values. Missing individual prices are skipped; the minimum unique-observation check protects against an unexpectedly sparse response. The current API does not provide a reliable expected row count for reconciliation.

## Cache

Responses are cached for six hours using a versioned key containing the symbol, ten-year range and daily interval. The version change deliberately invalidates cached rows produced by the previous UTC-date implementation. A response is cached only after normalization and minimum-history validation.

## Vintage and point-in-time limitations

Yahoo does not provide a complete historical publication/revision vintage series through this adapter. The worker therefore assigns `first_observed` vintages using the UTC date Macro Cockpit first retrieves a value. Unchanged observations are suppressed on later retrievals; a changed historical value can be recorded under the date the system first detects it.

This is system knowledge history, not Yahoo's original publication timestamp or a reconstruction of what the market-data feed showed at an earlier point in time. Adjusted-close histories can be revised retrospectively for corporate actions. The current configured symbols are predominantly indices and futures, but adjusted-close preference and provider revisions still need to be considered when interpreting historical results. Do not use these series as provider-native-vintage data in a point-in-time backtest.

## Validation evidence and remaining controls

A read-only live probe of all 14 configured symbols returned ten-year chart responses with at least 2,442 usable observations per symbol. The probe identified a UTC-date mismatch on `^AXJO`: 632 of 1,266 usable five-year observations had a UTC date different from the Sydney trading date. The adapter now converts to exchange-local dates and deduplicates same-session timestamps.

The public chart endpoint is not treated as a contractual feed with a guaranteed availability, completeness or redistribution licence. Production use still requires review of Yahoo's applicable terms, permitted use and redistribution rights. Live API validation is not equivalent to a completed controlled ingestion or database verification. Provider production status must remain pending until a controlled Yahoo run and read-only database checks are completed.

## Attribution, licensing and redistribution

The 14 configured Yahoo Finance symbols are currently blocked from public/commercial data redistribution pending written permission. Yahoo's public Terms of Service require express prior permission for automated data collection and restrict commercial reuse unless specifically permitted. Yahoo Finance help says information displayed or supplied by Yahoo Finance must not be redistributed and lists upstream providers for several market-data categories.

The current chart endpoint is not a contracted commercial market-data feed. Upstream exchange, index and vendor rights have not been mapped and cleared for each symbol. A Yahoo attribution line does not grant permission to automate extraction, store history or redistribute the data. For users in Kenya, confirm the Middle East and Africa regional terms and the exact Yahoo contracting entity.

The per-symbol review state is recorded in [`packages/series-registry/rights.json`](../../packages/series-registry/rights.json). Public/commercial use remains blocked pending a written Yahoo data licence and upstream rights review. See [the source-rights audit](../licensing/source-rights-audit.md).

Official references: [Yahoo Terms of Service](https://legal.yahoo.com/xw/en/yahoo/terms/otos/index.html), [Yahoo Finance exchanges and data providers](https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html).
