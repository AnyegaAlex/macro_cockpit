from __future__ import annotations

from copy import deepcopy
from datetime import UTC, date, datetime
from typing import Any

import pytest

from app.licensing.rights import (
    PublicationRightsError,
    RightsRegistryError,
    build_attribution_manifest,
    build_provider_rights_summary,
    load_rights_registry,
    require_publication_clearance,
    resolve_series_rights,
)


@pytest.fixture
def rights_registry() -> dict[str, Any]:
    return load_rights_registry()


def test_fred_series_with_no_verified_original_source_is_explicitly_incomplete(
    rights_registry: dict[str, Any],
) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "fred.DGS10",
            "source_id": "fred",
            "source_code": "DGS10",
            "name": "10-Year Treasury Constant Maturity Rate",
            "vintage_method": "provider",
            "transform": "level",
        },
        rights_registry,
        accessed_on=date(2026, 12, 5),
    )

    assert resolved["citation_status"] == "original_source_unverified"
    assert "via FRED" in resolved["citation_text"]
    assert "Original-source citation has not been verified" in resolved["citation_text"]
    assert resolved["release_cleared"] is False
    assert "fred_series_rights_classification_unverified" in resolved["release_blockers"]


def test_fred_preapproval_override_preserves_rightsholder_and_specific_citation(
    rights_registry: dict[str, Any],
) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "fred.CSUSHPINSA",
            "source_id": "fred",
            "source_code": "CSUSHPINSA",
            "name": "S&P Cotality Case-Shiller U.S. National Home Price Index",
            "vintage_method": "provider",
        },
        rights_registry,
        accessed_on="2026-12-05",
    )

    assert resolved["original_source"] == "S&P Dow Jones Indices LLC / S&P Financial Services LLC"
    assert resolved["citation_status"] == "provisional_manual_format_verify_fred_cite_tab"
    assert "CSUSHPINSA" in resolved["citation_text"]
    assert "2026-12-05" in resolved["citation_text"]
    assert resolved["operational_release_gate"] == "blocked_pending_written_sp_permission"
    assert resolved["additional_rightsholder"] is None
    assert "Pre-Approval Required" in resolved["additional_restrictions"]
    assert resolved["release_cleared"] is False


def test_ice_bofa_series_carries_internal_use_and_rightsholder_restrictions(
    rights_registry: dict[str, Any],
) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "fred.BAMLC0A0CM",
            "source_id": "fred",
            "source_code": "BAMLC0A0CM",
            "name": "ICE BofA US Corporate Index Option-Adjusted Spread",
            "vintage_method": "provider",
        },
        rights_registry,
        accessed_on="2026-12-05",
    )
    assert resolved["original_source"] == "ICE Data Indices, LLC"
    assert resolved["additional_rightsholder"] == "Bank of America Corporation (BOFA trademark)"
    assert "internal use only" in resolved["additional_restrictions"].lower()
    assert (
        "third-party publication/distribution/furnishing"
        in resolved["additional_restrictions"].lower()
    )
    assert resolved["release_cleared"] is False


def test_cftc_citation_resolves_dataset_specific_url(rights_registry: dict[str, Any]) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "cftc.CFTC_tff_SPX_positioning",
            "source_id": "cftc",
            "source_code": "00:tff:E-MINI S&P 500",
            "name": "SPX positioning",
            "vintage_method": "first_observed",
        },
        rights_registry,
        accessed_on=date(2026, 12, 5),
    )
    assert "TFF" in resolved["citation_text"]
    assert "gpe5-46if.json" in resolved["citation_text"]
    assert resolved["citation_status"] == (
        "provisional_recommended_template_pending_cftc_confirmation"
    )
    assert resolved["release_cleared"] is False
    attribution = build_attribution_manifest(
        [
            {
                "series_id": "cftc.CFTC_tff_SPX_positioning",
                "source_id": "cftc",
                "source_code": "00:tff:E-MINI S&P 500",
                "name": "SPX positioning",
            }
        ],
        rights_registry,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert attribution["providers"][0]["incomplete_citations"] == ["cftc.CFTC_tff_SPX_positioning"]


def test_oecd_template_contains_dataset_and_access_date(rights_registry: dict[str, Any]) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "oecd.OECD_CLI_USA",
            "source_id": "oecd",
            "source_code": "USA",
            "name": "OECD Composite Leading Indicator (USA)",
            "vintage_method": "first_observed",
        },
        rights_registry,
        accessed_on=date(2026, 12, 5),
    )
    assert "OECD (2026)" in resolved["citation_text"]
    assert "Composite leading indicators" in resolved["citation_text"]
    assert "2026-12-05" in resolved["citation_text"]
    assert resolved["release_cleared"] is False


def test_imf_citation_is_separate_from_transformation_and_downstream_notices(
    rights_registry: dict[str, Any],
) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "imf.IMF_WEO_USA_NGDP_RPCH",
            "source_id": "imf",
            "source_code": "NGDP_RPCH",
            "name": "Real GDP growth",
            "vintage_method": "first_observed",
        },
        rights_registry,
        accessed_on=date(2026, 12, 5),
    )
    assert resolved["citation_text"] == (
        "Source: International Monetary Fund, World Economic Outlook Database, "
        "https://data.imf.org/en/datasets/IMF.RES:WEO."
    )
    assert resolved["transformation_disclosure_required"] is True
    assert resolved["downstream_terms_notice_required"] is True


def test_yahoo_attribution_does_not_misrepresent_permission(
    rights_registry: dict[str, Any],
) -> None:
    resolved = resolve_series_rights(
        {
            "series_id": "yahoo.YF_GSPC",
            "source_id": "yahoo",
            "source_code": "^GSPC",
            "name": "S&P 500",
            "vintage_method": "first_observed",
        },
        rights_registry,
        accessed_on=date(2026, 12, 5),
    )
    assert resolved["citation_status"] == "not_cleared"
    assert "does not permit" in resolved["citation_text"]
    assert resolved["release_cleared"] is False


def test_attribution_manifest_maps_legacy_composite_inputs_to_canonical_series_ids(
    rights_registry: dict[str, Any],
) -> None:
    series = [
        {
            "series_id": "fred.GDPC1",
            "legacy_id": "GDPC1",
            "source_id": "fred",
            "source_code": "GDPC1",
            "name": "Real GDP",
            "vintage_method": "provider",
            "transform": "qoq_ann",
        },
        {
            "series_id": "fred.INDPRO",
            "legacy_id": "INDPRO",
            "source_id": "fred",
            "source_code": "INDPRO",
            "name": "Industrial Production",
            "vintage_method": "provider",
            "transform": "yoy",
        },
    ]
    composites = [
        {
            "name": "GROWTH",
            "value": 0.2,
            "parts_detail": [
                {"id": "GDPC1", "weight": 1.0},
                {"id": "INDPRO", "weight": 1.0},
            ],
            "component_transformations": [
                {"series_id": "fred.GDPC1", "transform": "qoq_ann", "weight": 1.0},
                {"series_id": "fred.INDPRO", "transform": "yoy", "weight": 1.0},
            ],
        }
    ]

    attribution = build_attribution_manifest(
        series,
        rights_registry,
        accessed_at=datetime(2026, 12, 5, 18, 0, tzinfo=UTC),
        composites=composites,
    )

    growth = attribution["composite_lineage"][0]
    assert growth["contributing_series"] == ["fred.GDPC1", "fred.INDPRO"]
    assert growth["component_transformations"][0]["transform"] == "qoq_ann"
    assert all(item["included_in_composite"] for item in attribution["series"])
    assert attribution["publication_clearance"]["cleared"] is False
    assert attribution["publication_clearance"]["blocked_series_count"] == 2


def test_publication_gate_fails_closed_until_provider_and_series_have_evidence(
    rights_registry: dict[str, Any],
) -> None:
    attribution = build_attribution_manifest(
        [
            {
                "series_id": "fred.CSUSHPINSA",
                "source_id": "fred",
                "source_code": "CSUSHPINSA",
                "name": "Case-Shiller index",
            }
        ],
        rights_registry,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    with pytest.raises(PublicationRightsError, match="not cleared"):
        require_publication_clearance(attribution, purpose="test export")

    approved = deepcopy(rights_registry)
    provider = approved["provider_policies"]["fred"]
    provider["operational_release_gate"] = "approved_for_publication"
    provider["permission_evidence"] = [
        {
            "reference": "legal-review:fred-api",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2027-12-05",
        }
    ]
    override = approved["series_overrides"]["fred.CSUSHPINSA"]
    override["operational_release_gate"] = "approved_for_publication"
    override["permission_evidence"] = [
        {
            "reference": "licence:sp-cs",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2027-12-05",
        }
    ]
    approved_attribution = build_attribution_manifest(
        [
            {
                "series_id": "fred.CSUSHPINSA",
                "source_id": "fred",
                "source_code": "CSUSHPINSA",
                "name": "Case-Shiller index",
            }
        ],
        approved,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    require_publication_clearance(approved_attribution, purpose="test export")


def test_provider_rights_summary_includes_configured_sources_without_series(
    rights_registry: dict[str, Any],
) -> None:
    summary = build_provider_rights_summary(
        rights_registry,
        {"providers": [{"source_id": "fred", "series_count": 1}]},
    )
    assert len(summary) == 6
    assert summary["fred"]["series_in_snapshot"] == 1
    assert summary["cftc"]["series_in_snapshot"] == 0
    assert summary["cftc"]["terms_url"].startswith("https://")
    assert summary["fred"]["storage_archiving_status"] == "blocked_pending_written_clarification"
    assert summary["fred"]["automated_access_status"] == "api_key_required_terms_apply"
    assert summary["fred"]["license_name"].startswith("FRED/ALFRED")
    attribution = build_attribution_manifest(
        [
            {
                "series_id": "fred.DGS10",
                "source_id": "fred",
                "source_code": "DGS10",
                "name": "10-Year Treasury Constant Maturity Rate",
            }
        ],
        rights_registry,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert attribution["providers"][0]["license_name"].startswith("FRED/ALFRED")


def test_unknown_provider_cannot_silently_receive_generic_citation(
    rights_registry: dict[str, Any],
) -> None:
    with pytest.raises(RightsRegistryError, match="unknown provider"):
        resolve_series_rights(
            {"series_id": "unknown.A", "source_id": "unknown", "source_code": "A"},
            rights_registry,
            accessed_on=date(2026, 12, 5),
        )


def test_publication_approval_requires_all_scopes_and_unexpired_evidence(
    rights_registry: dict[str, Any],
) -> None:
    approved = deepcopy(rights_registry)
    provider = approved["provider_policies"]["fred"]
    provider["operational_release_gate"] = "approved_for_publication"
    provider["permission_evidence"] = [
        {
            "reference": "legal-review:fred-api",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2026-12-04",
        }
    ]
    override = approved["series_overrides"]["fred.CSUSHPINSA"]
    override["operational_release_gate"] = "approved_for_publication"
    override["permission_evidence"] = [
        {
            "reference": "licence:sp-cs",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2027-12-05",
        }
    ]
    expired = build_attribution_manifest(
        [{"series_id": "fred.CSUSHPINSA", "source_id": "fred", "source_code": "CSUSHPINSA"}],
        approved,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert expired["publication_clearance"]["cleared"] is False

    provider["permission_evidence"] = [
        {
            "reference": "legal-review:fred-api",
            "scope": ["public_display", "redistribution"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2027-12-05",
        }
    ]
    incomplete = build_attribution_manifest(
        [{"series_id": "fred.CSUSHPINSA", "source_id": "fred", "source_code": "CSUSHPINSA"}],
        approved,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert incomplete["publication_clearance"]["cleared"] is False


def test_publication_evidence_without_valid_expiry_is_rejected(
    rights_registry: dict[str, Any],
) -> None:
    approved = deepcopy(rights_registry)
    provider = approved["provider_policies"]["fred"]
    provider["operational_release_gate"] = "approved_for_publication"
    provider["permission_evidence"] = [
        {
            "reference": "legal-review:fred-api",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
        }
    ]
    override = approved["series_overrides"]["fred.CSUSHPINSA"]
    override["operational_release_gate"] = "approved_for_publication"
    override["permission_evidence"] = [
        {
            "reference": "licence:sp-cs",
            "scope": ["public_display", "redistribution", "commercial_use"],
            "reviewed_at": "2026-12-05",
            "expires_at": "2027-12-05",
        }
    ]
    attribution = build_attribution_manifest(
        [{"series_id": "fred.CSUSHPINSA", "source_id": "fred", "source_code": "CSUSHPINSA"}],
        approved,
        accessed_at=datetime(2026, 12, 5, tzinfo=UTC),
    )
    assert attribution["publication_clearance"]["cleared"] is False
