"""Build the static dashboard exclusively from the vintage-aware PostgreSQL store."""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import math
from collections import defaultdict
from datetime import UTC, date, datetime, time
from html import escape as html_escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from macro_engine.legacy_dashboard import (
    COMPOSITES,
    FRED_SERIES,
    RULES,
    HtmlRenderer,
    MacroReport,
    ProviderResult,
    build_composite,
    build_composite_panel,
    classify_regime,
    compute_fisher,
    evaluate_rules,
    staleness_class,
)
from macro_engine.legacy_dashboard import (
    Observation as MacroObservation,
)
from macro_engine.legacy_dashboard import (
    Series as MacroSeries,
)
from macro_engine.legacy_dashboard import (
    Settings as MacroSettings,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.licensing.rights import (
    build_attribution_manifest,
    build_provider_rights_summary,
    load_rights_registry,
    require_publication_clearance,
)
from app.publish.snapshot_archive import store_and_materialize_report_history

logger = logging.getLogger(__name__)

_SERIES_AS_OF = text("""
    SELECT DISTINCT ON (o.series_id, o.obs_date)
        o.series_id, o.obs_date, o.vintage_date, o.value,
        s.source_id, s.source_code, s.name, s.unit, s.frequency,
        s.category, s.vintage_method
    FROM observation o
    JOIN series s ON s.series_id = o.series_id
    WHERE s.is_active AND o.vintage_date <= :as_of AND o.obs_date <= :as_of
    ORDER BY o.series_id, o.obs_date, o.vintage_date DESC
""")

_PROVIDER_STATUS = text("""
    SELECT
        s.source_id,
        s.name,
        s.status AS source_status,
        s.last_sync_at,
        r.status AS last_run_status,
        r.started_at AS last_run_started_at,
        r.finished_at AS last_run_finished_at,
        r.rows_fetched,
        r.rows_inserted,
        r.rows_skipped_missing,
        r.rows_skipped_future
    FROM source s
    LEFT JOIN LATERAL (
        SELECT status, started_at, finished_at, rows_fetched, rows_inserted,
               rows_skipped_missing, rows_skipped_future
        FROM ingestion_run
        WHERE source_id = s.source_id
        ORDER BY started_at DESC, run_id DESC
        LIMIT 1
    ) r ON true
    ORDER BY s.source_id
""")


class VintageStoreProvider:
    """Report-provider facade over rows already loaded from PostgreSQL."""

    name = "PostgreSQL vintage-aware store"

    def __init__(self, series_by_id: dict[str, MacroSeries]) -> None:
        self.series_by_id = series_by_id

    def fetch(self, run_id: str) -> ProviderResult:
        return ProviderResult(provider=self.name, series=self.series_by_id)


def _legacy_id(source_id: str, source_code: str, series_id: str) -> str:
    return source_code if source_id == "fred" else series_id.split(".", 1)[1]


def _fred_transform_map() -> dict[str, tuple[str, bool]]:
    return {s.series_id: (s.transform, s.pp_change) for s in FRED_SERIES}


async def load_vintage_series(
    engine: AsyncEngine, *, as_of: date
) -> tuple[dict[str, MacroSeries], list[dict[str, Any]]]:
    """Load the latest vintage known on as_of for each stored observation date."""
    async with engine.connect() as conn:
        result = await conn.execute(_SERIES_AS_OF, {"as_of": as_of})
        rows = list(result.mappings())

    values: dict[str, list[MacroObservation]] = defaultdict(list)
    metadata: dict[str, dict[str, Any]] = {}
    transforms = _fred_transform_map()
    for row in rows:
        legacy_id = _legacy_id(
            str(row["source_id"]), str(row["source_code"]), str(row["series_id"])
        )
        values[legacy_id].append(
            MacroObservation(
                datetime.combine(row["obs_date"], time.min, tzinfo=UTC),
                float(row["value"]),
                vintage_date=row["vintage_date"],
            )
        )
        if legacy_id not in metadata:
            transform, pp_change = transforms.get(legacy_id, ("level", False))
            metadata[legacy_id] = {
                "series_id": str(row["series_id"]),
                "legacy_id": legacy_id,
                "source_id": str(row["source_id"]),
                "source_code": str(row["source_code"]),
                "name": str(row["name"]),
                "unit": str(row["unit"]),
                "frequency": str(row["frequency"]),
                "category": str(row["category"]),
                "vintage_method": str(row["vintage_method"]),
                "transform": transform,
                "pp_change": pp_change,
            }

    series: dict[str, MacroSeries] = {}
    latest: list[dict[str, Any]] = []
    for legacy_id, observations in values.items():
        meta = metadata[legacy_id]
        observations.sort(key=lambda item: item.date)
        series[legacy_id] = MacroSeries(
            id=legacy_id,
            label=meta["name"],
            frequency=meta["frequency"],
            unit=meta["unit"],
            source=meta["source_id"],
            values=observations,
            transform_hint=meta["transform"],
            pp_change=meta["pp_change"],
            vintage_method=meta["vintage_method"],
        )
        last = observations[-1]
        observation_date = last.date.date()
        age_days = (as_of - observation_date).days
        latest.append(
            {
                **{
                    key: meta[key]
                    for key in (
                        "series_id",
                        "legacy_id",
                        "source_id",
                        "source_code",
                        "name",
                        "unit",
                        "frequency",
                        "category",
                        "vintage_method",
                        "transform",
                    )
                },
                "observation_date": observation_date.isoformat(),
                "vintage_date": last.vintage_date.isoformat() if last.vintage_date else None,
                "value": float(last.value),
                "age_days": age_days,
                "freshness": staleness_class(meta["frequency"], age_days),
            }
        )
    latest.sort(key=lambda item: (item["source_id"], item["series_id"]))
    return series, latest


async def load_provider_status(engine: AsyncEngine) -> list[dict[str, Any]]:
    """Load every configured source and its latest ingestion-run summary."""
    async with engine.connect() as conn:
        result = await conn.execute(_PROVIDER_STATUS)
        rows = list(result.mappings())
    output = []
    for row in rows:
        output.append(
            {
                "source_id": str(row["source_id"]),
                "name": str(row["name"]),
                "source_status": str(row["source_status"]),
                "last_sync_at": (row["last_sync_at"].isoformat() if row["last_sync_at"] else None),
                "last_run_status": row["last_run_status"],
                "last_run_started_at": (
                    row["last_run_started_at"].isoformat() if row["last_run_started_at"] else None
                ),
                "last_run_finished_at": (
                    row["last_run_finished_at"].isoformat() if row["last_run_finished_at"] else None
                ),
                "rows_fetched": row["rows_fetched"] or 0,
                "rows_inserted": row["rows_inserted"] or 0,
                "rows_skipped_missing": row["rows_skipped_missing"] or 0,
                "rows_skipped_future": row["rows_skipped_future"] or 0,
            }
        )
    return output


def _json_clean(value: Any) -> Any:
    """Convert analytics objects to strict JSON, replacing NaN/Infinity with null."""
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_clean(item) for item in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "item"):
        return _json_clean(value.item())
    if hasattr(value, "__dict__"):
        return _json_clean(vars(value))
    raise TypeError(f"Cannot serialise {type(value).__name__}")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(
            _json_clean(payload),
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    temp.replace(path)


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def _reports_index(output_dir: Path) -> list[dict[str, Any]]:
    reports_dir = output_dir / "reports"
    result = []
    for path in sorted(reports_dir.rglob("macro_report_*.html"), reverse=True):
        result.append(
            {
                "path": path.relative_to(output_dir).as_posix(),
                "name": path.name,
                "size_bytes": path.stat().st_size,
            }
        )
    return result[:500]


def _safe_http_url(value: Any) -> str | None:
    """Return a link target only for absolute HTTP(S) URLs."""
    candidate = str(value or "").strip()
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return candidate


def _append_report_attribution(report_path: Path, attribution: dict[str, Any]) -> None:
    """Append a generated source/citation and rights section to a standalone report."""
    if not report_path.exists():
        raise FileNotFoundError(f"report does not exist: {report_path}")
    html = report_path.read_text(encoding="utf-8")
    marker = '<section id="data-sources-and-citations"'
    if marker in html:
        html = html.split(marker, 1)[0] + "</body></html>"
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in attribution.get("series", []):
        grouped[str(item.get("source_id") or "unknown")].append(item)
    provider_meta = {str(item.get("source_id")): item for item in attribution.get("providers", [])}
    rows: list[str] = []
    for source_id, items in sorted(grouped.items()):
        meta = provider_meta.get(source_id, {})
        provider_name = html_escape(str(meta.get("provider_name") or source_id))
        rows.append(
            '<details class="data-source-group"><summary>'
            + provider_name
            + f" ({len(items)} series)</summary>"
        )
        required_notice = meta.get("required_notice")
        if required_notice:
            rows.append(
                '<p class="required-source-notice">' + html_escape(str(required_notice)) + "</p>"
            )
        provider_restrictions = meta.get("additional_provider_restrictions")
        provider_conditions = [
            ("Automated access", meta.get("automated_access_status")),
            ("Storage / archiving", meta.get("storage_archiving_status")),
            ("Software / AI development", meta.get("ai_or_software_development_status")),
        ]
        provider_conditions_html = "".join(
            "<li><strong>"
            + html_escape(label)
            + ":</strong> "
            + html_escape(str(value).replace("_", " "))
            + "</li>"
            for label, value in provider_conditions
            if value
        )
        if provider_restrictions or provider_conditions_html:
            rows.append(
                '<details class="provider-use-conditions">'
                "<summary>Provider use conditions</summary>"
                + ("<ul>" + provider_conditions_html + "</ul>" if provider_conditions_html else "")
                + (
                    "<p>" + html_escape(str(provider_restrictions)) + "</p>"
                    if provider_restrictions
                    else ""
                )
                + "</details>"
            )
        rows.append("<ul>")
        for item in items:
            name = html_escape(str(item.get("series_name") or item.get("series_id") or ""))
            sid = html_escape(str(item.get("series_id") or ""))
            citation = html_escape(str(item.get("citation_text") or "Citation text not available."))
            status = html_escape(
                str(item.get("operational_release_gate") or "rights status unreviewed")
            )
            citation_status = html_escape(
                str(item.get("citation_status") or "not verified").replace("_", " ")
            )
            commercial_status = html_escape(
                str(item.get("commercial_use_status") or "not reviewed")
            )
            redistribution_status = html_escape(
                str(item.get("redistribution_status") or "not reviewed")
            )
            automated_status = html_escape(
                str(item.get("automated_access_status") or "not reviewed")
            )
            storage_status = html_escape(
                str(item.get("storage_archiving_status") or "not reviewed")
            )
            ai_status = html_escape(
                str(item.get("ai_or_software_development_status") or "not reviewed")
            )
            citation_requirement = html_escape(
                str(item.get("citation_requirement") or "not reviewed")
            )
            license_name = html_escape(str(item.get("license_name") or "not identified"))
            additional_owner = html_escape(str(item.get("additional_rightsholder") or ""))
            copyright_class = html_escape(str(item.get("copyright_classification") or ""))
            additional_restrictions = html_escape(str(item.get("additional_restrictions") or ""))
            rights_detail = ""
            if additional_owner or copyright_class or additional_restrictions:
                detail_parts = [
                    f"Rightsholder: {additional_owner}" if additional_owner else "",
                    f"Copyright class: {copyright_class}" if copyright_class else "",
                    additional_restrictions,
                ]
                rights_detail = (
                    "<p><small>Series-level rights: "
                    + "; ".join(part for part in detail_parts if part)
                    + "</small></p>"
                )
            series_url = _safe_http_url(item.get("series_reference_url") or item.get("source_url"))
            terms_urls = (
                item.get("terms_urls")
                or meta.get("terms_urls")
                or [item.get("terms_url") or meta.get("terms_url")]
            )
            links: list[str] = []
            if series_url:
                safe_url = html_escape(series_url, quote=True)
                links.append(f'<a href="{safe_url}">Dataset / series</a>')
            for index, terms_url in enumerate(terms_urls):
                safe_terms = _safe_http_url(terms_url)
                if not safe_terms:
                    continue
                escaped_terms = html_escape(safe_terms, quote=True)
                links.append(f'<a href="{escaped_terms}">Official terms {index + 1}</a>')
            link_text = " · ".join(links)
            rows.append(
                f"<li><strong>{name}</strong> <code>{sid}</code>"
                f"<p>{citation}</p>"
                f"<small>Licence/terms: {license_name}. Citation: {citation_status}. "
                f"Rule: {citation_requirement}. Commercial use: {commercial_status}. "
                f"Redistribution: {redistribution_status}. "
                f"Automated access: {automated_status}. Storage/archiving: {storage_status}. "
                f"Software/AI development: {ai_status}. Publication gate: {status}.</small>"
                + rights_detail
                + (f"<p>{link_text}</p>" if link_text else "")
                + "</li>"
            )
        rows.append("</ul></details>")
    clearance = attribution.get("publication_clearance", {})
    clearance_text = (
        "CLEARED"
        if clearance.get("cleared") is True
        else f"BLOCKED ({clearance.get('blocked_series_count', 0)} series require rights review)"
    )
    disclosure = html_escape(str(attribution.get("transformation_disclosure") or ""))
    version = html_escape(str(attribution.get("registry_version") or "unknown"))
    composite_rows: list[str] = []
    for composite in attribution.get("composite_lineage", []):
        composite_name = html_escape(str(composite.get("name") or "Unnamed composite"))
        method = html_escape(str(composite.get("method") or ""))
        components: list[str] = []
        for component in composite.get("component_transformations", []):
            component_id = html_escape(str(component.get("series_id") or ""))
            transform = html_escape(str(component.get("transform") or "level"))
            weight = html_escape(str(component.get("weight", "")))
            components.append(
                f"<li><code>{component_id}</code>: transform {transform}; weight {weight}</li>"
            )
        if not components:
            components = [
                "<li>Contributor details unavailable in the current composite snapshot.</li>"
            ]
        composite_rows.append(
            f'<details class="composite-citation-lineage"><summary>{composite_name}</summary>'
            + f"<p>{method}</p><ul>"
            + "".join(components)
            + "</ul></details>"
        )
    composite_section = (
        "<h3>Composite input lineage</h3>" + "".join(composite_rows) if composite_rows else ""
    )
    section = (
        marker
        + ' aria-labelledby="data-sources-heading" class="data-sources-and-citations">'
        + '<h2 id="data-sources-heading">Data Sources and Citations</h2>'
        + f"<p>Publication rights status: <strong>{html_escape(clearance_text)}</strong>. "
        + f"Rights registry: {version}. Input series are listed below. "
        + "Composite contributors are identified in export metadata.</p>"
        + f"<p>{disclosure}</p>"
        + composite_section
        + "".join(rows)
        + "</section>"
    )
    if "</body>" in html:
        html = html.replace("</body>", section + "</body>", 1)
    else:
        html += section
    report_path.write_text(html, encoding="utf-8")


def _add_composite_component_transforms(
    composites: list[dict[str, Any]], latest_series: list[dict[str, Any]]
) -> None:
    """Attach the configured transform and weight for the components that contributed."""
    legacy_to_canonical = {
        str(item.get("legacy_id")): str(item["series_id"])
        for item in latest_series
        if item.get("legacy_id") and item.get("series_id")
    }
    specs = {spec.name: spec for spec in COMPOSITES}
    for composite in composites:
        spec = specs.get(str(composite.get("name")))
        if spec is None:
            continue
        contributed = {str(part.get("id")) for part in composite.get("parts_detail", [])}
        composite["component_transformations"] = [
            {
                "series_id": legacy_to_canonical.get(component.series_id, component.series_id),
                "transform": component.transform,
                "weight": component.weight,
            }
            for component in spec.components
            if component.series_id in contributed
        ]


def export_research_outputs(
    *,
    output_dir: Path,
    as_of: date,
    series: dict[str, MacroSeries],
    latest_series: list[dict[str, Any]],
    report_path: Path,
    allow_raw_series_exports: bool = False,
    source_catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Export current snapshot, derived history, health and downloadable files."""
    import pandas as pd  # type: ignore[import-untyped]

    data_dir = output_dir / "data"
    results = [build_composite(spec, series) for spec in COMPOSITES]
    valid_results = [item for item in results if item.is_valid]
    composites = [MacroReport._composite_to_dict(item, series) for item in valid_results]
    _add_composite_component_transforms(composites, latest_series)
    rights_registry = load_rights_registry()
    generated_at = datetime.now(UTC)
    source_attribution = build_attribution_manifest(
        latest_series,
        rights_registry,
        accessed_at=generated_at,
        composites=composites,
    )
    if allow_raw_series_exports:
        require_publication_clearance(
            source_attribution, purpose="raw provider-level CSV/JSON export"
        )
    provider_rights = build_provider_rights_summary(rights_registry, source_attribution)
    regime = classify_regime(results, series)
    alerts = evaluate_rules(RULES, series, as_of=datetime.combine(as_of, time.max, UTC))
    changes = MacroReport._build_changes(series, as_of=as_of)
    fisher = compute_fisher(series)

    panels = [build_composite_panel(spec, series) for spec in COMPOSITES]
    panels = [panel for panel in panels if panel is not None]
    frame = None
    if panels:
        frame = pd.DataFrame({panel.name: panel.composite for panel in panels}).sort_index()
        frame = frame.loc[frame.index.date <= as_of].dropna(how="all")

    history = []
    if frame is not None:
        for index, row in frame.iterrows():
            history.append(
                {
                    "date": index.date().isoformat(),
                    **{str(k): None if pd.isna(v) else float(v) for k, v in row.items()},
                }
            )

    provider_counts: dict[str, dict[str, Any]] = {}
    vintage_methods: dict[str, int] = {}
    for item in latest_series:
        bucket = provider_counts.setdefault(
            item["source_id"], {"series": 0, "fresh": 0, "aging": 0, "stale": 0}
        )
        bucket["series"] += 1
        state = item["freshness"]
        bucket[{"up": "fresh", "wn": "aging"}.get(state, "stale")] += 1
        method = item["vintage_method"]
        vintage_methods[method] = vintage_methods.get(method, 0) + 1

    for source in source_catalog or []:
        bucket = provider_counts.setdefault(
            source["source_id"], {"series": 0, "fresh": 0, "aging": 0, "stale": 0}
        )
        bucket.update(
            {
                "name": source["name"],
                "source_status": source["source_status"],
                "last_sync_at": source["last_sync_at"],
                "last_run_status": source["last_run_status"],
                "last_run_started_at": source["last_run_started_at"],
                "last_run_finished_at": source["last_run_finished_at"],
                "rows_fetched": source["rows_fetched"],
                "rows_inserted": source["rows_inserted"],
                "rows_skipped_missing": source["rows_skipped_missing"],
                "rows_skipped_future": source["rows_skipped_future"],
            }
        )

    history_basis = f"latest vintage available on {as_of.isoformat()} for each observation date"
    macro_state = {
        "as_of": as_of.isoformat(),
        "generated_at": generated_at.isoformat(),
        "regime": regime.__dict__ if regime else None,
        "composites": composites,
        "alerts": [MacroReport._alert_to_dict(item) for item in alerts],
        "changes": changes,
        "fisher": fisher.__dict__ if fisher else None,
        "series_count": len(latest_series),
        "source_count": len(provider_counts),
        "vintage_methods": vintage_methods,
        "history_basis": history_basis,
        "source_attribution": source_attribution,
        "transformation_disclosure": source_attribution["transformation_disclosure"],
    }
    provider_health = {
        "as_of": as_of.isoformat(),
        "providers": provider_counts,
        "series_count": len(latest_series),
        "vintage_methods": vintage_methods,
        "rights": {
            "registry_version": rights_registry.get("registry_version"),
            "reviewed_at": rights_registry.get("reviewed_at"),
            "providers": provider_rights,
            "series": source_attribution["series"],
            "publication_clearance": source_attribution["publication_clearance"],
        },
    }
    reports_index = _reports_index(output_dir)
    manifest = {
        "as_of": as_of.isoformat(),
        "generated_at": generated_at.isoformat(),
        "report": report_path.relative_to(output_dir).as_posix(),
        "historical_reports": len(reports_index),
        "series_count": len(latest_series),
        "history_basis": history_basis,
        "raw_observation_history_public": False,
        "raw_series_export_available": allow_raw_series_exports,
        "vintage_method_counts": vintage_methods,
        "rights_registry_version": rights_registry.get("registry_version"),
        "publication_clearance": source_attribution["publication_clearance"],
        "source_attribution": "data/source_attribution.json",
    }

    _write_json(data_dir / "macro_state.json", macro_state)
    _write_json(data_dir / "provider_health.json", provider_health)
    _write_json(data_dir / "source_attribution.json", source_attribution)
    _write_json(
        data_dir / "publication_rights.json",
        {
            "schema_version": 1,
            "registry_version": rights_registry.get("registry_version"),
            "accessed_on": source_attribution["accessed_on"],
            "series_count": source_attribution["series_count"],
            "publication_clearance": source_attribution["publication_clearance"],
        },
    )
    _write_json(
        data_dir / "composites_history.json",
        {
            "as_of": as_of.isoformat(),
            "history_basis": history_basis,
            "series": history,
            "source_attribution": source_attribution,
        },
    )
    _write_json(
        data_dir / "composites_history_metadata.json",
        {
            "as_of": as_of.isoformat(),
            "history_basis": history_basis,
            "source_attribution": source_attribution,
        },
    )
    _write_json(data_dir / "manifest.json", manifest)
    _write_json(output_dir / "reports" / "index.json", reports_index)
    _write_csv(data_dir / "composites_history.csv", history)
    raw_json = data_dir / "series_latest.json"
    raw_csv = data_dir / "series_latest.csv"
    raw_metadata = data_dir / "series_latest_metadata.json"
    if allow_raw_series_exports:
        _write_json(raw_json, latest_series)
        _write_csv(raw_csv, latest_series)
        _write_json(
            raw_metadata,
            {
                "as_of": as_of.isoformat(),
                "source_attribution": source_attribution,
            },
        )
    else:
        raw_json.unlink(missing_ok=True)
        raw_csv.unlink(missing_ok=True)
        raw_metadata.unlink(missing_ok=True)
    return manifest


async def build_static_site(
    engine: AsyncEngine,
    *,
    output_dir: Path,
    as_of: date | None = None,
    allow_raw_series_exports: bool = False,
) -> dict[str, Any]:
    """Build HTML and exports using only PostgreSQL vintage-filtered observations."""
    effective_as_of = as_of or datetime.now(UTC).date()
    series, latest = await load_vintage_series(engine, as_of=effective_as_of)
    source_catalog = await load_provider_status(engine)
    if not series:
        raise RuntimeError("No stored observations are available; refusing an empty publication")

    reports_dir = output_dir / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    report_settings = MacroSettings(
        output_path=reports_dir / "latest.html",
        archive_dir=reports_dir,
        cache_dir=output_dir / ".unused-cache",
        write_feature_store=False,
        as_of_date=effective_as_of,
    )
    report = MacroReport(
        providers=[VintageStoreProvider(series)],
        composites=COMPOSITES,
        rules=RULES,
        renderer=HtmlRenderer(),
        settings=report_settings,
    )
    latest_report_path = await asyncio.to_thread(report.run)
    archived_reports = list(reports_dir.rglob("macro_report_*.html"))
    if not archived_reports:
        raise RuntimeError(
            f"Report renderer returned {latest_report_path}, but wrote no timestamped archive"
        )
    report_path = max(archived_reports, key=lambda path: path.stat().st_mtime_ns)
    manifest = export_research_outputs(
        output_dir=output_dir,
        as_of=effective_as_of,
        series=series,
        latest_series=latest,
        report_path=report_path,
        allow_raw_series_exports=allow_raw_series_exports,
        source_catalog=source_catalog,
    )
    macro_state = json.loads((output_dir / "data" / "macro_state.json").read_text(encoding="utf-8"))
    attribution = json.loads(
        (output_dir / "data" / "source_attribution.json").read_text(encoding="utf-8")
    )
    _append_report_attribution(report_path, attribution)
    _append_report_attribution(latest_report_path, attribution)
    _write_json(output_dir / "reports" / "index.json", _reports_index(output_dir))
    archive = await store_and_materialize_report_history(
        engine,
        output_dir=output_dir,
        as_of_date=effective_as_of,
        report_path=report_path,
        macro_state=macro_state,
        metadata=manifest,
    )
    manifest["historical_reports"] = len(archive)
    _write_json(output_dir / "data" / "manifest.json", manifest)
    return manifest
