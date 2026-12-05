# Source rights registry and publication enforcement

The machine-readable source-rights registry is `packages/series-registry/rights.json`. It is versioned independently of the canonical series catalogue. The canonical series records remain unchanged; the rights registry provides provider defaults and series-level overrides.

## Registry structure

- `schema_version`: parser contract version.
- `registry_version` and `reviewed_at`: the human-reviewed rights snapshot used to generate citations and publication decisions.
- `provider_policies`: licence/terms name and links, citation requirements, automated-access/storage/commercial/redistribution status, required notices, evidence requirements and the operational release gate for each configured provider.
- `series_overrides`: exceptions for individual series where original publisher, copyright classification, citation or rights conditions differ from the provider default.
- Citation formats retain their verification status. For example, the ten manually formatted FRED examples remain provisional until checked against each series' live Cite tab; the CFTC format is a recommended template pending confirmation; and the OECD fallback remains provisional until the CLI dataset citation/source-tab review is complete.
- `future_provider_policies`: records future sources such as World Bank without pretending they are integrated or have configured series.
- `audit_summary`: reconciles the rights review to the configured series inventory and shows what remains unverified.

Provider policy is inherited unless a configured series has an explicit override. A series override does not remove a provider-wide API restriction. Both levels must pass before the series is considered cleared.

## Rights and citation are separate

`citation_requirement` describes the attribution rule. `commercial_use_status`, `third_party_distribution_status`, `automated_access_status` and `storage_archiving_status` describe separate permissions or unresolved conditions. `operational_release_gate` is the conservative operational decision used by the publisher.

A series is eligible for public publication only when:

1. Its provider policy has `operational_release_gate: approved_for_publication`.
2. The provider policy includes non-empty `permission_evidence` whose references collectively cover every item in `required_permission_scopes`. For the current commercial distribution model this defaults to `public_display`, `redistribution` and `commercial_use`.
3. Evidence with an `expires_at` earlier than the publication date is ignored. Missing or malformed expiry dates do not count as valid evidence.
4. Evidence must have a valid `reviewed_at` date that is not in the future.
5. If the series has an override, that override also has `operational_release_gate: approved_for_publication` and its own matching evidence covering its required scopes.
6. FRED series whose source/copyright classification has not been verified remain blocked individually. Resolving the provider-wide FRED API terms does not automatically resolve third-party series ownership.

Example evidence record (use only after the evidence exists and legal review has approved the exact scope):

```json
{
  "reference": "legal-review-or-licence-record-id",
  "scope": ["public_display", "redistribution", "commercial_use"],
  "reviewed_at": "YYYY-MM-DD",
  "expires_at": "YYYY-MM-DD"
}
```

Do not store confidential contracts, API keys, passwords or private legal correspondence in this registry. Store a non-sensitive reference to the controlled evidence location. Do not change a gate to approved merely because a provider is free to access or asks for attribution.

## Where attribution is emitted

The static publisher resolves the rights registry against the series actually present in the `as_of` snapshot. It records the citation and terms URL for each included series and maps actual composite contributors to canonical series IDs. The result is written to:

- `data/source_attribution.json`: full source, citation and series-rights manifest.
- `data/publication_rights.json`: compact, versioned decision consumed by the public deployment gate.
- `data/macro_state.json`: attribution and transformation disclosure for the snapshot.
- `data/provider_health.json`: provider-level rights status and series citations for the dashboard.
- `data/composites_history.json` and `data/composites_history_metadata.json`: citations and lineage for derived composite history and its CSV sidecar.
- `data/series_latest_metadata.json`: companion attribution metadata when raw series export is permitted.

Generated HTML reports contain a Data Sources and Citations section based on the series loaded into that report. Composite lineage identifies the input series, component transform and weight. Citation status is explicit; for example, FRED records without a verified original-source citation are labelled incomplete rather than presented as complete citations.

## Publication enforcement

Raw provider-level CSV/JSON export is blocked unless every included series is cleared by the registry. The GitHub Pages deploy job checks `data/publication_rights.json` before uploading the Pages artifact. It fails closed if the manifest is missing or malformed, any series remains blocked, or the registry does not contain explicit publication approval evidence.

The repository is public. GitHub workflow artifacts can be retrieved by anyone with repository read access, so the data-bearing site preview is also treated as a distribution/retention surface. When rights are unresolved, a manual non-publishing research build may complete, but its preview artifact upload is skipped. A scheduled run or manual request to publish fails if clearance is absent. The deploy job retains a second independent rights check.

This gate does **not** grant permission for provider API access, automated collection, database storage, cache retention or internal processing. Those activities must be assessed under the provider-specific terms and written agreements separately. This distinction is especially important for current FRED and Yahoo terms.

## Review and maintenance

- Add provider-wide terms to `provider_policies`.
- Add an override for any series with a separate original publisher, copyright label, citation or redistribution condition.
- Keep unresolved items as `unreviewed`, `conditional` or `blocked_pending_*`.
- Record permission evidence and approval scope before changing the operational gate.
- Update `registry_version`, `reviewed_at`, the provider source notes and the audit summary whenever a meaningful rights decision changes.
- Test the JSON shape and fail-closed publication checks before merging.

See [the source-rights audit](source-rights-audit.md) for the current provider-by-provider findings and permission questions.
