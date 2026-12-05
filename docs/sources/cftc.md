# CFTC Commitments of Traders

## Scope

Macro Cockpit currently ingests 14 weekly positioning series from the CFTC Public Reporting Environment (Socrata SODA API):

- **Traders in Financial Futures (TFF), futures-only** (dataset gpe5-46if): Leveraged Money net positions.
- **Disaggregated, futures-only** (dataset 72hh-3qpy): Managed Money net positions.

The adapter uses the official public reporting API at https://publicreporting.cftc.gov/resource/{dataset_id}.json. No API key is currently required for these public read queries.

## Market identity and historical names

Every registered series is pinned to its CFTC contract market code. The code, not the display name, identifies the market. CFTC market names can change while the underlying contract code remains the same.

| Series | Dataset | Contract market code |
|---|---|---:|
| SPX positioning | TFF | 13874A |
| UST 10Y positioning | TFF | 043602 |
| EUR positioning | TFF | 099741 |
| JPY positioning | TFF | 097741 |
| Gold positioning | Disaggregated | 088691 |
| Silver positioning | Disaggregated | 084691 |
| WTI positioning | Disaggregated | 067651 |
| Copper positioning | Disaggregated | 085692 |
| UST 2Y positioning | TFF | 042601 |
| UST 5Y positioning | TFF | 044601 |
| UST Bond positioning | TFF | 020601 |
| Ultra UST 10Y positioning | TFF | 043607 |
| Ultra UST Bond positioning | TFF | 020604 |
| Micro 10Y Yield positioning | TFF | 04360Y |

The adapter requests all registered contract codes for each dataset in one bounded query. It groups returned records by exact contract code and combines all market-name variants. It does not choose a single name variant based on recency or row count.

This restores historical coverage where a name changed but the contract code did not. The current live API inspection identified three affected histories:

- E-mini S&P 500 (13874A): 817 records under the historical name and 252 under the current name.
- WTI (067651): 817 records under the historical name and 252 under the current name.
- Copper (085692): 817 records under the historical name and 252 under the current name.

The two name periods are adjacent in the inspected data and have no overlapping report dates. These are observed API counts, not permanent expected row counts.

## Completeness and validation

For each dataset request, the adapter:

1. Queries the matching row count from Socrata.
2. Retrieves the full matching result in deterministic pages ordered by report date and Socrata row ID, using the documented 50,000-row maximum page size.
3. Fails if a page is missing, short before the expected end, malformed, or if the retrieved total differs from the count query.
4. Rejects records with an unregistered contract code or missing report date.
5. Groups by contract code, combines market-name variants, and rejects duplicate report dates within a contract.
6. Requires valid long and short position fields and a finite net-position result for every returned record.
7. Fails the provider fetch if any of the 14 registered series is absent or invalid. It does not return a partial provider result as a successful fetch.

The CFTC cache key is versioned and includes the exact contract-code set. This prevents an older name-filtered or truncated cached response from being reused as a complete result.

Net positioning is calculated as:

net position = long positions - short positions

TFF uses Leveraged Money long/short fields. Disaggregated uses Managed Money long/short fields. The adapter accepts the current Socrata field names and the legacy _all field aliases where present.

## Point-in-time interpretation

The CFTC report date is the date to which the reported positions refer. It is not the public release timestamp. COT reports generally describe positions as of Tuesday and are published later in the week; use the CFTC's release schedule and report metadata when interpreting when the information became publicly available.

The current ingestion adapter uses the system's UTC retrieval date as its first_observed vintage. This records when Macro Cockpit retrieved a value. It is not a provider-native CFTC revision history or an exact publication timestamp. Do not treat it as proof that the value was publicly available on the report date.

Official references:

- [CFTC Public Reporting Environment](https://publicreporting.cftc.gov/)
- [CFTC Commitments of Traders reports](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
- [CFTC reporting schedules](https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm)
- [Socrata SODA API documentation](https://dev.socrata.com/docs/)

## Operational status

The adapter implementation and automated tests establish contract-code selection, market-name consolidation, duplicate-date rejection, pagination, count reconciliation, and fail-closed handling for incomplete series.

Production readiness still requires a controlled CFTC ingestion run and read-only database verification of all 14 series, including the restored histories. Do not infer production completeness from a successful code test or an API probe alone.

## Attribution and commercial redistribution status

The Data.gov COT catalogue identifies the dataset as public and unrestricted, but its licence field states only `Publicly accessible for viewing and download`. Its rights metadata references open-license requirements without naming a specific licence or explicitly setting out a commercial redistribution grant. This audit therefore does not treat the catalogue entry as proof of CC0/public-domain status or blanket commercial redistribution permission.

A provisional recommended citation is `U.S. Commodity Futures Trading Commission, {TFF or Disaggregated report}, {official dataset URL}, accessed {date}`. This is an editorial template, not a confirmed CFTC-mandated citation string. Obtain confirmation of the licence, exact citation guidance and commercial redistribution rights for both Socrata datasets from the CFTC CDO (`questions@cftc.gov`) before public/commercial release. See [`packages/series-registry/rights.json`](../../packages/series-registry/rights.json) and [the source-rights audit](../licensing/source-rights-audit.md).

Official references: [CFTC COT catalogue metadata](https://catalog.data.gov/dataset/commitments-of-traders), [CFTC COT reports](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm).
