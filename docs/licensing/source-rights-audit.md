# Data attribution, licensing and redistribution audit

**Audit date:** 2026-12-05
**Audit type:** Preliminary public-terms and metadata review
**Status:** Open. No provider permission or commercial redistribution clearance has been verified.

This is an engineering rights inventory, not legal advice or a legal opinion. It records current publicly available terms and the evidence checked for the configured provider set. A public API, a free download, an API key, an attribution string, or a Data.gov `public` access flag is not by itself a commercial redistribution licence.

## 1. Configured inventory

The version-2 series registry contains 150 active series across six configured providers. The World Bank is not integrated and is recorded as a possible future source only.

| Provider | Configured series | Dataset / instrument set | Current operational rights state |
|---|---:|---|---|
| FRED / ALFRED | 83 | Mixed US and selected international macroeconomic series | **Blocked pending written clarification** of FRED API restrictions and owner-level review |
| Yahoo Finance | 14 | Global equity indices, USD index, gold and silver futures | **Blocked pending written Yahoo and upstream data licences** |
| BIS | 7 | `WS_CBPOL` daily policy rates | **Blocked pending review** of the commercial no-additional-charge condition |
| CFTC | 14 | TFF and Disaggregated COT positioning | **Blocked pending licence clarification** for commercial redistribution |
| OECD | 16 | Composite Leading Indicators (`DSD_STES@DF_CLI`, v4.1) | **Blocked pending dataset source-tab review** for third-party ownership/restrictions |
| IMF | 16 | World Economic Outlook annual indicators | **Blocked pending written permission** for systematic downloads and commercial reuse; disabled by default |
| World Bank | 0 | Not integrated | Future candidate; default terms and per-indicator exceptions must be evaluated when a dataset is selected |

## 2. Provider-level findings

### FRED / ALFRED

FRED recommends the series-specific citation in the graph's Cite tab and requires acknowledgement of the original data source and FRED. It has three content classes: `Public Domain: Citation Requested`, `Copyrighted: Citation Required`, and `Copyrighted: Pre-Approval Required`. The latter requires express written permission from the copyright holder for uses beyond non-commercial educational or personal use. The other two classes can be used for certain commercial display/report use with appropriate attribution, but only if no separate prohibited use or API restriction applies.

The current FRED API terms contain separate restrictions. They prohibit use of the FRED API in connection with software/system or AI development and prohibit use of the API in connection with storing, caching, archiving, third-party provision of stored content, or incorporating FRED content in a database or other medium. They also require a prominent non-endorsement notice and, for applications used by others, a link to the API terms and user agreement wording. These provisions may conflict with Macro Cockpit's API-to-database-to-static-publication architecture. The scope and any available written licence/exception must be clarified with the St. Louis Fed before further public or commercial reliance on the API. This audit does not resolve the legal interpretation.

A read-only FRED `series` metadata request was made for all 83 configured series on 2026-12-05. All 83 returned metadata. Ten series had the word `Copyright` in the API notes. The individual FRED series pages were checked for those ten tags and source notes:

| Series | Original source / rightsholder named in FRED | FRED tag | Additional finding |
|---|---|---|---|
| `BAMLC0A0CM` | ICE Data Indices, LLC | Copyrighted: Pre-Approval Required | ICE notes limit Top Level Data to internal use and require prior written approval for reproduction and third-party distribution |
| `BAMLH0A0HYM2` | ICE Data Indices, LLC | Copyrighted: Pre-Approval Required | Same ICE internal-use / prior-approval restriction |
| `CSUSHPINSA` | S&P Dow Jones Indices LLC / S&P Financial Services LLC | Copyrighted: Pre-Approval Required | Obtain rightsholder permission before non-personal/non-commercial-education use |
| `CHNGDPNQDSMEI` | OECD | Copyrighted: Citation Required | FRED notes also specify the OECD Main Economic Indicators database citation |
| `CLVMNACSCAB1GQEA19` | Eurostat | Copyrighted: Citation Required | EU copyright notice and Eurostat legal-notice link are in the series notes |
| `JPNRGDPEXP` | Cabinet Office of Japan | Copyrighted: Citation Required | Series-specific citation is provided |
| `MICH` | University of Michigan, Surveys of Consumers | Copyrighted: Citation Required | Source notes include a one-month delay condition and source citation |
| `MORTGAGE30US` | Freddie Mac | Copyrighted: Citation Required | Source notes include Freddie Mac disclaimer and citation |
| `UMCSENT` | University of Michigan, Surveys of Consumers | Copyrighted: Citation Required | Source notes include a one-month delay and citation |
| `VIXCLS` | Chicago Board Options Exchange | Copyrighted: Citation Required | Source-specific citation provided |

The other 73 series did not contain the word `Copyright` in the returned API notes. Their FRED tag classification was **not** independently checked and is not assumed to be public domain. Absence of a copyright string in the API notes is not sufficient evidence of reuse rights.

**Required next evidence:** written interpretation from FRED/St. Louis Fed of API clauses governing database storage, caching, third-party/public distribution and software development; permission from relevant third-party owners where required; and a complete series-by-series copyright-tag and citation register before any release clearance.

### Yahoo Finance

The configured adapter uses Yahoo Finance's public chart endpoint for 14 symbols. Yahoo's terms require express prior permission for automated data collection, and generally restrict commercial reuse unless expressly permitted. Yahoo Finance help expressly says information must not be redistributed and lists multiple upstream data providers for market information. The exact upstream owner is not mapped for every configured symbol in the registry.

The user is based in Kenya, within Yahoo's Middle East and Africa regional terms area. Confirm the exact Yahoo International Limited terms applicable to this service and obtain a written market-data licence that covers automated access, historical storage, derived/redistributed values, public display and commercial use. A citation cannot cure the current redistribution restriction.

**Required next evidence:** written Yahoo permission or a commercial data agreement, plus a symbol-by-symbol mapping of the relevant exchange/index/data owner and its licence conditions.

### BIS

BIS statistical data use is described as unrestricted if BIS is cited as the source, use does not imply endorsement, and inclusion in a commercial publication/product does not result in any additional charge to subscribers or other users. The BIS API is provided as-is and may be suspended.

Because Macro Cockpit may be offered through a paid subscription, whether that subscription charge would be considered an additional charge for access to BIS data needs clarification. The registry therefore marks this provider conditional and blocks release pending pricing/use-model review.

### CFTC

The Data.gov COT catalogue identifies the data as public and unrestricted. Its licence field, however, says only `Publicly accessible for viewing and download`; the rights section refers to open-license requirements without specifying a named licence or an explicit commercial redistribution grant. This is not enough evidence to encode `CC0`, public domain, or blanket commercial redistribution permission.

The CFTC Public Reporting Environment and the public Socrata datasets are the official access route. Seek written confirmation from the CFTC Chief Data Officer (`questions@cftc.gov`) of the applicable licence and commercial redistribution rights for the TFF and Disaggregated datasets.

### OECD

OECD general data terms permit extracting, copying, adapting, distributing, sharing and embedding data for commercial purposes, subject to dataset-specific restrictions and third-party ownership. Appropriate credit is required, preferably using the exact dataset citation; the OECD fallback citation includes year, dataset name, data source, DOI/URL and access date. OECD also requires the user to inspect dataset metadata and the Data Explorer source tab for third-party ownership or added restrictions.

The configured CLI dataflow is `OECD.SDD.STES / DSD_STES@DF_CLI / 4.1`. The source tab / owner-rights metadata for this exact dataflow has not yet been verified. General OECD commercial-use terms therefore do not establish clearance for all 16 configured series.

### IMF

The IMF's special terms for statistical data require IMF attribution, accurate reproduction, disclosure of material transformations and reasonable efforts to communicate the terms to downstream users. However, IMF general terms require written permission for systematic or bulk automated downloads, and the statistical-data terms explicitly direct users to request permission for potential commercial reuse. The IMF WEO database is specifically within the statistical-data terms.

The worker provider is disabled by default. A subscription key is access authentication, not evidence of permission for systematic extraction, storage, distribution or commercial reuse. Obtain written permission for the exact WEO API workflow and intended downstream use before enabling it.

### World Bank (future provider, not integrated)

The World Bank Data Catalog's default is CC BY 4.0 for World Bank-produced datasets unless dataset/indicator metadata states otherwise. Attribution generally includes The World Bank, dataset name and data source, and the acknowledgement requirement must flow through downstream sublicences. Third-party datasets or indicators may have separate conditions or require owner consent. The actual dataset and indicator metadata must be examined when a World Bank feed is proposed.

## 3. Operational interpretation

The rights registry is deliberately conservative:

- `blocked_pending_*` means do not use that dataset in a public or commercial publication/export until the stated issue is resolved and written evidence is recorded.
- `conditional` is not approval; every condition must be met and documented.
- `unreviewed` never means permitted.
- A citation requirement and a permission requirement are separate fields. A correct citation does not grant copyright, storage, automated access or redistribution rights.
- The ten flagged FRED series have explicit series-level overrides. The remaining 73 FRED series do not inherit a public-domain classification.
- World Bank is recorded as a future provider only. No World Bank series is configured.

No provider has written permission evidence recorded in the registry. No provider is marked cleared for public or commercial redistribution. Do not infer clearance from successful ingestion, an API key, a free download or a successful CI run.

## 4. Permission/evidence requests to resolve

| Provider | Evidence required | Suggested recipient / next action |
|---|---|---|
| FRED | Written clarification/licence for API storage, caching, database persistence, third-party/public access and software development; original-source permissions for restricted series | St. Louis Fed FRED support and each series rightsholder |
| ICE BofA | Prior written permission for storage, display, report use and third-party distribution of both OAS series | ICE Data Indices, LLC; Bank of America trademark permission if use requires BOFA marks |
| S&P | Written permission for Case-Shiller data in a research product and its derived outputs | S&P Dow Jones Indices LLC |
| Yahoo | Commercial/automated access and redistribution licence, plus upstream market-data rights by symbol | Yahoo International Limited and relevant exchanges/index owners |
| IMF | Systematic API download and commercial reuse permission for WEO | copyright@imf.org |
| BIS | Clarify whether TickFlow subscription access creates an additional charge for BIS statistics | BIS Data Portal legal/contact |
| CFTC | Named licence or written commercial redistribution confirmation for both COT datasets | questions@cftc.gov |
| OECD | Source-tab / dataflow owner and any third-party conditions for CLI 4.1 | OECD Data Explorer / statistical contact |

## 5. Official references

- [FRED legal terms](https://fred.stlouisfed.org/legal/terms/)
- [FRED API terms](https://fred.stlouisfed.org/docs/api/terms_of_use.html)
- [FRED citation guidance](https://fred.stlouisfed.org/help/graphs/share-my-fred-graph/cite/)
- [Yahoo Terms of Service](https://legal.yahoo.com/xw/en/yahoo/terms/otos/index.html)
- [Yahoo Finance exchanges and data providers](https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html)
- [BIS permitted use of statistics](https://data.bis.org/help/legal)
- [CFTC Commitments of Traders catalogue metadata](https://catalog.data.gov/dataset/commitments-of-traders)
- [CFTC COT reports](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm)
- [OECD terms and conditions](https://www.oecd.org/en/about/terms-conditions.html)
- [OECD Composite Leading Indicators dataset](https://data-explorer.oecd.org/vis?df%5Bag%5D=OECD.SDD.STES&df%5Bds%5D=dsDisseminateFinalDMZ&df%5Bid%5D=DSD_STES%40DF_CLI&df%5Bvs%5D=4.1)
- [IMF copyright and usage](https://www.imf.org/en/About/copyright-and-terms)
- [World Bank summary terms of use](https://data.worldbank.org/summary-terms-of-use)
- [World Bank data access and licensing](https://datacatalog.worldbank.org/public-licenses)

## 6. Audit method and scope limits

This review used official public legal terms, official provider help/data pages and FRED series metadata. A local authenticated FRED metadata request fetched only series metadata for all 83 configured FRED series; it did not fetch observations or write to any system. The API key was not printed or added to the repository. No provider terms acceptance, permission request, email, ingestion dispatch, database write, cursor change or publication action was performed.

This audit does not verify private commercial agreements, exchange/vendor contracts, user-specific Yahoo contract terms, negotiated provider exceptions, or rights in any third-party data not identified in the inspected metadata. Legal counsel should review the intended TickFlow commercial model and jurisdiction before release.


## 7. Versioned registry and enforcement implementation

The findings above are now captured in [`packages/series-registry/rights.json`](../../packages/series-registry/rights.json), registry version `2026-12-05.1`. The registry contains provider defaults for all six configured providers, 10 FRED series-level copyright overrides and individual unresolved rights records for all 14 Yahoo symbols. The 73 FRED series without a copyright notice in the returned API notes are explicitly listed as unverified; they are not treated as public domain. World Bank is listed only as a future provider, with zero configured series.

The report/export integration produces a per-series citation manifest and actual composite lineage, includes attribution metadata in JSON exports and a companion metadata file for the composite-history CSV, and appends a Data Sources and Citations section to generated HTML reports. The dashboard displays provider rights separately from ingestion freshness and allows users to inspect the citations and terms for the series in the current snapshot.

Raw provider-level CSV/JSON exports are blocked unless every included series has an approved operational gate and matching permission evidence. The GitHub Pages deploy job validates `data/publication_rights.json` before uploading a public Pages artifact. With the current registry, deployment is blocked because **no provider has recorded publication clearance**. A successful build or a citation does not override that decision.

This enforcement is deliberately limited to public publication and raw exports. It does not clear or technically block automated provider access, API usage, database persistence, cache storage, private archive retention or AI/software development. Those activities remain separate rights questions, particularly under the current FRED and Yahoo terms. This audit therefore remains open until the required clarifications and written licences have been obtained and reviewed.

See [Source rights registry and publication enforcement](rights-registry.md) for the schema, approval evidence requirements and output locations.


## 8. Public repository artifact exposure

The GitHub repository is public. GitHub documents that anyone with read access to a repository can list and retrieve its Actions artifacts, and that artifacts persist after workflow completion for their configured retention period. Therefore the existing `macro-cockpit-site-preview` artifact, which contains the generated site data and report files, is not an internal-only copy. The workflow now checks the same publication-rights manifest before retaining a preview artifact: if rights are unresolved, manual non-publishing builds skip the data-bearing upload, while scheduled runs and manual publication requests fail. The Pages deploy job repeats the gate.

At the time of this audit, the public repository had one unexpired preview artifact: ID `15933320625`, produced by run `47517118754`, created `2026-12-05T12:42:25Z`, 118,853 bytes, with an expiry of `2026-12-19T12:42:25Z`. It was not deleted as part of this implementation. This is a prospective control: it does not retroactively remove earlier workflow artifacts or logs. Existing public artifacts remain accessible until they expire or are separately deleted. Their presence and retention require an operational cleanup decision; this implementation does not delete workflow history or prior artifacts automatically.

Workflow run `47555592762` was still in progress on the pre-gate commit `f2a48e61ead576e9177c651fc8ac18631a1a0c45` at the last status check. Its already-started job is not changed by this branch and still contains the old unconditional preview-artifact upload step. If that run completes successfully, it may create another artifact outside the new gate. It was left untouched, as required by the running research task.

Official GitHub references: [Actions artifact access](https://docs.github.com/en/rest/actions/artifacts) and [workflow artifacts overview](https://docs.github.com/en/actions/concepts/workflows-and-actions/workflow-artifacts).
