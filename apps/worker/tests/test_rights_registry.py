from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
SERIES_PATH = ROOT / "packages" / "series-registry" / "series.json"
RIGHTS_PATH = ROOT / "packages" / "series-registry" / "rights.json"


def load_documents() -> tuple[dict[str, Any], dict[str, Any]]:
    series = json.loads(SERIES_PATH.read_text(encoding="utf-8"))
    rights = json.loads(RIGHTS_PATH.read_text(encoding="utf-8"))
    return series, rights


def test_rights_registry_covers_every_configured_provider() -> None:
    series, rights = load_documents()
    active_provider_ids = {item["source_id"] for item in series["series"]}
    assert set(rights["provider_policies"]) == active_provider_ids
    assert rights["audit_summary"]["configured_series_total"] == len(series["series"])
    assert rights["audit_summary"]["configured_providers"] == {
        source_id: sum(item["source_id"] == source_id for item in series["series"])
        for source_id in sorted(active_provider_ids)
    }


def test_every_series_override_references_a_configured_series() -> None:
    series, rights = load_documents()
    configured_ids = {item["series_id"] for item in series["series"]}
    override_ids = set(rights["series_overrides"])
    assert override_ids <= configured_ids
    assert all(
        item in rights["series_overrides"]
        for item in (
            "fred.BAMLC0A0CM",
            "fred.BAMLH0A0HYM2",
            "fred.CHNGDPNQDSMEI",
            "fred.CLVMNACSCAB1GQEA19",
            "fred.CSUSHPINSA",
            "fred.JPNRGDPEXP",
            "fred.MICH",
            "fred.MORTGAGE30US",
            "fred.UMCSENT",
            "fred.VIXCLS",
        )
    )
    yahoo_ids = {item["series_id"] for item in series["series"] if item["source_id"] == "yahoo"}
    assert {item for item in override_ids if item.startswith("yahoo.")} == yahoo_ids


def test_fred_copyright_review_counts_are_explicit_and_not_overgeneralised() -> None:
    _, rights = load_documents()
    audit = rights["audit_summary"]
    fred = rights["provider_policies"]["fred"]
    assert audit["fred_series_api_metadata_reviewed"] == 83
    assert audit["fred_copyright_note_series"] == 10
    assert audit["fred_copyright_classifications_verified"] == 10
    assert audit["fred_series_without_copyright_word_in_api_notes"] == 73
    assert audit["fred_other_73_classification"] == ("not verified; not marked public domain")
    assert fred["series_review"]["classification_of_other_73"] == (
        "not_verified; absence of the word in API notes is not recorded as "
        "proof of public-domain status"
    )


def test_restricted_series_have_explicit_non_clearance_gates() -> None:
    _, rights = load_documents()
    overrides = rights["series_overrides"]
    for series_id in ("fred.BAMLC0A0CM", "fred.BAMLH0A0HYM2", "fred.CSUSHPINSA"):
        assert overrides[series_id]["copyright_classification"] == (
            "copyrighted_pre_approval_required"
        )
        assert overrides[series_id]["operational_release_gate"].startswith("blocked_")
    assert rights["provider_policies"]["fred"]["operational_release_gate"].startswith("blocked_")
    assert rights["provider_policies"]["yahoo"]["operational_release_gate"].startswith("blocked_")
    assert rights["provider_policies"]["imf"]["operational_release_gate"].startswith("blocked_")
    assert rights["audit_summary"]["written_permissions_verified"] == 0
    assert rights["audit_summary"]["public_or_commercial_release_clearances_verified"] == 0


def test_world_bank_is_future_policy_not_an_integrated_provider() -> None:
    series, rights = load_documents()
    configured_ids = {item["source_id"] for item in series["series"]}
    assert "worldbank" not in configured_ids
    assert rights["future_provider_policies"]["worldbank"]["integration_status"] == "not_integrated"
    assert rights["future_provider_policies"]["worldbank"]["configured_series_count"] == 0
    assert rights["provider_policies"]["imf"]["transformation_disclosure_required"] is True
    assert rights["provider_policies"]["imf"]["downstream_terms_notice_required"] is True


def test_all_provider_policies_include_terms_and_unresolved_release_state() -> None:
    _, rights = load_documents()
    for source_id, policy in rights["provider_policies"].items():
        assert policy["references"], source_id
        assert policy["operational_release_gate"].startswith(("blocked_", "conditional_")), (
            source_id
        )
        assert policy["permission_evidence"] == [], source_id
        assert set(policy["required_permission_scopes"]) == {
            "public_display",
            "redistribution",
            "commercial_use",
        }, source_id
        assert policy["citation_requirement"], source_id
        assert policy["license_name"], source_id
        assert policy["license_url"].startswith("https://"), source_id
