"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const appSource = fs.readFileSync(path.join(__dirname, "..", "assets", "app.js"), "utf8");

class FakeElement {
  constructor(id) {
    this.id = id;
    this.attributes = {};
    this.listeners = {};
    this.innerHTML = "";
    this.textContent = "";
    this.hidden = false;
    this.disabled = false;
    this.href = "";
  }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  getAttribute(name) { return this.attributes[name] ?? null; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
}

async function runDashboard({ fail = false } = {}) {
  const ids = [
    "run-status", "as-of", "generated-at", "series-count", "provider-count",
    "vintage-methods", "regime-name", "regime-description", "composite-cards",
    "history-chart", "history-chart-description", "history-basis", "chart-legend",
    "chart-start-label", "chart-end-label", "history-table-head", "history-table-body",
    "changes-body", "alerts-list", "source-grid", "report-history", "report-pagination",
    "reports-page", "reports-newer", "reports-older", "footer-version", "raw-series-downloads",
    "latest-report",
  ];
  const elements = Object.fromEntries(ids.map(id => [id, new FakeElement(id)]));
  const documentListeners = {};
  const document = {
    getElementById(id) {
      if (!elements[id]) throw new Error("Unexpected element lookup: " + id);
      return elements[id];
    },
    addEventListener(name, callback) { documentListeners[name] = callback; },
    querySelectorAll() { return []; },
  };
  const responses = {
    "./data/macro_state.json": {
      as_of: "2026-12-05",
      generated_at: "2026-12-05T18:00:00+00:00",
      series_count: 1,
      source_count: 1,
      vintage_methods: { provider: 1 },
      regime: { name: "Expansion", description: "Test regime" },
      composites: [{ name: "GROWTH", value: 0.5, parts: [] }],
      changes: [{ label: "UST 10Y", level: "4.1%", change_value: 0.1, change_str: "+10bp", z_str: "+0.4", last_obs: "2026-12-04" }],
      alerts: [],
    },
    "./data/composites_history.json": {
      history_basis: "Latest vintage available on 2026-12-05",
      series: [{ date: "2026-12-03", GROWTH: 0.3 }, { date: "2026-12-04", GROWTH: 0.5 }],
    },
    "./data/provider_health.json": {
      providers: {
        fred: {
          name: "FRED / ALFRED", source_status: "active", last_run_status: "failed",
          series: 1, fresh: 0, aging: 0, stale: 1,
          last_run_finished_at: "2026-12-05T17:00:00+00:00", rows_inserted: 0,
        },
      },
      rights: {
        registry_version: "2026-12-05.1",
        providers: {
          fred: {
            release_cleared: false,
            license_name: "FRED/ALFRED API terms and series copyright classes",
            commercial_use_status: "blocked_pending_written_clarification",
            redistribution_status: "blocked_pending_written_permission",
            citation_requirement: "series_specific",
            terms_url: "https://fred.stlouisfed.org/legal/terms/",
            terms_urls: [
              "https://fred.stlouisfed.org/legal/terms/",
              "https://fred.stlouisfed.org/docs/api/terms_of_use.html",
            ],
            required_notice: "This product uses the FRED API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.",
            automated_access_status: "api_key_required_terms_apply",
            storage_archiving_status: "blocked_pending_written_clarification",
            ai_or_software_development_status: "blocked_pending_written_clarification",
            additional_provider_restrictions: "FRED API storage and software development terms need written clarification.",
          },
        },
        series: [{
          source_id: "fred",
          series_id: "fred.DGS10",
          series_name: "10-Year Treasury Constant Maturity Rate",
          citation_text: "Original-source citation has not been verified; consult the FRED Cite tab.",
          citation_status: "original_source_unverified",
          operational_release_gate: "blocked_pending_written_clarification",
          copyright_classification: "unverified_not_assumed_public_domain",
          additional_restrictions: "Series owner permission has not been verified.",
          source_url: "https://fred.stlouisfed.org/series/DGS10",
          terms_url: "https://fred.stlouisfed.org/legal/terms/",
        }],
      },
    },
    "./data/manifest.json": {
      raw_series_export_available: false,
      report: "reports/latest.html",
      as_of: "2026-12-05",
      history_basis: "Latest vintage available on 2026-12-05",
    },
    "./reports/index.json": [{
      name: "Weekly research report",
      path: "reports/2026-12-05.html",
      snapshot_path: "data/2026-12-05.json",
      modified_at: "2026-12-05T17:00:00+00:00",
      size_bytes: 2048,
    }],
  };
  const fetch = async requestPath => {
    if (fail && requestPath === "./data/macro_state.json") {
      return { ok: false, status: 503, json: async () => ({}) };
    }
    return { ok: true, status: 200, json: async () => responses[requestPath] };
  };
  const context = { document, window: {}, fetch, console, setTimeout, clearTimeout };
  vm.runInNewContext(appSource, context, { filename: "app.js" });
  documentListeners.DOMContentLoaded();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
  return elements;
}

test("successful snapshot renders times, chart data and provider failure state", async () => {
  const elements = await runDashboard();
  assert.equal(elements["run-status"].textContent, "Snapshot published");
  assert.equal(elements["as-of"].getAttribute("datetime"), "2026-12-05");
  assert.match(elements["generated-at"].textContent, /Generated 2026-12-05 18:00 UTC/);
  assert.match(elements["history-chart"].innerHTML, /aria-labelledby=/);
  assert.match(elements["history-table-head"].innerHTML, /scope="col"/);
  assert.match(elements["history-table-body"].innerHTML, /scope="row"/);
  assert.match(elements["history-table-body"].innerHTML, /0\.50σ/);
  assert.match(elements["changes-body"].innerHTML, /<time datetime="2026-12-04">/);
  assert.match(elements["source-grid"].innerHTML, /status--error/);
  assert.match(elements["source-grid"].innerHTML, /<time datetime="2026-12-05T17:00:00\+00:00">/);
  assert.match(elements["source-grid"].innerHTML, /Not cleared for publication/);
  assert.match(elements["source-grid"].innerHTML, /Licence \/ terms/);
  assert.match(elements["source-grid"].innerHTML, /FRED\/ALFRED API terms and series copyright classes/);
  assert.match(elements["source-grid"].innerHTML, /Official terms 2/);
  assert.match(elements["source-grid"].innerHTML, /not endorsed or certified/);
  assert.match(elements["source-grid"].innerHTML, /Automated access/);
  assert.match(elements["source-grid"].innerHTML, /Storage \/ archiving/);
  assert.match(elements["source-grid"].innerHTML, /Provider-specific conditions/);
  assert.match(elements["source-grid"].innerHTML, /FRED API storage and software development terms need written clarification/);
  assert.match(elements["source-grid"].innerHTML, /Series citations and rights \(1\)/);
  assert.match(elements["source-grid"].innerHTML, /Original-source citation has not been verified/);
  assert.match(elements["source-grid"].innerHTML, /Series-level rights/);
  assert.match(elements["source-grid"].innerHTML, /Series owner permission has not been verified/);
  assert.match(elements["source-grid"].innerHTML, /https:\/\/fred\.stlouisfed\.org\/legal\/terms\//);
  assert.match(elements["report-history"].innerHTML, /<time datetime="2026-12-05T17:00:00\+00:00">/);
  assert.match(elements["report-history"].innerHTML, /aria-label="Open report: Weekly research report"/);
  assert.equal(elements["reports-page"].textContent, "Showing 1-1 of 1 reports");
  for (const id of ["composite-cards", "history-chart", "changes-body", "alerts-list", "source-grid", "report-history"]) {
    assert.equal(elements[id].getAttribute("aria-busy"), "false");
  }
});

test("failed required snapshot fetch replaces loading states with unavailable states", async () => {
  const elements = await runDashboard({ fail: true });
  assert.match(elements["run-status"].textContent, /Snapshot unavailable/);
  assert.match(elements["composite-cards"].innerHTML, /could not be loaded/);
  assert.match(elements["history-chart"].innerHTML, /could not be loaded/);
  assert.match(elements["changes-body"].innerHTML, /could not be loaded/);
  assert.match(elements["alerts-list"].innerHTML, /could not be loaded/);
  assert.match(elements["source-grid"].innerHTML, /could not be loaded/);
  assert.match(elements["report-history"].innerHTML, /could not be loaded/);
  for (const id of ["composite-cards", "history-chart", "changes-body", "alerts-list", "source-grid", "report-history"]) {
    assert.equal(elements[id].getAttribute("aria-busy"), "false");
  }
});
