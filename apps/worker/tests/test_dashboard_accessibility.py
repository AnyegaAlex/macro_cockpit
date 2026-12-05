from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HTML_PATH = ROOT / "site" / "index.html"
CSS_PATH = ROOT / "site" / "assets" / "site.css"
JS_PATH = ROOT / "site" / "assets" / "app.js"


class DashboardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs)))


def dashboard() -> tuple[str, DashboardParser]:
    content = HTML_PATH.read_text(encoding="utf-8")
    parser = DashboardParser()
    parser.feed(content)
    return content, parser


def test_skip_link_targets_main_content_before_site_header() -> None:
    content, parser = dashboard()
    ids = {attrs.get("id") for _, attrs in parser.elements}
    skip_links = [
        attrs for tag, attrs in parser.elements if tag == "a" and attrs.get("class") == "skip-link"
    ]
    assert skip_links == [{"class": "skip-link", "href": "#main-content"}]
    assert "main-content" in ids
    assert content.index('class="skip-link"') < content.index("<header")
    assert ("main", next(attrs for tag, attrs in parser.elements if tag == "main"))[1][
        "tabindex"
    ] == "-1"


def test_in_page_navigation_targets_real_sections() -> None:
    _, parser = dashboard()
    ids = {attrs.get("id") for _, attrs in parser.elements}
    time_elements = {attrs.get("id") for tag, attrs in parser.elements if tag == "time"}
    assert {"as-of", "generated-at"} <= time_elements
    for tag, attrs in parser.elements:
        href = attrs.get("href") or ""
        if tag == "a" and href.startswith("#"):
            assert href[1:] in ids
    for section_id in ("overview", "history", "indicators", "sources", "reports"):
        section = next(
            attrs
            for tag, attrs in parser.elements
            if tag == "section" and attrs.get("id") == section_id
        )
        assert section.get("aria-labelledby")


def test_async_status_and_report_pagination_are_announced() -> None:
    _, parser = dashboard()
    statuses = [attrs for _, attrs in parser.elements if attrs.get("role") == "status"]
    assert any(
        attrs.get("id") == "run-status" and attrs.get("aria-live") == "polite" for attrs in statuses
    )
    assert any(
        attrs.get("id") == "reports-page" and attrs.get("aria-live") == "polite"
        for attrs in statuses
    )
    assert all(
        attrs.get("aria-busy") == "true"
        for _, attrs in parser.elements
        if attrs.get("id")
        in {
            "composite-cards",
            "history-chart",
            "changes-body",
            "alerts-list",
            "source-grid",
            "report-history",
        }
    )


def test_tables_have_scoped_headers_and_chart_has_data_alternative() -> None:
    _, parser = dashboard()
    headers = [attrs for tag, attrs in parser.elements if tag == "th"]
    assert headers
    assert all(attrs.get("scope") in {"col", "row"} for attrs in headers)
    ids = {attrs.get("id") for _, attrs in parser.elements}
    assert {"history-table-head", "history-table-body", "history-chart-description"} <= ids
    assert any(
        tag == "details" and attrs.get("class") == "chart-data-details"
        for tag, attrs in parser.elements
    )
    assert any(
        tag == "table" and attrs.get("aria-describedby") == "changes-help"
        for tag, attrs in parser.elements
    )


def test_no_script_fallback_and_decorative_elements_are_marked() -> None:
    _, parser = dashboard()
    assert any(tag == "noscript" for tag, _ in parser.elements)
    decorative = {"brand-mark", "live-dot", "eyebrow-line"}
    found = {
        attrs.get("class")
        for _, attrs in parser.elements
        if attrs.get("class") in decorative and attrs.get("aria-hidden") == "true"
    }
    assert found == decorative


def test_dashboard_script_resets_busy_state_and_renders_explicit_failure_state() -> None:
    script = JS_PATH.read_text(encoding="utf-8")
    assert "function showUnavailable()" in script
    assert "finally{\n    setDashboardBusy(false);\n  }" in script
    assert 'setAttribute("aria-current","location")' in script
    assert "function renderChartTable(rows, keys)" in script
    assert "status--'+tone+'" in script


def test_dashboard_css_provides_focus_scroll_and_status_styles() -> None:
    css = CSS_PATH.read_text(encoding="utf-8")
    for rule in (
        ".skip-link:focus",
        ":focus-visible",
        "scroll-margin-top",
        ".status--success",
        ".status--warning",
        ".status--error",
        ".status--neutral",
    ):
        assert rule in css
