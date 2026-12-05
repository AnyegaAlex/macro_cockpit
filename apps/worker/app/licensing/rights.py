"""Resolve source attribution and fail-closed publication rights from the registry."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from string import Formatter
from typing import Any

RIGHTS_REGISTRY_PATH = (
    Path(__file__).resolve().parents[4] / "packages" / "series-registry" / "rights.json"
)
APPROVED_GATE = "approved_for_publication"


class RightsRegistryError(RuntimeError):
    """Raised when the source-rights registry is missing or invalid."""


class PublicationRightsError(RuntimeError):
    """Raised when a requested public export is not cleared by the rights registry."""


def load_rights_registry(path: Path | None = None) -> dict[str, Any]:
    """Load and minimally validate the versioned rights registry."""
    registry_path = path or RIGHTS_REGISTRY_PATH
    try:
        payload = json.loads(registry_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RightsRegistryError(f"cannot load source-rights registry: {registry_path}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise RightsRegistryError(f"unsupported source-rights registry: {registry_path}")
    if not isinstance(payload.get("provider_policies"), dict):
        raise RightsRegistryError("source-rights registry has no provider_policies object")
    if not isinstance(payload.get("series_overrides"), dict):
        raise RightsRegistryError("source-rights registry has no series_overrides object")
    return payload


def _has_publication_evidence(
    value: Any, required_scopes: Any = None, *, today: date | None = None
) -> bool:
    """Require evidence covering every requested scope and not yet expired."""
    if not isinstance(value, list):
        return False
    required = (
        {str(item).lower() for item in required_scopes}
        if isinstance(required_scopes, list)
        else {"public_display", "redistribution", "commercial_use"}
    )
    if not required:
        return False
    current_date = today or datetime.now(UTC).date()
    covered: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        reference = str(item.get("reference") or item.get("url") or "").strip()
        scope = item.get("scope")
        if not reference or not isinstance(scope, list):
            continue
        reviewed_at = item.get("reviewed_at")
        try:
            review_date = date.fromisoformat(str(reviewed_at))
        except (TypeError, ValueError):
            continue
        if review_date > current_date:
            continue
        expires_at = item.get("expires_at")
        if not expires_at:
            continue
        try:
            expiry = date.fromisoformat(str(expires_at))
        except ValueError:
            continue
        if expiry < current_date:
            continue
        covered.update(str(entry).lower() for entry in scope)
    return required.issubset(covered)


def _gate_is_cleared(policy: dict[str, Any]) -> bool:
    return policy.get("operational_release_gate") == APPROVED_GATE and _has_publication_evidence(
        policy.get("permission_evidence"),
        policy.get("required_permission_scopes"),
    )


def _dataset_url(source_id: str, series: dict[str, Any], provider: dict[str, Any]) -> str:
    code = str(series.get("source_code") or "")
    if source_id == "fred":
        return f"https://fred.stlouisfed.org/series/{code}"
    if source_id == "yahoo":
        return f"https://finance.yahoo.com/quote/{code}/"
    if source_id == "bis":
        return str(provider.get("dataset_url") or "https://data.bis.org/topics/CBPOL")
    if source_id == "cftc":
        report_type = "tff" if "_tff_" in str(series.get("series_id")) else "disagg"
        dataset_id = provider.get("datasets", {}).get(report_type, {}).get("dataset_id")
        return (
            f"https://publicreporting.cftc.gov/resource/{dataset_id}.json"
            if dataset_id
            else "https://publicreporting.cftc.gov/"
        )
    if source_id == "oecd":
        return str(provider.get("dataset", {}).get("url") or "https://data-explorer.oecd.org/")
    if source_id == "imf":
        return "https://data.imf.org/en/datasets/IMF.RES:WEO"
    return str(provider.get("api_endpoint") or "")


def _citation_for_series(
    series: dict[str, Any],
    provider: dict[str, Any],
    override: dict[str, Any],
    accessed_on: str,
) -> tuple[str | None, str]:
    source_id = str(series.get("source_id") or "")
    code = str(series.get("source_code") or "")
    series_id = str(series.get("series_id") or "")
    name = str(series.get("name") or series_id)
    source_url = str(override.get("source_url") or _dataset_url(source_id, series, provider))

    template = override.get("citation_template") or provider.get("citation_template")
    if source_id == "fred" and not override.get("citation_template"):
        return (
            f"{name} [{code}], retrieved via FRED, Federal Reserve Bank of St. Louis, "
            f"{source_url} (accessed {accessed_on}). Original-source citation has not "
            "been verified; consult the series-specific FRED Cite tab.",
            "original_source_unverified",
        )
    if source_id == "yahoo":
        return (
            "No approved citation format is recorded. Attribution does not permit "
            "automated collection or redistribution; upstream source and licence review required.",
            "not_cleared",
        )
    if not isinstance(template, str) or not template.strip():
        return (None, "citation_template_missing")
    template_fields = {field for _, field, _, _ in Formatter().parse(template) if field is not None}
    if not template_fields:
        # Provider-level narrative instructions are not silently presented as a citation.
        return (template, "citation_instruction_only")

    dataset_name = str(
        provider.get("dataset_name")
        or provider.get("dataset", {}).get("name")
        or provider.get("provider_name")
        or source_id
    )
    if source_id == "cftc":
        report_type = "tff" if "_tff_" in series_id else "disagg"
        dataset_name = str(
            provider.get("datasets", {}).get(report_type, {}).get("name")
            or "Commitments of Traders"
        )
        source_url = str(provider.get("datasets", {}).get(report_type, {}).get("url") or source_url)
    original_source = str(override.get("original_source") or provider.get("provider_name") or "")
    values = {
        "series_name": name,
        "series_id": series_id,
        "source_code": code,
        "accessed_on": accessed_on,
        "date": accessed_on,
        "year": accessed_on[:4],
        "dataset_name": dataset_name,
        "dataset_url": source_url,
        "doi_or_url": source_url,
        "data_source": original_source or dataset_name,
        "database_name": dataset_name,
        "report_name": dataset_name,
        "original_source": original_source or "Original source not verified",
    }
    try:
        citation = template.format_map(values)
    except (KeyError, ValueError):
        return (template, "citation_template_unresolved")
    unresolved = [field for _, field, _, _ in Formatter().parse(citation) if field]
    if unresolved:
        return (citation, "citation_template_unresolved")
    if source_id == "fred" and override.get("citation_template"):
        status = str(override.get("citation_format_status") or "series_override_unverified_format")
        return citation, status
    if provider.get("citation_format_status"):
        return citation, str(provider["citation_format_status"])
    return citation, "series_override" if override.get("citation_template") else "provider_template"


def resolve_series_rights(
    series: dict[str, Any],
    registry: dict[str, Any],
    *,
    accessed_on: date | str,
) -> dict[str, Any]:
    """Resolve one observed series against provider defaults and series overrides."""
    source_id = str(series.get("source_id") or "")
    series_id = str(series.get("series_id") or "")
    providers = registry["provider_policies"]
    provider = providers.get(source_id)
    if not isinstance(provider, dict):
        raise RightsRegistryError(f"series {series_id} references unknown provider {source_id!r}")
    override = registry["series_overrides"].get(series_id, {})
    if not isinstance(override, dict):
        raise RightsRegistryError(f"rights override for {series_id} must be an object")

    citation, citation_status = _citation_for_series(
        series,
        provider,
        override,
        accessed_on.isoformat() if isinstance(accessed_on, date) else str(accessed_on),
    )
    provider_cleared = _gate_is_cleared(provider)
    series_cleared = True if not override else _gate_is_cleared(override)
    blockers: list[str] = []
    if not provider_cleared:
        blockers.append(
            str(provider.get("operational_release_gate") or "provider_release_not_approved")
        )
    if override and not series_cleared:
        blockers.append(
            str(override.get("operational_release_gate") or "series_release_not_approved")
        )
    if source_id == "fred":
        review = provider.get("series_review", {})
        unverified_series = set(review.get("unverified_series", []))
        if series_id in unverified_series and not override.get("copyright_classification"):
            blockers.append("fred_series_rights_classification_unverified")
    release_cleared = not blockers

    return {
        "series_id": series_id,
        "source_id": source_id,
        "source_code": series.get("source_code"),
        "series_name": series.get("name"),
        "license_name": provider.get("license_name"),
        "license_url": provider.get("license_url") or (provider.get("references") or [None])[0],
        "original_source": (
            override.get("original_source")
            or (
                "not verified; consult the series-specific FRED Cite tab"
                if source_id == "fred"
                else provider.get("provider_name")
            )
        ),
        "copyright_classification": override.get("copyright_classification")
        or ("unverified_not_assumed_public_domain" if source_id == "fred" else None),
        "additional_rightsholder": override.get("additional_rightsholder"),
        "additional_restrictions": override.get("additional_restrictions"),
        "rights_review_state": override.get("rights_review_state"),
        "citation_text": citation,
        "citation_status": citation_status,
        "citation_requirement": override.get("citation_requirement")
        or provider.get("citation_requirement"),
        "source_url": override.get("source_url") or _dataset_url(source_id, series, provider),
        "series_reference_url": (override.get("references") or [None])[0],
        "terms_url": (provider.get("references") or [None])[0],
        "terms_urls": provider.get("references") or [],
        "required_notice": provider.get("required_notice"),
        "automated_access_status": provider.get("automated_access_status"),
        "storage_archiving_status": provider.get("storage_archiving_status"),
        "ai_or_software_development_status": provider.get("ai_or_software_development_status"),
        "additional_provider_restrictions": provider.get("summary"),
        "transformation_disclosure_required": provider.get(
            "transformation_disclosure_required", False
        ),
        "downstream_terms_notice_required": provider.get("downstream_terms_notice_required", False),
        "commercial_use_status": override.get("commercial_use_status")
        or provider.get("commercial_use_status"),
        "redistribution_status": override.get("third_party_distribution_status")
        or provider.get("third_party_distribution_status"),
        "operational_release_gate": override.get("operational_release_gate")
        or provider.get("operational_release_gate"),
        "vintage_method": series.get("vintage_method"),
        "transform": series.get("transform") or "level",
        "permission_evidence_present": _has_publication_evidence(
            override.get("permission_evidence")
            if override
            else provider.get("permission_evidence"),
            override.get("required_permission_scopes")
            if override
            else provider.get("required_permission_scopes"),
        ),
        "release_cleared": release_cleared,
        "release_blockers": blockers,
    }


def build_attribution_manifest(
    series: list[dict[str, Any]],
    registry: dict[str, Any],
    *,
    accessed_at: datetime,
    composites: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create per-series citations, provider grouping and lineage for actual report inputs."""
    accessed_on = accessed_at.astimezone(UTC).date()
    composite_items = composites or []
    contributor_map: dict[str, set[str]] = defaultdict(set)
    legacy_to_series_id = {
        str(item.get("legacy_id")): str(item["series_id"])
        for item in series
        if item.get("legacy_id") and item.get("series_id")
    }
    for composite in composite_items:
        for part in composite.get("parts_detail", []):
            if part.get("id"):
                legacy_id = str(part["id"])
                canonical_id = legacy_to_series_id.get(legacy_id, legacy_id)
                contributor_map[canonical_id].add(str(composite.get("name") or ""))

    rights = [resolve_series_rights(item, registry, accessed_on=accessed_on) for item in series]
    for item in rights:
        item["composite_contributors"] = sorted(contributor_map.get(str(item["series_id"]), set()))
        item["included_in_composite"] = bool(item["composite_contributors"])

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in rights:
        groups[str(item["source_id"])].append(item)
    providers: list[dict[str, Any]] = []
    for source_id, items in sorted(groups.items()):
        policy = registry["provider_policies"][source_id]
        providers.append(
            {
                "source_id": source_id,
                "provider_name": policy.get("provider_name", source_id),
                "citation_requirement": policy.get("citation_requirement"),
                "operational_release_gate": policy.get("operational_release_gate"),
                "license_name": policy.get("license_name"),
                "license_url": policy.get("license_url") or (policy.get("references") or [None])[0],
                "terms_url": (policy.get("references") or [None])[0],
                "terms_urls": policy.get("references") or [],
                "required_notice": policy.get("required_notice"),
                "series_count": len(items),
                "series_ids": [item["series_id"] for item in items],
                "release_cleared": all(item["release_cleared"] for item in items),
                "incomplete_citations": [
                    item["series_id"]
                    for item in items
                    if item["citation_status"] not in {"series_override", "provider_template"}
                ],
            }
        )

    blockers = [
        {
            "series_id": item["series_id"],
            "source_id": item["source_id"],
            "reasons": item["release_blockers"],
        }
        for item in rights
        if not item["release_cleared"]
    ]
    composite_lineage = [
        {
            "name": str(composite.get("name") or ""),
            "value": composite.get("value"),
            "contributing_series": [
                legacy_to_series_id.get(str(part.get("id")), str(part.get("id")))
                for part in composite.get("parts_detail", [])
                if part.get("id")
            ],
            "component_transformations": composite.get("component_transformations", []),
            "method": (
                "Series-specific transform; five-year rolling z-score; z-score clipped to ±5; "
                "month-end last-value alignment with bounded forward-fill; signed weighted mean "
                "normalized by absolute weights; configured composite inversion; at least two "
                "components and 50% coverage required."
            ),
        }
        for composite in composite_items
    ]
    return {
        "registry_version": registry.get("registry_version"),
        "rights_review_date": registry.get("reviewed_at"),
        "accessed_at": accessed_at.astimezone(UTC).isoformat(),
        "accessed_on": accessed_on.isoformat(),
        "series_count": len(rights),
        "providers": providers,
        "series": rights,
        "composite_lineage": composite_lineage,
        "transformation_disclosure": (
            "Derived outputs are not verbatim provider records. "
            "Configured transforms and five-year rolling z-scores are clipped to ±5. "
            "Values are month-end aligned and forward-filled within limits. "
            "Signed weighting, configured inversions and coverage gates produce composites."
        ),
        "publication_clearance": {
            "status": "approved" if not blockers else "blocked",
            "cleared": not blockers,
            "blocked_series_count": len(blockers),
            "blockers": blockers,
        },
    }


def build_provider_rights_summary(
    registry: dict[str, Any], attribution: dict[str, Any]
) -> dict[str, Any]:
    """Return provider policy statuses for every configured source, including unused ones."""
    used_counts = {
        str(item["source_id"]): int(item.get("series_count", 0))
        for item in attribution.get("providers", [])
    }
    series_by_provider: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in attribution.get("series", []):
        series_by_provider[str(item.get("source_id") or "")].append(item)
    result: dict[str, Any] = {}
    for source_id, policy in sorted(registry["provider_policies"].items()):
        result[str(source_id)] = {
            "provider_name": policy.get("provider_name", source_id),
            "citation_requirement": policy.get("citation_requirement"),
            "citation_template_available": bool(policy.get("citation_template")),
            "commercial_use_status": policy.get("commercial_use_status"),
            "redistribution_status": policy.get("third_party_distribution_status"),
            "operational_release_gate": policy.get("operational_release_gate"),
            "release_cleared": _gate_is_cleared(policy)
            and all(
                item.get("release_cleared") is True
                for item in series_by_provider.get(str(source_id), [])
            ),
            "permission_evidence_present": _has_publication_evidence(
                policy.get("permission_evidence"),
                policy.get("required_permission_scopes"),
            ),
            "license_name": policy.get("license_name"),
            "license_url": policy.get("license_url") or (policy.get("references") or [None])[0],
            "terms_url": (policy.get("references") or [None])[0],
            "terms_urls": policy.get("references") or [],
            "required_notice": policy.get("required_notice"),
            "automated_access_status": policy.get("automated_access_status"),
            "storage_archiving_status": policy.get("storage_archiving_status"),
            "ai_or_software_development_status": policy.get("ai_or_software_development_status"),
            "additional_provider_restrictions": policy.get("summary"),
            "transformation_disclosure_required": policy.get(
                "transformation_disclosure_required", False
            ),
            "downstream_terms_notice_required": policy.get(
                "downstream_terms_notice_required", False
            ),
            "reviewed_at": registry.get("reviewed_at"),
            "series_in_snapshot": used_counts.get(str(source_id), 0),
        }
    return result


def require_publication_clearance(attribution: dict[str, Any], *, purpose: str) -> None:
    """Raise before a public/redistributed export unless every included series is cleared."""
    clearance = attribution.get("publication_clearance", {})
    if (
        attribution.get("series_count", 0) > 0
        and clearance.get("cleared") is True
        and clearance.get("status") == "approved"
        and clearance.get("blocked_series_count") == 0
        and clearance.get("blockers") == []
    ):
        return
    blockers = clearance.get("blockers") or []
    examples = ", ".join(str(item.get("series_id", "unknown")) for item in blockers[:8])
    suffix = f" Examples: {examples}" if examples else ""
    raise PublicationRightsError(
        f"{purpose} is blocked by the source-rights registry: "
        f"{clearance.get('blocked_series_count', len(blockers))} series are not cleared.{suffix}"
    )
