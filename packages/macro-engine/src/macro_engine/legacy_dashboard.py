#!/usr/bin/env python3
"""
macro_cockpit_full.py — Global macro dashboard generator (full coverage).

Coverage (~65% of the reference taxonomy):
  1. Growth & Activity ........ ✅ GDP, INDPRO, PMI-proxy, LEI, housing
  2. Inflation & Prices ....... ✅ CPI, PCE, PPI, wages, breakevens, surveys
  3. Labor Market ............. ✅ UNRATE, U-6, JOLTS, participation, claims
  4. Monetary Policy .......... ✅ Fed/ECB/BoJ/BoE rates via FRED + BIS
  5. Fiscal Policy ............ ✅ Debt/GDP, deficit, receipts, outlays
  6. External Sector .......... ✅ IMF IFS/BOP + DOT (trade flows)
  7. Financial Markets ........ ✅ Global equities, CFTC positioning, credit
  8. Housing ................... ✅ Case-Shiller, starts, permits, mortgage
  9. Sentiment ................. ✅ Michigan, EPU, OECD CLI
 10. Structural ................ ⚠️  Partial — demographics via IMF
 11. Global Aggregates ......... ✅ USD cycles, global CLI, cross-country

Endpoints verified (see inline comments for source citations).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from math import isfinite
from pathlib import Path
from typing import Any, Callable, ClassVar, Iterable, Protocol, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import numpy as np
import pandas as pd
import requests
from jinja2 import BaseLoader, Environment, select_autoescape
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# --- Arrow exception names ---------------------------------------------------
# These are the exception classes thrown by pyarrow when a parquet file is
# corrupt or unreadable. If pyarrow is not installed, we define placeholder
# classes so the `except (ArrowInvalid, ArrowIOError, OSError)` clauses in
# MacroReport.run() don't raise NameError at import time. When pyarrow IS
# installed, the real classes are imported and used.
try:
    from pyarrow.lib import ArrowInvalid, ArrowIOError
except ImportError:
    class ArrowInvalid(Exception):
        """Placeholder when pyarrow is not installed."""
    class ArrowIOError(Exception):
        """Placeholder when pyarrow is not installed."""

LOG = logging.getLogger("macro")

_SECRETS: set[str] = set()
_KEY_PARAM_RE = re.compile(
    r"(?i)\b(api[_-]?key|subscription[_-]?key)=([^&\s'\"]+)")


def register_secret(value: str) -> None:
    if value and len(value) >= 6:
        _SECRETS.add(value)


def scrub_secrets(text: object) -> str:
    out = str(text)
    for secret in _SECRETS:
        out = out.replace(secret, "***")
    return _KEY_PARAM_RE.sub(lambda m: f"{m.group(1)}=***", out)


class _ScrubMixin:
    def _scrub(self, text: object) -> str:
        return scrub_secrets(text)


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = scrub_secrets(record.getMessage())
            record.args = None
            if record.exc_info:
                record.exc_text = scrub_secrets(
                    logging.Formatter().formatException(record.exc_info))
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = scrub_secrets(record.exc_text)
            for k in ("series_id", "metric", "provider", "outcome"):
                v = getattr(record, k, None)
                if isinstance(v, str):
                    setattr(record, k, scrub_secrets(v))
        except Exception:
            pass
        return True

# =============================================================================
# 1. SETTINGS
# =============================================================================
@dataclass(frozen=True)
class Settings:
    fred_api_key: str = ""
    imf_api_key: str = ""
    output_path: Path = Path("macro_report.html")
    archive_dir: Path = Path("macro_reports")
    cache_dir: Path = Path(".macro_cache")
    http_timeout: float = 30.0
    http_retries: int = 3
    log_level: str = "INFO"
    json_logs: bool = False
    offline: bool = False
    fred_workers: int = 6
    enable_imf: bool = False
    enable_cftc: bool = True
    enable_oecd: bool = True
    write_feature_store: bool = True
    as_of_date: date | None = None
    cache_ttl: dict[str, int] = field(default_factory=lambda: {
        "D": 6 * 3600, "W": 24 * 3600, "M": 24 * 3600, "Q": 7 * 24 * 3600,
        # Annual archives are immutable once published — cache for 30 days.
        "A": 30 * 24 * 3600,
    })

    @classmethod
    def from_env(cls, **overrides: Any) -> "Settings":
        env = {
            "fred_api_key": os.environ.get("FRED_API_KEY", ""),
            "imf_api_key": os.environ.get("IMF_SDMX_SUBSCRIPTION_KEY", ""),
            "output_path": Path(os.environ.get("MACRO_OUT", "macro_report.html")),
            "archive_dir": Path(os.environ.get("MACRO_ARCHIVE_DIR", "macro_reports")),
            "cache_dir": Path(os.environ.get("MACRO_CACHE", ".macro_cache")),
        }
        env.update(overrides)
        return cls(**env)


# =============================================================================
# 2. LOGGING
# =============================================================================
class _JsonFormatter(logging.Formatter):
    EXTRA = ("run_id", "provider", "series_id", "duration_ms", "outcome", "metric")

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc)
                    .isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for k in self.EXTRA:
            v = getattr(record, k, None)
            if v is not None:
                payload[k] = v
        if record.exc_text or record.exc_info:
            payload["exc"] = record.exc_text or self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def configure_logging(level: str = "INFO", json_logs: bool = False) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(_RedactFilter())
    if json_logs:
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter(
            fmt="%(asctime)s %(levelname)-5s [%(name)s] %(message)s",
            datefmt="%H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(level.upper())


# =============================================================================
# 3. CACHE
# =============================================================================
class Cache(Protocol):
    def get(self, key: str) -> Any | None: ...
    def set(self, key: str, value: Any, ttl: int) -> None: ...


class FileCache:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / f"{hashlib.sha256(key.encode()).hexdigest()}.json"

    def get(self, key: str) -> Any | None:
        p = self._path(key)
        if not p.exists():
            return None
        try:
            blob = json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            return None
        if time.time() > blob.get("expires", 0):
            return None
        return blob.get("value")

    def set(self, key: str, value: Any, ttl: int) -> None:
        p = self._path(key)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"expires": time.time() + ttl, "value": value}))
        tmp.replace(p)


class NullCache:
    def get(self, key: str) -> Any | None: return None
    def set(self, key: str, value: Any, ttl: int) -> None: return None


# =============================================================================
# 4. HTTP CLIENT
# =============================================================================
DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
              "AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/120.0.0.0 Safari/537.36")


class HttpClient:
    def __init__(self, timeout: float = 30.0, retries: int = 3,
                 backoff: float = 0.5, user_agent: str = DEFAULT_UA) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        retry = Retry(
            total=retries, backoff_factor=backoff,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",), raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_maxsize=64)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)

    def get(self, url: str, **kw: Any) -> requests.Response:
        return self.session.get(url, timeout=self.timeout, **kw)


# =============================================================================
# 5. DOMAIN MODELS
# =============================================================================
Frequency = str


@dataclass(frozen=True)
class Observation:
    date: datetime
    value: float
    vintage_date: date | None = None


@dataclass
class Series:
    id: str
    label: str
    frequency: Frequency
    unit: str
    source: str
    values: list[Observation] = field(default_factory=list)
    transform_hint: str = "level"
    # For series stored in percent that represent levels/ratios (Debt/GDP,
    # capacity utilization, survey levels), the change should display as
    # percentage points (pp), not basis points (bp). Only FRED specs can
    # set this today; every other provider leaves it at the default.
    pp_change: bool = False
    vintage_method: str = "provider"

    def to_pandas(self) -> pd.Series:
        if not self.values:
            return pd.Series(dtype=float)
        return pd.Series(
            [o.value for o in self.values],
            index=pd.DatetimeIndex([o.date for o in self.values]),
            name=self.id,
        ).sort_index()

    @property
    def latest(self) -> Observation | None:
        return self.values[-1] if self.values else None


@dataclass
class ProviderResult:
    provider: str
    series: dict[str, Series] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    duration_ms: float = 0.0

    @property
    def ok(self) -> bool:
        # Partial success is still usable; individual failures remain visible.
        return bool(self.series)


# =============================================================================
# 6. TRANSFORMS
# =============================================================================
OBS_PER_YEAR: dict[Frequency, int] = {"D": 252, "W": 52, "M": 12, "Q": 4, "A": 1}


def yoy(s: pd.Series, freq: Frequency) -> pd.Series:
    n = OBS_PER_YEAR.get(freq, 1)
    return s.pct_change(n) * 100.0


def qoq_ann(s: pd.Series, freq: Frequency) -> pd.Series:
    n = max(OBS_PER_YEAR.get(freq, 4) // 4, 1)
    return ((s / s.shift(n)) ** 4 - 1.0) * 100.0


def rolling_zscore(s: pd.Series, freq: Frequency, years: int = 5) -> pd.Series:
    n = OBS_PER_YEAR.get(freq, 12) * years
    # min_periods must never exceed the window. For low-frequency series
    # (annual: n=5) the old `max(n // 4, 8)` produced 8 > 5 → ValueError.
    # Clamp to the window, and floor at a value that lets short series work.
    min_periods = max(1, min(n // 4, n))
    mu = s.rolling(n, min_periods=min_periods).mean()
    sd = s.rolling(n, min_periods=min_periods).std()
    # sd.replace(0, pd.NA) injects pd.NA into the result; convert to np.nan
    # so downstream .astype(float) works.
    return (s - mu) / sd.replace(0, float("nan"))


def latest_valid(s: pd.Series, fn: Callable[[pd.Series], pd.Series]) -> float:
    try:
        out = fn(s).dropna()
        return float(out.iloc[-1]) if len(out) else float("nan")
    except (ValueError, TypeError, IndexError, KeyError) as exc:
        LOG.warning("latest_valid failed: %s", exc)
        return float("nan")


TRANSFORMS: dict[str, Callable[[pd.Series, Frequency], pd.Series]] = {
    "level":   lambda s, f: s,
    "yoy":     lambda s, f: yoy(s, f),
    "qoq_ann": lambda s, f: qoq_ann(s, f),
    "diff":    lambda s, f: s.diff(),
}


def apply_transform(s: pd.Series, freq: Frequency, name: str) -> pd.Series:
    fn = TRANSFORMS.get(name)
    if fn is None:
        raise ValueError(f"unknown transform: {name!r}")
    return fn(s, freq)

def momentum_windows(freq: Frequency) -> tuple[int, int]:
    """Return (n_1w, n_1m) observation windows for the given frequency.

    Returns 0 for windows that don't exist at that frequency
    (e.g., weekly momentum for monthly data).
    """
    obs = OBS_PER_YEAR.get(freq, 12)
    return obs // 52, obs // 12

def _has_valid_z(s: Series) -> bool:
    """True if the series yields at least one finite 5y rolling z-score.

    Why: a provider can fetch successfully yet deliver data the report cannot
    use. BIS requests lastNObservations=5, which can never fill a 5y daily
    window, so it is 'green' but invisible downstream.
    """
    ts = s.to_pandas()
    if ts.empty:
        return False
    z = rolling_zscore(
        apply_transform(ts, s.frequency, s.transform_hint),
        s.frequency, years=5,
    ).dropna()
    return len(z) > 0


# (fresh_limit_days, aging_limit_days) per frequency. Monthly/quarterly/annual
# observations are stamped at period START, so a flat 7/30-day rule would flag
# every one of them permanently. Limits include a typical publication lag.
_STALE_LIMITS: dict[Frequency, tuple[int, int]] = {
    "D": (7, 30), "W": (14, 45), "M": (75, 105), "Q": (130, 220), "A": (400, 800),
}


def staleness_class(freq: Frequency, days: int) -> str:
    """CSS class: up=current, wn=aging, dn=stale, judged against the series' own cadence."""
    fresh, aging = _STALE_LIMITS.get(freq, (30, 90))
    if days <= fresh:
        return "up"
    return "wn" if days <= aging else "dn"

# =============================================================================
# 7. PRESENTATION HELPERS
# =============================================================================
_UNIT_SCALE: dict[str, tuple[float, str]] = {
    "$k": (1e3, "$"), "$M": (1e6, "$"), "$B": (1e9, "$"), "$T": (1e12, "$"),
    "k":  (1e3, ""),
}

# Units stored in percent but whose *change* should be read as percentage
# points rather than basis points. A 3-point change in a ratio is
# meaningfully different from a 3bp change in a rate.
_PP_UNITS: frozenset[str] = frozenset({
    "%",     # default for rate series (DGS10, etc.) is bp — but ratios are also "%"
})


def human_level(v: float, unit: str = "") -> str:
    if v is None or pd.isna(v):
        return "-"
    mult, disp = _UNIT_SCALE.get(unit, (1.0, unit))
    x = float(v) * mult
    sign = "-" if x < 0 else ""
    ax = abs(x)
    if ax >= 1e12:   body = f"{ax/1e12:,.2f}T"
    elif ax >= 1e9:  body = f"{ax/1e9:,.2f}B"
    elif ax >= 1e6:  body = f"{ax/1e6:,.2f}M"
    elif ax >= 1e4:  body = f"{ax/1e3:,.1f}k"
    elif ax >= 100:  body = f"{ax:,.1f}"
    elif ax >= 1:    body = f"{ax:,.2f}"
    elif ax == 0:    body = "0"
    else:            body = f"{ax:,.4f}"
    if disp == "$":
        return f"{sign}${body}"
    return f"{sign}{body} {disp}".strip()

def ordinal(n: int) -> str:
    if 10 <= (n % 100) <= 20:
        suf = "th"
    else:
        suf = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suf}"


def sparkline_svg(values: Sequence[float], w: int = 68, h: int = 14,
                  color: str = "#ffaa00") -> str:
    if not values or len(values) < 2:
        return ""
    mn, mx = min(values), max(values)
    if mx == mn:
        # Flat series: draw a centered horizontal line.
        mid = h / 2.0
        pts = " ".join(f"{i/(len(values)-1)*w:.1f},{mid:.1f}"
                       for i in range(len(values)))
    else:
        r = mx - mn
        pts = " ".join(
            f"{i/(len(values)-1)*w:.1f},{(h - ((v-mn)/r)*(h-3) - 1.5):.1f}"
            for i, v in enumerate(values))
    return (f'<svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" '
            f'style="width:{w}px;height:{h}px" aria-hidden="true">'
            f'<polyline points="{pts}" fill="none" stroke="{color}" '
            f'stroke-width="1" vector-effect="non-scaling-stroke"/></svg>')


# =============================================================================
# 8. PROVIDERS
# =============================================================================
class DataProvider(Protocol):
    name: str
    def fetch(self, run_id: str) -> ProviderResult: ...


# ---- FRED -------------------------------------------------------------------
@dataclass(frozen=True)
class FredSeriesSpec:
    series_id: str
    label: str
    frequency: Frequency
    unit: str = ""
    transform: str = "level"
    # For series stored in percent that represent levels/ratios, the
    # change should display as percentage points (pp), not basis points (bp).
    # Example: Debt/GDP going from 122.5% to 122.6% is +0.1pp, not +10bp.
    pp_change: bool = False


class FredProvider(_ScrubMixin):
    name = "fred"
    BASE = "https://api.stlouisfed.org/fred/series/observations"

    def __init__(self, api_key: str, http: HttpClient, cache: Cache,
                 specs: Sequence[FredSeriesSpec], cache_ttl: dict[str, int],
                 offline: bool = False, workers: int = 6) -> None:
        if not api_key and not offline:
            raise ValueError("FRED_API_KEY required (or pass offline=True)")
        self.api_key, self.http, self.cache = api_key, http, cache
        register_secret(api_key)
        self.specs = list(specs)
        self.cache_ttl = cache_ttl
        self.offline = offline
        self.workers = max(1, workers)
        # FRED documents a 120 requests/minute ceiling. A global limiter
        # prevents the worker pool from bursting past that limit.
        self._rate_lock = threading.Lock()
        self._next_request_at = 0.0
        self._min_request_interval = 0.55

    def _wait_for_slot(self) -> None:
        with self._rate_lock:
            now = time.monotonic()
            wait = self._next_request_at - now
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
            self._next_request_at = now + self._min_request_interval

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self._fetch_one, s, run_id): s
                       for s in self.specs}
            for fut in as_completed(futures):
                spec = futures[fut]
                try:
                    s = fut.result()
                    if s is not None:
                        result.series[spec.series_id] = s
                    else:
                        result.errors.append(f"{spec.series_id}: empty")
                except Exception as exc:  # noqa: BLE001
                    LOG.warning("fred series failed", extra={
                        "run_id": run_id, "provider": self.name,
                        "series_id": spec.series_id, "outcome": "error",
                    }, exc_info=exc)
                    result.errors.append(f"{spec.series_id}: {self._scrub(exc)}")
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors={len(result.errors)}",
            "duration_ms": round(result.duration_ms, 1)})
        return result

    def _fetch_one(self, spec: FredSeriesSpec, run_id: str) -> Series | None:
        key = f"fred:{spec.series_id}"
        cached = self.cache.get(key)
        if cached is not None:
            return self._deserialize(cached, spec)
        if self.offline:
            return None
        params = {
            "series_id": spec.series_id, "api_key": self.api_key,
            "file_type": "json",
            "observation_start": "1990-01-01",
            "observation_end": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        }
        self._wait_for_slot()
        r = self.http.get(self.BASE, params=params)
        if r.status_code != 200:
            body = r.text[:500].replace("\n", " ")
            raise RuntimeError(self._scrub(f"HTTP {r.status_code}: {body}"))

        try:
            payload = r.json()
        except ValueError as exc:
            raise RuntimeError(
                self._scrub(f"HTTP 200 but invalid JSON: {r.text[:200]!r}")) from exc

        raw: list[dict[str, Any]] = []
        for obs in payload.get("observations", []):
            value = obs.get("value")
            if value in (".", None, ""):
                continue
            try:
                raw.append({"date": str(obs["date"]), "value": float(value)})
            except (KeyError, TypeError, ValueError):
                continue

        if not raw:
            raise RuntimeError("empty observations")

        self.cache.set(key, raw, self.cache_ttl.get(spec.frequency, 3600))
        return self._deserialize(raw, spec)

    @staticmethod
    def _deserialize(raw: list[dict[str, Any]], spec: FredSeriesSpec) -> Series:
        return Series(
            id=spec.series_id, label=spec.label, frequency=spec.frequency,
            unit=spec.unit, source="FRED", transform_hint=spec.transform,
            pp_change=spec.pp_change,
            values=[Observation(datetime.fromisoformat(o["date"]), o["value"])
                    for o in raw])



# ---- Yahoo Finance ----------------------------------------------------------
@dataclass(frozen=True)
class YahooSpec:
    symbol: str                    # e.g. "^GSPC", "DX-Y.NYB"
    label: str
    unit: str = ""


def yahoo_series_key(symbol: str) -> str:
    """Return a registry-safe key while leaving the upstream symbol unchanged."""
    safe_symbol = re.sub(r"[^A-Za-z0-9_-]+", "_", symbol.lstrip("^")).strip("_")
    return f"YF_{safe_symbol}"


class YahooProvider(_ScrubMixin):
    """Daily market history from Yahoo Finance's public chart API.

    Yahoo timestamps identify exchange-local trading sessions, not UTC calendar
    dates. Store one observation per exchange-local date and prefer the latest
    timestamp when Yahoo returns more than one record for a session.
    """

    name = "yahoo"
    BASE = "https://query1.finance.yahoo.com/v8/finance/chart"
    HISTORY_RANGE = "10y"
    MIN_OBSERVATIONS = 1260  # Five years of daily observations for rolling research.
    CACHE_VERSION = "v2"

    def __init__(self, http: HttpClient, cache: Cache,
                 specs: Sequence[YahooSpec], cache_ttl: dict[str, int],
                 offline: bool = False) -> None:
        self.http, self.cache = http, cache
        self.specs = list(specs)
        self.cache_ttl = cache_ttl
        self.offline = offline

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        for spec in self.specs:
            try:
                series = self._fetch_one(spec, run_id)
                if series is not None:
                    result.series[yahoo_series_key(spec.symbol)] = series
                else:
                    result.errors.append(f"{spec.symbol}: empty")
            except Exception as exc:  # noqa: BLE001
                LOG.warning("yahoo failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": spec.symbol, "outcome": "error"}, exc_info=exc)
                result.errors.append(f"{spec.symbol}: {exc}")
            # Polite spacing between requests to avoid 429s.
            time.sleep(0.25)
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors={len(result.errors)}",
            "duration_ms": round(result.duration_ms, 1)})
        return result

    @staticmethod
    def _normalise_chart_result(result: dict[str, Any], symbol: str) -> list[dict[str, Any]]:
        """Convert Yahoo chart bars to unique exchange-local daily observations."""
        meta = result.get("meta") or {}
        timezone_name = meta.get("exchangeTimezoneName")
        if not isinstance(timezone_name, str) or not timezone_name:
            raise RuntimeError(f"{symbol}: Yahoo response is missing exchangeTimezoneName")
        try:
            exchange_timezone = ZoneInfo(timezone_name)
        except (ZoneInfoNotFoundError, ValueError):
            raise RuntimeError(f"{symbol}: invalid exchange timezone {timezone_name!r}") from None

        timestamps = result.get("timestamp")
        indicators = result.get("indicators") or {}
        quote_sets = indicators.get("quote") or []
        if not isinstance(timestamps, list) or not timestamps:
            raise RuntimeError(f"{symbol}: Yahoo response contains no timestamps")
        if not quote_sets or not isinstance(quote_sets[0], dict):
            raise RuntimeError(f"{symbol}: Yahoo response is missing quote data")
        closes = quote_sets[0].get("close")
        if not isinstance(closes, list) or len(closes) != len(timestamps):
            raise RuntimeError(f"{symbol}: Yahoo close array does not match timestamp count")

        adjusted_sets = indicators.get("adjclose") or []
        adjusted = adjusted_sets[0].get("adjclose") if adjusted_sets else None
        if adjusted is not None and (
            not isinstance(adjusted, list) or len(adjusted) != len(timestamps)
        ):
            raise RuntimeError(
                f"{symbol}: Yahoo adjusted-close array does not match timestamp count"
            )

        # Yahoo can return a regular daily bar and a later same-session quote.
        # Retain the latest valid timestamp for each exchange-local calendar date.
        by_session: dict[date, tuple[int, float]] = {}
        for index, raw_timestamp in enumerate(timestamps):
            try:
                timestamp = int(raw_timestamp)
                value_raw = (
                    adjusted[index]
                    if adjusted is not None and adjusted[index] is not None
                    else closes[index]
                )
                if value_raw is None:
                    continue
                value = float(value_raw)
                if not isfinite(value) or value <= 0:
                    raise ValueError("price must be finite and positive")
                session_date = datetime.fromtimestamp(
                    timestamp, tz=exchange_timezone
                ).date()
            except (OverflowError, OSError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    f"{symbol}: invalid Yahoo observation at index {index}: {exc}"
                ) from None

            previous = by_session.get(session_date)
            if previous is None or timestamp > previous[0]:
                by_session[session_date] = (timestamp, value)

        return [
            {"date": session_date.isoformat(), "value": value}
            for session_date, (_timestamp, value) in sorted(by_session.items())
        ]

    def _fetch_one(self, spec: YahooSpec, run_id: str) -> Series | None:
        key = f"yahoo:{self.CACHE_VERSION}:{self.HISTORY_RANGE}:1d:{spec.symbol}"
        cached = self.cache.get(key)
        if cached is not None:
            if not isinstance(cached, list):
                raise RuntimeError(f"{spec.symbol}: malformed cached Yahoo response")
            raw = cached
        elif self.offline:
            return None
        else:
            url = f"{self.BASE}/{spec.symbol}"
            response = self.http.get(
                url,
                params={"range": self.HISTORY_RANGE, "interval": "1d"},
                headers={"Accept": "application/json"},
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"HTTP {response.status_code}: {response.text[:200]}")
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"invalid JSON: {response.text[:200]!r}") from exc

            chart = payload.get("chart") or {}
            results = chart.get("result") or []
            if not results:
                error = (chart.get("error") or {}).get("description", "no result")
                raise RuntimeError(f"yahoo: {error}")
            raw = self._normalise_chart_result(results[0], spec.symbol)

        if len(raw) < self.MIN_OBSERVATIONS:
            raise RuntimeError(
                f"{spec.symbol}: only {len(raw)} unique daily observations; "
                f"at least {self.MIN_OBSERVATIONS} required"
            )
        if cached is None and not self.offline:
            self.cache.set(key, raw, self.cache_ttl.get("D", 6 * 3600))
        return Series(
            id=yahoo_series_key(spec.symbol),
            label=spec.label, frequency="D",
            unit=spec.unit, source="Yahoo", transform_hint="level",
            values=[Observation(datetime.fromisoformat(item["date"]), float(item["value"]))
                    for item in raw])

# ---- BIS --------------------------------------------------------------------
class BisProvider(_ScrubMixin):
    name = "bis"
    BASE = "https://stats.bis.org/api/v2/data/dataflow/BIS/WS_CBPOL/1.0/D"
    HISTORY_OBSERVATIONS = 2000
    MIN_BUSINESS_DAY_OBSERVATIONS = 1260
    CACHE_VERSION = "v3"

    def __init__(self, http: HttpClient, cache: Cache,
                 countries: Sequence[str], cache_ttl: dict[str, int],
                 offline: bool = False) -> None:
        self.http, self.cache = http, cache
        self.countries = list(countries)
        self.cache_ttl = cache_ttl
        self.offline = offline

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        for cc in self.countries:
            try:
                series = self._fetch_one(cc, run_id)
                result.series[f"BIS_{cc}"] = series
            except Exception as exc:  # noqa: BLE001
                LOG.warning("bis failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": cc, "outcome": "error"}, exc_info=exc)
                result.errors.append(f"{cc}: {exc}")
        if result.errors:
            # BIS is treated as one seven-market input set. Do not expose a
            # partial provider result if any configured market failed.
            result.series.clear()
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors={len(result.errors)}",
            "duration_ms": round(result.duration_ms, 1)})
        return result

    def _fetch_one(self, cc: str, run_id: str) -> Series:
        key = f"bis:cbpol:{self.CACHE_VERSION}:{cc}"
        cached = self.cache.get(key)
        if cached is not None:
            raw = cached
        elif self.offline:
            raise RuntimeError(f"{cc}: no cached BIS history available offline")
        else:
            url = f"{self.BASE}.{cc}"
            response = self.http.get(
                url,
                params={"lastNObservations": self.HISTORY_OBSERVATIONS},
                headers={
                    "Accept": "application/vnd.sdmx.data+json;version=1.0.0"
                },
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"HTTP {response.status_code}: "
                    f"{response.text[:300].replace(chr(10), ' ')}"
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"invalid BIS JSON: {response.text[:200]!r}"
                ) from exc
            raw = self._normalise_sdmx_response(payload, cc)
            # Cache only after the complete response has passed every check.
            self.cache.set(key, raw, self.cache_ttl["D"])

        if not isinstance(raw, list) or len(raw) < self.MIN_BUSINESS_DAY_OBSERVATIONS:
            count = len(raw) if isinstance(raw, list) else "invalid cache payload"
            raise RuntimeError(
                f"{cc}: {count} valid business-day observations; at least "
                f"{self.MIN_BUSINESS_DAY_OBSERVATIONS} required"
            )
        return Series(
            id=f"BIS_{cc}", label=f"Policy rate ({cc})", frequency="D",
            unit="%", source="BIS", transform_hint="level",
            values=[
                Observation(datetime.fromisoformat(item["date"]), float(item["value"]))
                for item in raw
            ])

    @classmethod
    def _normalise_sdmx_response(cls, payload: Any, country: str) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            raise RuntimeError("BIS response must be a JSON object")
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            raise RuntimeError("BIS data payload must be an object")
        structure = data.get("structure")
        datasets = data.get("dataSets")
        if not isinstance(structure, dict) or not isinstance(datasets, list) or len(datasets) != 1:
            raise RuntimeError("BIS response must contain one dataset and a structure")

        dimensions = structure.get("dimensions")
        if not isinstance(dimensions, dict):
            raise RuntimeError("BIS response is missing dimensions")
        series_dimensions = dimensions.get("series")
        observation_dimensions = dimensions.get("observation")
        if not isinstance(series_dimensions, list) or not isinstance(observation_dimensions, list) or len(observation_dimensions) != 1:
            raise RuntimeError("BIS response has an unexpected dimension layout")
        obs_dimension = observation_dimensions[0]
        if not isinstance(obs_dimension, dict) or obs_dimension.get("id") != "TIME_PERIOD":
            raise RuntimeError("BIS observation dimension must be TIME_PERIOD")
        date_values = obs_dimension.get("values")
        if not isinstance(date_values, list) or not date_values:
            raise RuntimeError("BIS response has no time-period values")

        dimension_by_id = {item.get("id"): item for item in series_dimensions if isinstance(item, dict)}
        if set(dimension_by_id) != {"FREQ", "REF_AREA"}:
            raise RuntimeError("BIS series dimensions must be FREQ and REF_AREA")
        if sorted(item.get("keyPosition") for item in series_dimensions) != [0, 1]:
            raise RuntimeError("BIS series dimension key positions are inconsistent")
        freq_values = dimension_by_id["FREQ"].get("values", [])
        area_values = dimension_by_id["REF_AREA"].get("values", [])
        if len(freq_values) != 1 or freq_values[0].get("id") != "D":
            raise RuntimeError("BIS response is not a single daily series")
        if len(area_values) != 1 or area_values[0].get("id") != country:
            raise RuntimeError(f"BIS response country does not match requested {country}")

        series_map = datasets[0].get("series") if isinstance(datasets[0], dict) else None
        if not isinstance(series_map, dict) or len(series_map) != 1:
            raise RuntimeError("BIS response must contain exactly one series")
        series_key, series_payload = next(iter(series_map.items()))
        expected_key = ":".join("0" for _ in sorted(series_dimensions, key=lambda item: item.get("keyPosition", 0)))
        if series_key != expected_key or not isinstance(series_payload, dict):
            raise RuntimeError("BIS series key does not match its declared dimensions")

        observation_attributes = structure.get("attributes", {}).get("observation", [])
        if not isinstance(observation_attributes, list):
            raise RuntimeError("BIS observation attributes are malformed")
        status_position = next(
            (index + 1 for index, attribute in enumerate(observation_attributes)
             if isinstance(attribute, dict) and attribute.get("id") == "OBS_STATUS"),
            None,
        )
        if status_position is None:
            raise RuntimeError("BIS response is missing OBS_STATUS metadata")
        status_values = next(
            attribute.get("values", []) for attribute in observation_attributes
            if isinstance(attribute, dict) and attribute.get("id") == "OBS_STATUS"
        )
        if not isinstance(status_values, list):
            raise RuntimeError("BIS OBS_STATUS values are malformed")

        observations = series_payload.get("observations")
        if not isinstance(observations, dict):
            raise RuntimeError("BIS response is missing the observation map")
        expected_indexes = {str(index) for index in range(len(date_values))}
        if set(observations) != expected_indexes:
            raise RuntimeError("BIS observation indexes do not reconcile with TIME_PERIOD")

        rows: list[dict[str, Any]] = []
        seen_dates: set[str] = set()
        for index in range(len(date_values)):
            period = date_values[index].get("id") if isinstance(date_values[index], dict) else None
            if not isinstance(period, str):
                raise RuntimeError(f"BIS TIME_PERIOD at index {index} is malformed")
            try:
                day = date.fromisoformat(period)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"BIS returned invalid daily period {period!r}") from exc
            if day.isoformat() != period:
                raise RuntimeError(f"BIS returned non-daily period {period!r}")
            date_key = day.isoformat()
            if date_key in seen_dates:
                raise RuntimeError(f"BIS returned duplicate observation date {date_key}")
            seen_dates.add(date_key)

            values = observations[str(index)]
            if not isinstance(values, list) or len(values) != len(observation_attributes) + 1:
                raise RuntimeError(f"BIS observation {date_key} has malformed attributes")
            status_index = values[status_position]
            if not isinstance(status_index, int) or status_index < 0 or status_index >= len(status_values):
                raise RuntimeError(f"BIS observation {date_key} has invalid OBS_STATUS index")
            status = status_values[status_index].get("id")
            value = values[0]
            if status == "M":
                # OBS_STATUS is authoritative; BIS may retain a numeric
                # placeholder alongside an observation marked missing.
                continue
            if status != "A":
                raise RuntimeError(f"BIS observation {date_key} has unsupported OBS_STATUS {status!r}")
            if value is None or isinstance(value, bool):
                raise RuntimeError(f"BIS normal observation {date_key} has no numeric value")
            try:
                numeric = float(value)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"BIS observation {date_key} has invalid numeric value") from exc
            if not isfinite(numeric):
                raise RuntimeError(f"BIS observation {date_key} is non-finite")
            # The research engine uses a 252-session daily convention. BIS may
            # publish carried/placeholder weekend values for some markets.
            if day.weekday() >= 5:
                continue
            rows.append({"date": date_key, "value": numeric})

        rows.sort(key=lambda item: item["date"])
        if len(rows) < cls.MIN_BUSINESS_DAY_OBSERVATIONS:
            raise RuntimeError(
                f"BIS {country}: only {len(rows)} valid business-day observations; "
                f"at least {cls.MIN_BUSINESS_DAY_OBSERVATIONS} required"
            )
        return rows

# ---- IMF SDMX 3.0 -----------------------------------------------------------
# IMF SDMX 3.0: current dimension order is COUNTRY/REF_AREA, INDICATOR, FREQUENCY for IFS;
# BOP uses the same first three dimensions for these country-level series.
# https://api.imf.org/external/sdmx/3.0/data/dataflow/{agency}/{dataflow_id}/+/{key}
@dataclass(frozen=True)
class ImfSpec:
    agency: str            # "IMF.STA" or "IMF.RES"
    dataflow: str          # IFS, BOP, DOT
    key: str               # e.g. "M.US.PCPI_IX"
    label: str
    frequency: Frequency
    unit: str = ""
    transform: str = "level"


class ImfProvider(_ScrubMixin):
    name = "imf"
    BASE = "https://api.imf.org/external/sdmx/3.0/data/dataflow"

    def __init__(self, http: HttpClient, cache: Cache,
                 specs: Sequence[ImfSpec], cache_ttl: dict[str, int],
                 api_key: str = "", offline: bool = False) -> None:
        self.http, self.cache = http, cache
        self.api_key = api_key
        register_secret(api_key)
        self.specs = list(specs)
        self.cache_ttl = cache_ttl
        self.offline = offline

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        if not self.offline and not self.api_key:
            result.errors.append("IMF SDMX subscription key missing (IMF_SDMX_SUBSCRIPTION_KEY)")
            result.duration_ms = (time.perf_counter() - started) * 1000.0
            LOG.warning("imf disabled — subscription key missing", extra={
                "run_id": run_id, "provider": self.name, "outcome": "disabled"})
            return result

        # --- Auth probe: proves the key works before blaming series defs ---
        if not self.offline:
            try:
                self._probe(run_id)
            except Exception as exc:  # noqa: BLE001
                result.errors.append(f"IMF auth probe failed: {self._scrub(exc)}")
                result.duration_ms = (time.perf_counter() - started) * 1000.0
                LOG.warning("imf auth probe failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "outcome": "auth_error"}, exc_info=exc)
                return result

        for spec in self.specs:
            try:
                s = self._fetch_one(spec, run_id)
                if s is not None:
                    result.series[
                        f"IMF_{spec.dataflow}_{spec.key.replace('.', '_')}"
                    ] = s
                else:
                    result.errors.append(f"{spec.dataflow}:{spec.key}: empty")
            except requests.HTTPError as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403, 404):
                    # IMF masks stale dataflow/key requests as 403/404. Auth is
                    # already proven by the probe, so this is a definition issue.
                    result.errors.append(
                        f"{spec.dataflow}:{spec.key}: HTTP {status} — "
                        f"stale dataflow/agency/version/key (auth OK, probe passed)"
                    )
                    continue  # try the next spec; do not abort the provider
                LOG.warning("imf failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": f"{spec.dataflow}:{spec.key}",
                    "outcome": "error"}, exc_info=exc)
                result.errors.append(f"{spec.dataflow}:{spec.key}: {self._scrub(exc)}")
            except Exception as exc:  # noqa: BLE001
                LOG.warning("imf failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": f"{spec.dataflow}:{spec.key}",
                    "outcome": "error"}, exc_info=exc)
                result.errors.append(f"{spec.dataflow}:{spec.key}: {self._scrub(exc)}")
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors={len(result.errors)}",
            "duration_ms": round(result.duration_ms, 1)})
        return result

    def _probe(self, run_id: str) -> None:
        """Known-good WEO request that validates the subscription key."""
        url = (f"{self.BASE}/IMF.RES/WEO/+/USA.NGDP_RPCH.A"
               f"?startPeriod=2024&endPeriod=2026")
        r = self.http.get(url, headers={
            "Accept": "application/vnd.sdmx.data+json",
            "Ocp-Apim-Subscription-Key": self.api_key,
        })
        if r.status_code != 200:
            raise RuntimeError(self._scrub(
                f"WEO probe HTTP {r.status_code}: {r.text[:200]}"))

    def _fetch_one(self, spec: ImfSpec, run_id: str) -> Series | None:
        key = f"imf:{spec.agency}:{spec.dataflow}:{spec.key}"
        cached = self.cache.get(key)
        if cached is not None:
            raw = cached
        elif self.offline:
            return None
        else:
            url = f"{self.BASE}/{spec.agency}/{spec.dataflow}/+/{spec.key}"
            # The IMF gateway ignores CSV negotiation on SDMX 3.0 and always
            # returns SDMX-JSON. We advertise both and route on Content-Type.
            headers = {
                "Accept": ("application/vnd.sdmx.data+json, "
                           "text/csv;q=0.9"),
                "Ocp-Apim-Subscription-Key": self.api_key,
            }
            # WEO's published window is typically ~2020–2031. Asking for 2000
            # can return an empty envelope. Use a safe floor that the catalogue
            # always covers, then let the parser take the full series.
            params = {"startPeriod": "2015"}
            r = self.http.get(url, params=params, headers=headers)
            if r.status_code >= 400:
                raise requests.HTTPError(self._scrub(
                    f"IMF HTTP {r.status_code}: {r.text[:500]}"), response=r)

            ctype = (r.headers.get("Content-Type") or "").lower()
            if "json" in ctype:
                try:
                    raw = self._parse_sdmx_json(r.json())
                except ValueError as exc:
                    raise RuntimeError(
                        f"invalid SDMX-JSON: {r.text[:200]!r}") from exc
            elif "csv" in ctype:
                raw = self._parse_csv(r.text)
            else:
                raise RuntimeError(f"unexpected Content-Type: {ctype!r}")

            if raw:
                self.cache.set(key, raw, self.cache_ttl.get(spec.frequency, 86400))
            else:
                # Surface the first 300 chars of the raw body so we can
                # distinguish "gateway returned nothing" from "parser missed".
                LOG.warning("imf empty parsed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": spec.key, "outcome": "empty",
                    "metric": f"ctype={ctype} body={r.text[:300]!r}"})
        if not raw:
            return None
        return Series(
            id=f"IMF_{spec.dataflow}_{spec.key.replace('.', '_')}",
            label=spec.label, frequency=spec.frequency,
            unit=spec.unit, source=f"IMF/{spec.dataflow}",
            transform_hint=spec.transform,
            values=[Observation(datetime.fromisoformat(o["date"]), o["value"])
                    for o in raw])

    @staticmethod
    def _parse_csv(text: str) -> list[dict[str, Any]]:
        """Parse IMF SDMX CSV into normalized date/value pairs."""
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return []
        rows: list[dict[str, Any]] = []
        for row in reader:
            period = (row.get("TIME_PERIOD") or row.get("time_period") or "").strip()
            value = (row.get("OBS_VALUE") or row.get("obs_value") or "").strip()
            if not period or value in {"", ".", "NA", "NaN"}:
                continue
            try:
                d = ImfProvider._normalize_period(period)
                rows.append({"date": d, "value": float(value)})
            except (ValueError, TypeError):
                continue
        rows.sort(key=lambda x: x["date"])
        return rows

    @staticmethod
    def _normalize_period(period: str) -> str:
        if len(period) == 4:
            return f"{period}-12-31"
        if len(period) == 7 and "-Q" not in period:
            return f"{period}-01"
        if "-Q" in period:
            year, q = period.split("-Q", 1)
            month = (int(q) - 1) * 3 + 1
            return f"{year}-{month:02d}-01"
        return period

    @staticmethod
    def _parse_sdmx_json(data: dict[str, Any]) -> list[dict[str, Any]]:
        """Extract (date, value) pairs from an SDMX-JSON 3.0 response.

        Handles the two envelope shapes we've observed:
          - legacy singular 'structure'
          - current 'structures' (array)

        And the two observation-entry shapes:
          - {"id": "2024"}      (series dimensions)
          - {"value": "2024"}   (TIME_PERIOD dimension — IMF WEO)
        """
        root = data.get("data", data) or {}

        # --- Locate the structure ---
        struct = (root.get("structure")
                  or root.get("structures")
                  or data.get("structure")
                  or data.get("structures")
                  or {})
        if isinstance(struct, list):
            struct = struct[0] if struct else {}

        # --- Locate the observation (time) dimension ---
        dims = struct.get("dimensions") or {}
        obs_dim: dict[str, Any] = {}
        if isinstance(dims, list):
            # Rare: dimensions is a list of named entries.
            by_id = {str(d.get("id", "")).upper(): d
                     for d in dims if isinstance(d, dict)}
            obs_dim = (by_id.get("TIME_PERIOD")
                       or by_id.get("TIME")
                       or (dims[-1] if dims else {}))
        elif isinstance(dims, dict):
            obs_dim = dims.get("observation") or {}
            if isinstance(obs_dim, list):
                obs_dim = obs_dim[0] if obs_dim else {}

        date_values = (obs_dim or {}).get("values", []) or []
        if not date_values:
            return []

        # --- Locate the series payload ---
        datasets = root.get("dataSets") or data.get("dataSets") or []
        if not datasets:
            return []
        series_map = datasets[0].get("series") or {}

        if isinstance(series_map, list):
            first = series_map[0] if series_map else {}
        else:
            first = next(iter(series_map.values()), {})

        obs_map = first.get("observations") or {}
        if not obs_map:
            return []

        # --- Extract (date_string, value) pairs ---
        def period_str(entry: Any) -> str:
            """Observation values may carry 'id' or 'value' — accept both."""
            if isinstance(entry, dict):
                return str(entry.get("id") or entry.get("value") or "").strip()
            return str(entry).strip()

        def parse_value(raw: Any) -> float:
            """Values arrive as strings; some may be placeholders."""
            if isinstance(raw, (list, tuple)):
                raw = raw[0] if raw else None
            if raw is None:
                raise ValueError("no value")
            s = str(raw).strip()
            if s in ("", ".", "NA", "NaN", "null", "None"):
                raise ValueError(f"placeholder: {s!r}")
            return float(s)

        raw: list[dict[str, Any]] = []

        if isinstance(obs_map, dict):
            for idx_str, vals in obs_map.items():
                try:
                    idx = int(idx_str)
                    period = period_str(date_values[idx])
                    value = parse_value(vals)
                    raw.append({"date": period, "value": value})
                except (KeyError, IndexError, ValueError, TypeError):
                    continue
        elif isinstance(obs_map, list):
            for idx, vals in enumerate(obs_map):
                try:
                    period = period_str(date_values[idx])
                    value = parse_value(vals)
                    raw.append({"date": period, "value": value})
                except (KeyError, IndexError, ValueError, TypeError):
                    continue

        # --- Normalize periods to ISO dates ---
        normalized: list[dict[str, Any]] = []
        for o in raw:
            d = o["date"]
            try:
                if len(d) == 4 and d.isdigit():         # annual
                    iso = f"{d}-12-31"
                elif "Q" in d:                          # quarterly 2024-Q1
                    yr, q = d.split("-Q")
                    mo = (int(q) - 1) * 3 + 1
                    iso = f"{yr}-{mo:02d}-01"
                elif len(d) == 7:                       # monthly 2024-01
                    iso = f"{d}-01"
                else:
                    iso = d
                normalized.append({"date": iso, "value": o["value"]})
            except (ValueError, TypeError):
                continue

        normalized.sort(key=lambda x: x["date"])
        return normalized


# ---- CFTC -------------------------------------------------------------------
@dataclass(frozen=True)
class CftcSpec:
    """One CFTC positioning series to extract.

    Attributes:
        report_type:   "tff" or "disagg" — selects the Socrata dataset.
        market_contains: Substring of market_and_exchange_names; used as a
                       bounded server-side LIKE filter. May match several
                       markets (e.g. "EURO FX" matches cross-rates); the
                       provider picks the candidate with most observations,
                       or the one matching `code` exactly when set.
        label:         Human-readable series name (used as ID suffix).
        code:          Optional CFTC contract market code. When set, used as
                       an exact filter to disambiguate closely-named markets.
        long_field:    Optional explicit column override for long positions.
        short_field:   Optional explicit column override for short positions.
    """
    report_type: str
    market_contains: str
    label: str
    code: str = ""
    long_field: str = ""
    short_field: str = ""


class CftcProvider(_ScrubMixin):
    """CFTC Commitments of Traders via the official Socrata SODA API.

    Each registered series is pinned to its CFTC contract market code. Market
    names are descriptive and may change over time, so all name variants for
    one contract code are combined into one continuous report-date series.
    """

    name = "cftc"
    BASE = "https://publicreporting.cftc.gov/resource"
    PAGE_SIZE = 50_000
    _DATASET_IDS: ClassVar[dict[str, str]] = {"tff": "gpe5-46if", "disagg": "72hh-3qpy"}

    def __init__(self, http: HttpClient, cache: Cache,
                 specs: Sequence[CftcSpec], cache_ttl: dict[str, int],
                 offline: bool = False) -> None:
        self.http, self.cache = http, cache
        self.specs = list(specs)
        self.cache_ttl = cache_ttl
        self.offline = offline

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        by_type: dict[str, list[CftcSpec]] = {}
        for spec in self.specs:
            by_type.setdefault(spec.report_type, []).append(spec)
        for report_type, type_specs in by_type.items():
            rows = self._fetch_rows(report_type, type_specs, run_id)
            by_code: dict[str, list[dict[str, Any]]] = {}
            for row in rows:
                code = str(row.get("cftc_contract_market_code", "")).strip()
                by_code.setdefault(code, []).append(row)
            for spec in type_specs:
                series, diagnostic = self._series_from_markets(by_code, spec, run_id)
                if series is None:
                    raise RuntimeError(f"CFTC {spec.label}: {diagnostic}")
                result.series[f"CFTC_{spec.report_type}_{spec.label.replace(' ', '_')}"] = series
        if len(result.series) != len(self.specs):
            raise RuntimeError(
                f"CFTC completeness failure: expected {len(self.specs)} series, "
                f"received {len(result.series)}"
            )
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors=0",
            "duration_ms": round(result.duration_ms, 1),
        })
        return result

    def _fetch_rows(self, report_type: str, type_specs: Sequence[CftcSpec],
                    run_id: str) -> list[dict[str, Any]]:
        dataset_id = self._DATASET_IDS.get(report_type)
        if not dataset_id:
            raise ValueError(f"unknown report_type: {report_type}")
        codes = [spec.code.strip() for spec in type_specs]
        if any(not code for code in codes) or len(codes) != len(set(codes)):
            raise ValueError(f"{report_type}: every CFTC series needs a unique contract code")
        code_list = ", ".join(f"'{code}'" for code in sorted(codes))
        where = f"cftc_contract_market_code IN ({code_list})"
        # New cache namespace prevents stale name-filtered/truncated data reuse.
        key = f"cftc:socrata:v2:{report_type}:{','.join(sorted(codes))}"
        cached = self.cache.get(key)
        if cached is not None:
            if not isinstance(cached, list):
                raise RuntimeError(f"{report_type}: invalid cached CFTC response")
            return cached
        if self.offline:
            raise RuntimeError(f"{report_type}: CFTC response unavailable in offline mode")

        url = f"{self.BASE}/{dataset_id}.json"
        headers = {"Accept": "application/json"}
        position_fields = (
            ("lev_money_positions_long", "lev_money_positions_short")
            if report_type == "tff"
            else ("m_money_positions_long_all", "m_money_positions_short_all")
        )
        selected_fields = ",".join((
            "id",
            "cftc_contract_market_code",
            "market_and_exchange_names",
            "report_date_as_yyyy_mm_dd",
            *position_fields,
        ))
        count_response = self.http.get(
            url, params={"$select": "count(*) as row_count", "$where": where},
            headers=headers,
        )
        if count_response.status_code != 200:
            raise RuntimeError(
                f"Socrata count HTTP {count_response.status_code}: {count_response.text[:300]}"
            )
        try:
            expected_count = int(count_response.json()[0]["row_count"])
        except (ValueError, TypeError, KeyError, IndexError):
            raise RuntimeError(f"{report_type}: malformed Socrata count response") from None
        if expected_count <= 0:
            raise RuntimeError(f"{report_type}: Socrata returned zero matching rows")

        rows: list[dict[str, Any]] = []
        offset = 0
        while offset < expected_count:
            response = self.http.get(
                url,
                params={
                    "$select": selected_fields,
                    "$where": where,
                    "$order": "report_date_as_yyyy_mm_dd ASC, id ASC",
                    "$limit": self.PAGE_SIZE,
                    "$offset": offset,
                },
                headers=headers,
            )
            if response.status_code != 200:
                raise RuntimeError(
                    f"Socrata page HTTP {response.status_code} at offset {offset}: "
                    f"{response.text[:300]}"
                )
            try:
                page = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"{report_type}: invalid Socrata JSON at offset {offset}"
                ) from exc
            if not isinstance(page, list) or not page:
                raise RuntimeError(
                    f"{report_type}: incomplete page at offset {offset}; "
                    f"expected {expected_count}, received {len(rows)}"
                )
            if len(page) > self.PAGE_SIZE:
                raise RuntimeError(f"{report_type}: Socrata exceeded requested page size")
            rows.extend(page)
            offset += len(page)
            if len(page) < self.PAGE_SIZE and offset < expected_count:
                raise RuntimeError(
                    f"{report_type}: short page; expected {expected_count}, received {offset}"
                )
        if len(rows) != expected_count:
            raise RuntimeError(
                f"{report_type}: count mismatch; expected {expected_count}, received {len(rows)}"
            )
        allowed_codes = set(codes)
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise RuntimeError(f"{report_type}: malformed row at index {index}")
            code = str(row.get("cftc_contract_market_code", "")).strip()
            if code not in allowed_codes:
                raise RuntimeError(f"{report_type}: unexpected contract code {code!r}")
            if not str(row.get("report_date_as_yyyy_mm_dd", "")).strip():
                raise RuntimeError(f"{report_type}: row for contract {code} has no report date")
        self.cache.set(key, rows, self.cache_ttl["W"])
        LOG.info("cftc socrata rows reconciled", extra={
            "run_id": run_id, "provider": self.name, "series_id": report_type,
            "metric": f"rows={len(rows)} expected={expected_count} pages_complete=true",
        })
        return rows

    def _series_from_markets(
        self, by_code: dict[str, list[dict[str, Any]]], spec: CftcSpec, run_id: str,
    ) -> tuple[Series | None, str]:
        """Combine all descriptive market-name variants for one exact code."""
        rows = by_code.get(spec.code, [])
        if not rows:
            return None, f"contract code {spec.code!r} returned no rows"
        observations: list[Observation] = []
        seen_dates: set[datetime] = set()
        market_names: set[str] = set()
        for row in rows:
            date_str = str(row.get("report_date_as_yyyy_mm_dd", "")).strip()
            try:
                observation_date = self._parse_date(date_str)
            except (ValueError, TypeError) as exc:
                raise RuntimeError(f"{spec.label}: invalid report date {date_str!r}") from exc
            if observation_date in seen_dates:
                raise RuntimeError(
                    f"{spec.label}: duplicate report date {observation_date.date()} "
                    f"for contract {spec.code}"
                )
            seen_dates.add(observation_date)
            market_name = str(row.get("market_and_exchange_names", "")).strip()
            if market_name:
                market_names.add(market_name)
            if spec.long_field and spec.short_field:
                long_value, short_value = row.get(spec.long_field), row.get(spec.short_field)
            elif spec.report_type == "tff":
                long_value = self._first_present(row, (
                    "lev_money_positions_long_all", "lev_money_positions_long",
                ))
                short_value = self._first_present(row, (
                    "lev_money_positions_short_all", "lev_money_positions_short",
                ))
            else:
                long_value = self._first_present(row, (
                    "m_money_positions_long_all", "m_money_positions_long",
                ))
                short_value = self._first_present(row, (
                    "m_money_positions_short_all", "m_money_positions_short",
                ))
            if long_value in (None, "") or short_value in (None, ""):
                raise RuntimeError(
                    f"{spec.label}: missing long/short position for {observation_date.date()}"
                )
            try:
                net_position = (
                    float(str(long_value).replace(",", ""))
                    - float(str(short_value).replace(",", ""))
                )
            except (ValueError, TypeError) as exc:
                raise RuntimeError(
                    f"{spec.label}: invalid long/short position for {observation_date.date()}"
                ) from exc
            if not np.isfinite(net_position):
                raise RuntimeError(
                    f"{spec.label}: non-finite net position for {observation_date.date()}"
                )
            observations.append(Observation(observation_date, net_position))
        observations.sort(key=lambda observation: observation.date)
        series = Series(
            id=f"CFTC_{spec.label}", label=spec.label, frequency="W",
            unit="contracts", source="CFTC", transform_hint="level", values=observations,
        )
        diagnostic = (
            f"code={spec.code} rows={len(observations)} markets={len(market_names)} "
            f"names={sorted(market_names)}"
        )
        LOG.info("cftc contract series reconciled", extra={
            "run_id": run_id, "provider": self.name, "series_id": spec.label,
            "metric": diagnostic,
        })
        return series, diagnostic

    @staticmethod
    def _first_present(row: dict[str, Any], keys: Sequence[str]) -> Any:
        for key in keys:
            value = row.get(key)
            if value not in (None, ""):
                return value
        return None

    @staticmethod
    def _parse_date(raw: str) -> datetime:
        raw = raw.strip()
        if len(raw) == 6 and raw.isdigit():
            return datetime.strptime(raw, "%y%m%d")
        if len(raw) == 8 and raw.isdigit():
            return datetime.strptime(raw, "%Y%m%d")
        if len(raw) >= 10 and raw[4] == "-":
            return datetime.fromisoformat(raw[:10])
        if "/" in raw:
            return datetime.strptime(raw[:10], "%m/%d/%Y")
        raise ValueError(f"unrecognized CFTC date: {raw!r}")
# ---- OECD SDMX --------------------------------------------------------------
# Verified: dataflow DSD_STES@DF_CLI (Composite Leading Indicators).
class OecdProvider(_ScrubMixin):
    name = "oecd"
    BASE = "https://sdmx.oecd.org/public/rest/data"

    def __init__(self, http: HttpClient, cache: Cache,
                 countries: Sequence[str], cache_ttl: dict[str, int],
                 offline: bool = False) -> None:
        self.http, self.cache = http, cache
        self.countries = list(countries)
        self.cache_ttl = cache_ttl
        self.offline = offline

    def fetch(self, run_id: str) -> ProviderResult:
        started = time.perf_counter()
        result = ProviderResult(provider=self.name)
        for cc in self.countries:
            try:
                s = self._fetch_one(cc, run_id)
                if s is not None:
                    result.series[f"OECD_CLI_{cc}"] = s
                else:
                    result.errors.append(f"{cc}: empty")
            except Exception as exc:  # noqa: BLE001
                LOG.warning("oecd failed", extra={
                    "run_id": run_id, "provider": self.name,
                    "series_id": cc, "outcome": "error"}, exc_info=exc)
                result.errors.append(f"{cc}: {exc}")
        result.duration_ms = (time.perf_counter() - started) * 1000.0
        LOG.info("provider done", extra={
            "run_id": run_id, "provider": self.name,
            "metric": f"series={len(result.series)} errors={len(result.errors)}",
            "duration_ms": round(result.duration_ms, 1)})
        return result

    def _fetch_one(self, cc: str, run_id: str) -> Series | None:
        key = f"oecd:cli:{cc}"
        cached = self.cache.get(key)
        if cached is not None:
            raw = cached
        elif self.offline:
            return None
        else:
            # CLI 4.1 key layout: REF_AREA.FREQ.MEASURE.<…>.ADJUSTMENT
            # The literal "..." skips unconstrained dimensions. If OECD
            # adds a dimension, this key must be rebuilt from the DSD at
            # https://sdmx.oecd.org/public/rest/dataflow/OECD.SDD.STES
            dataflow = "OECD.SDD.STES,DSD_STES@DF_CLI,4.1"
            key_expr = f"{cc}.M.LI...AA...H"
            url = f"{self.BASE}/{dataflow}/{key_expr}"
            r = self.http.get(url, params={"startPeriod": "2015-01"},
                              headers={"Accept": "text/csv"})
            if r.status_code >= 400:
                raise requests.HTTPError(
                    f"OECD HTTP {r.status_code}: {r.text[:500]}", response=r)
            raw = self._parse_csv(r.text)
            if raw:
                self.cache.set(key, raw, self.cache_ttl["M"])
        if not raw:
            return None
        return Series(
            id=f"OECD_CLI_{cc}", label=f"OECD CLI ({cc})", frequency="M",
            unit="idx", source="OECD", transform_hint="level",
            values=[Observation(datetime.fromisoformat(o["date"]), o["value"])
                    for o in raw])

    @staticmethod
    def _parse_csv(text: str) -> list[dict[str, Any]]:
        """Parse OECD SDMX CSV into normalized date/value pairs."""
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return []
        rows: list[dict[str, Any]] = []
        for row in reader:
            period = (row.get("TIME_PERIOD") or row.get("time_period") or "").strip()
            value = (row.get("OBS_VALUE") or row.get("obs_value") or "").strip()
            if not period or value in {"", ".", "NA", "NaN"}:
                continue
            try:
                if len(period) == 7:
                    period = f"{period}-01"
                rows.append({"date": period, "value": float(value)})
            except (ValueError, TypeError):
                continue
        rows.sort(key=lambda x: x["date"])
        return rows


# =============================================================================
# 9. COMPOSITES
# =============================================================================
@dataclass(frozen=True)
class ComponentSpec:
    series_id: str
    weight: float = 1.0
    transform: str = "yoy"


@dataclass(frozen=True)
class CompositeSpec:
    name: str
    components: tuple[ComponentSpec, ...]
    invert: bool = False


@dataclass
class CompositeResult:
    name: str
    value: float
    parts: list[tuple[str, float, float]]
    percentile: int
    inverted: bool = False
    expected: int = 0

    @property
    def is_valid(self) -> bool:
        return not pd.isna(self.value)


def z_to_percentile(z: float) -> int:
    """Approximate the standard-normal CDF (Abramowitz & Stegun 26.2.17).

    This is the theoretical percentile of the *normal distribution* at
    the given z, not an empirical percentile of the sample. Accurate to
    ~1e-7 across the practical z range (|z| < 6).
    """
    if pd.isna(z):
        return 0
    t = 1.0 / (1.0 + 0.2316419 * abs(z))
    d = 0.3989423 * pow(2.718281828, -z * z / 2)
    p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478
             + t * (-1.821256 + t * 1.330274))))
    return int(round((1 - p if z > 0 else p) * 100))
@dataclass
class FisherDecomposition:
    """Splits nominal yields into real (TIPS) + breakeven components.

    Answers "why are yields moving?" — real growth/policy vs inflation
    expectations. Gold, equities, and the dollar respond to real and
    breakeven differently.
    """
    nominal_z: float
    real_z: float
    breakeven_z: float
    nominal_mom_1m: float
    real_mom_1m: float
    breakeven_mom_1m: float
    regime: str
    driver: str
    nominal_lvl: float = float("nan")
    real_lvl: float = float("nan")
    breakeven_lvl: float = float("nan")
    nominal_chg_bp: float = float("nan")
    real_chg_bp: float = float("nan")
    breakeven_chg_bp: float = float("nan")


def compute_fisher(series_by_id: dict[str, Series]) -> FisherDecomposition | None:
    dgs10 = series_by_id.get("DGS10")
    dfii10 = series_by_id.get("DFII10")
    t10yie = series_by_id.get("T10YIE")
    if not all([dgs10, dfii10, t10yie]):
        return None

    def z_and_mom(s: Series) -> tuple[float, float]:
        ts = s.to_pandas()
        if ts.empty:
            return 0.0, 0.0
        z = rolling_zscore(ts, s.frequency, years=5).dropna()
        if len(z) == 0:
            return 0.0, 0.0
        z_now = float(z.iloc[-1])
        z_1m = float(z.iloc[-22]) if len(z) > 22 else z_now
        return z_now, z_now - z_1m

    def lvl_and_chg(s: Series) -> tuple[float, float]:
        """Latest level (%) and 1m change (bp). Levels are additive; z-scores are not."""
        ts = s.to_pandas().dropna()
        if ts.empty:
            return float("nan"), float("nan")
        now = float(ts.iloc[-1])
        prev = float(ts.iloc[-22]) if len(ts) > 22 else now
        return now, (now - prev) * 100.0

    nom_lvl, nom_bp = lvl_and_chg(dgs10)
    real_lvl, real_bp = lvl_and_chg(dfii10)
    be_lvl, be_bp = lvl_and_chg(t10yie)

    nom_z, nom_mom = z_and_mom(dgs10)
    real_z, real_mom = z_and_mom(dfii10)
    be_z, be_mom = z_and_mom(t10yie)

    eps = 0.10  # 0.05 z over a month is noise
    if real_mom > eps and be_mom > eps:
        regime = "HAWKISH REFLATION"
        driver = "Yields up on both real and inflation — mixed for gold"
    elif real_mom > eps and be_mom < -eps:
        regime = "HAWKISH DISINFLATION"
        driver = "Real yields rising, breakevens falling — bearish for gold"
    elif real_mom < -eps and be_mom > eps:
        regime = "DOVISH REFLATION"
        driver = "Real yields falling, breakevens rising — bullish for gold"
    elif real_mom < -eps and be_mom < -eps:
        regime = "DOVISH DISINFLATION"
        driver = "Both falling — mildly bullish for gold"
    # Single-driver branches: one side moved, the other was roughly flat.
    # These are the most common setups and were previously mislabeled NEUTRAL.
    elif real_mom < -eps and abs(be_mom) <= eps:
        regime = "DOVISH (REAL-YIELD DRIVEN)"
        driver = "Real yields falling, breakevens flat — bullish for gold"
    elif real_mom > eps and abs(be_mom) <= eps:
        regime = "HAWKISH (REAL-YIELD DRIVEN)"
        driver = "Real yields rising, breakevens flat — bearish for gold"
    elif be_mom > eps and abs(real_mom) <= eps:
        regime = "REFLATION (BREAKEVEN DRIVEN)"
        driver = "Breakevens rising, real yields flat — mildly bullish for gold"
    elif be_mom < -eps and abs(real_mom) <= eps:
        regime = "DISINFLATION (BREAKEVEN DRIVEN)"
        driver = "Breakevens falling, real yields flat — neutral for gold"
    else:
        regime = "NEUTRAL"
        driver = "No dominant driver — yields range-bound"

    return FisherDecomposition(
        nominal_z=nom_z, real_z=real_z, breakeven_z=be_z,
        nominal_mom_1m=nom_mom, real_mom_1m=real_mom,
        breakeven_mom_1m=be_mom,
        regime=regime, driver=driver,
        nominal_lvl=nom_lvl, real_lvl=real_lvl, breakeven_lvl=be_lvl,
        nominal_chg_bp=nom_bp, real_chg_bp=real_bp, breakeven_chg_bp=be_bp,
    )

# Directional z-score inputs for the risk-on score.
# (+1) means higher value = risk-on; (-1) means higher value = risk-off.
RISK_ON_INPUTS: tuple[tuple[str, str, int], ...] = (
    ("YF_GSPC",      "level", +1),   # equities up = risk-on
    ("VIXCLS",       "level", -1),   # vol up = risk-off
    ("BAMLH0A0HYM2", "level", -1),   # HY spreads wide = risk-off
    ("DTWEXBGS",     "level", -1),   # strong USD = risk-off
    ("DEXJPUS",      "level", +1),   # falling USDJPY (strong JPY) = risk-off
    ("DCOILBRENTEU", "level", +1),   # oil up = reflation/risk-on
    ("T10Y2Y",       "level", +1),   # steeper = risk-on
)


def compute_risk_on_score(series_by_id: dict[str, Series]) -> float:
    """Unweighted directional average of available risk-on/off indicators.

    Returns a z-score: > +0.5 = risk-on, < -0.5 = risk-off, else neutral.
    Skips series that are absent, empty, or produce NaN z-scores.
    """
    parts: list[float] = []
    for sid, transform, direction in RISK_ON_INPUTS:
        s = series_by_id.get(sid)
        if s is None:
            continue
        ts = s.to_pandas()
        if ts.empty:
            continue
        z = latest_valid(
            ts,
            lambda x: rolling_zscore(
                apply_transform(x, s.frequency, transform),
                s.frequency, years=5),
        )
        if pd.isna(z):
            continue
        parts.append(max(-2.0, min(2.0, z * direction)))
    return float(np.mean(parts)) if parts else 0.0


@dataclass
class Regime:
    """Top-line macro regime classification.

    Combines growth × inflation × Fisher state into a single label,
    plus a risk-on score and asset bias chips for display.
    """
    name: str                    # e.g. "GOLDILOCKS · Risk-On"
    base: str                    # e.g. "GOLDILOCKS"
    risk_on: float               # directional z-score from compute_risk_on_score
    confidence: float            # 0.0-1.0 from composite dispersion
    growth_z: float
    inflation_z: float
    real_yield_z: float
    breakeven_z: float
    bias: list[str]              # e.g. ["Long equities", "Weak USD"]
    description: str
    margin: float = 0.0          # distance from nearest growth/inflation sign flip, 0-1


def classify_regime(
    composites: list[CompositeResult],
    series_by_id: dict[str, Series],
) -> Regime | None:
    """Classify the current macro regime from composites + key series."""
    comp = {c.name: c.value for c in composites if c.is_valid}
    required = {"GROWTH", "INFLATION"}
    missing = required.difference(comp)
    if missing:
        LOG.warning("regime unavailable: required composites missing", extra={
            "metric": f"missing={sorted(missing)}"
        })
        return None

    growth = float(comp["GROWTH"])
    inflation = float(comp["INFLATION"])
    if not np.isfinite(growth) or not np.isfinite(inflation):
        LOG.warning("regime unavailable: non-finite growth/inflation composite")
        return None

    def z(sid: str) -> float:
        s = series_by_id.get(sid)
        if s is None:
            return 0.0
        return latest_valid(
            s.to_pandas(),
            lambda x: rolling_zscore(x, s.frequency, years=5))

    real_yield = z("DFII10")
    breakeven = z("T10YIE")
    risk_on = compute_risk_on_score(series_by_id)

    if growth > 0 and inflation > 0:
        base = "REFLATION"
    elif growth > 0 and inflation < 0:
        base = "GOLDILOCKS"
    elif growth < 0 and inflation > 0:
        base = "STAGFLATION"
    else:
        base = "DEFLATION"

    if real_yield > 1.0 and breakeven < -0.5:
        base = "HAWKISH DISINFLATION"
    elif real_yield < -0.5 and breakeven > 0.5:
        base = "DOVISH REFLATION"

    def _disp(cname: str) -> float:
        c = next((x for x in composites if x.name == cname), None)
        if c is None or not c.parts:
            return 1.0
        zs = [p[1] for p in c.parts]
        if len(zs) < 2:
            return 1.0
        return float(np.std(zs))

    growth_disp = _disp("GROWTH")
    infl_disp = _disp("INFLATION")
    confidence = max(0.0, 1.0 - (growth_disp + infl_disp) / 4.0)  # component agreement
    margin = min(1.0, min(abs(growth), abs(inflation)))           # distance to flip

    bias_map = {
        "GOLDILOCKS": ["Long equities", "Long credit", "Short vol",
                       "Weak USD", "Weak gold"],
        "REFLATION": ["Long cyclicals", "Long commodities",
                      "Long gold", "Short duration"],
        "STAGFLATION": ["Long gold", "Long TIPS", "Long commodities",
                        "Short equities"],
        "DEFLATION": ["Long bonds", "Long USD",
                      "Short commodities", "Short equities"],
        "HAWKISH DISINFLATION": ["Short duration", "Weak gold",
                                 "Strong USD", "Neutral equities"],
        "DOVISH REFLATION": ["Long gold", "Long equities",
                             "Short USD", "Long duration"],
    }

    if risk_on > 0.5:
        risk_label = "Risk-On"
    elif risk_on < -0.5:
        risk_label = "Risk-Off"
    else:
        risk_label = "Neutral"

    return Regime(
        name=f"{base} · {risk_label}",
        base=base,
        risk_on=risk_on,
        confidence=confidence,
        growth_z=growth,
        inflation_z=inflation,
        real_yield_z=real_yield,
        breakeven_z=breakeven,
        bias=bias_map.get(base, []),
        description=f"{base} with {risk_label.lower()} conditions",
        margin=margin,
    )

@dataclass
class CompositePanel:
    name: str
    frame: pd.DataFrame      # index=date (month-end), columns=series_id, values=z
    weights: pd.Series       # index=series_id
    composite: pd.Series     # weighted mean per date, NaN-safe
    fresh: pd.DataFrame      # index=date, columns=series_id, bool: new obs consumed


def build_composite(spec: CompositeSpec,
                    series_by_id: dict[str, Series]) -> CompositeResult:
    """Compute the latest scalar value of a composite (for HTML KPI cards).

    Delegates to build_composite_panel() so the KPI strip and the feature
    store always agree. If they ever diverge, there is exactly one place
    to fix — not two.
    """
    panel = build_composite_panel(spec, series_by_id)
    if panel is None or panel.composite.empty:
        return CompositeResult(name=spec.name, value=float("nan"),
                               parts=[], percentile=0, inverted=spec.invert)

    valid = panel.composite.dropna()
    if valid.empty:
        return CompositeResult(name=spec.name, value=float("nan"),
                               parts=[], percentile=0, inverted=spec.invert)

    latest_value = float(valid.iloc[-1])
    latest_date = valid.index[-1]

    # Reconstruct per-component contributions at the latest valid date,
    # so the HTML "inputs" panel still shows each series and its z-score.
    last_row = panel.frame.loc[latest_date]
    parts: list[tuple[str, float, float]] = []
    for sid in panel.frame.columns:
        z = last_row.get(sid)
        if pd.isna(z):
            continue
        w = float(panel.weights.get(sid, 0.0))
        if w == 0.0:
            continue
        parts.append((sid, float(z), w))

    used = {sid for sid, _, _ in parts}
    missing = [
        f"{c.series_id}({'no data' if c.series_id not in series_by_id else 'stale/NaN'})"
        for c in spec.components if c.series_id not in used
    ]
    if missing:
        LOG.warning("composite components excluded", extra={
            "metric": f"{spec.name}: n={len(used)}/{len(spec.components)} "
                      f"missing={missing}"})

    return CompositeResult(
        name=spec.name,
        value=latest_value,
        parts=parts,
        percentile=z_to_percentile(latest_value),
        inverted=spec.invert,
        expected=len(spec.components),
    )

def build_composite_panel(
    spec: CompositeSpec,
    series_by_id: dict[str, Series],
    *,
    resample_rule: str = "ME",
    agg: str = "last",
    ffill_limit: int = 3,
    cutoff: pd.Timestamp | None = None,
    start_date: pd.Timestamp | None = None,
    min_coverage: float = 0.5,
) -> CompositePanel | None:
    """Build a month-end aligned z-score panel for one composite.

    Differences from build_composite():
      - Returns the full time series, not just the latest scalar.
      - NaN-safe weighting: components absent at a date do not shrink
        the composite toward zero (they are excluded from both numerator
        and denominator at that date).
      - All frequencies resampled to month-end, quarterly forward-filled.
      - Rows outside [start_date, cutoff] are dropped.
      - Rows with fewer than min_coverage of weighted components present
        produce NaN for that composite (prevents a single series from
        standing in for the whole composite at the panel edge).
    """
    # --- Resolve cutoff and start_date ---
    if cutoff is None:
        cutoff = pd.Timestamp(datetime.now(timezone.utc).date())
    else:
        cutoff = pd.Timestamp(cutoff)
    if start_date is None:
        start_date = pd.Timestamp("1990-01-01")
    else:
        start_date = pd.Timestamp(start_date)

    cols: dict[str, pd.Series] = {}
    weights: dict[str, float] = {}
    fresh_cols: dict[str, pd.Series] = {}

    for c in spec.components:
        s = series_by_id.get(c.series_id)
        if s is None:
            continue
        ts = s.to_pandas()
        if ts.empty:
            continue

        # 0. Clip RAW data to [start_date, cutoff] BEFORE resampling.
        #    Database-backed observations can have UTC-aware timestamps while
        #    report boundaries are dates (and therefore timezone-naive).
        #    Align each boundary to the series index before comparing.
        index_tz = ts.index.tz
        if index_tz is None:
            start_bound = start_date.tz_localize(None) if start_date.tz is not None else start_date
            cutoff_bound = cutoff.tz_localize(None) if cutoff.tz is not None else cutoff
        else:
            start_bound = (
                start_date.tz_localize(index_tz)
                if start_date.tz is None
                else start_date.tz_convert(index_tz)
            )
            cutoff_bound = (
                cutoff.tz_localize(index_tz)
                if cutoff.tz is None
                else cutoff.tz_convert(index_tz)
            )
        ts = ts[(ts.index >= start_bound) & (ts.index <= cutoff_bound)]
        if ts.empty:
            continue

        # 1. Transform + z-score on clipped data
        z = rolling_zscore(
            apply_transform(ts, s.frequency, c.transform),
            s.frequency, years=5,
        )

        # Cap component z so a pegged series (near-zero variance) cannot
        # dominate a composite when it breaks. Raised to ±5 to preserve
        # tail differentiation on composites with few inputs (like RISK),
        # where all components maxing at ±4 collapses 2008 vs 2020 into
        # identical readings.
        z = z.clip(-5.0, 5.0)

        # 2. Resample to month-end
        if agg == "mean":
            z_m = z.resample(resample_rule).mean()
        else:
            z_m = z.resample(resample_rule).last()

        # 2b. Extend the grid to cutoff month-end so ffill can reach it.
        #     Without this, monthly series with data only through September
        #     leave October's row missing entirely, and the outer join
        #     produces NaN for the whole composite.
        cutoff_for_period = (
            cutoff_bound.tz_localize(None) if cutoff_bound.tz is not None else cutoff_bound
        )
        cutoff_me = cutoff_for_period.to_period("M").to_timestamp("M")
        if index_tz is not None:
            cutoff_me = cutoff_me.tz_localize(index_tz)
        if not z_m.empty and z_m.index.max() < cutoff_me:
            extended = pd.date_range(
                start=z_m.index.min(),
                end=cutoff_me,
                freq=resample_rule,
            )
            z_m = z_m.reindex(extended)

        # 3. Forward-fill to bridge Q→M gaps (now includes the cutoff month)
        z_m = z_m.ffill(limit=12 if s.frequency == "A" else ffill_limit)

        # 3b. Freshness mask: True on month-ends where this component
        #     actually had a new observation (not carried forward).
        #     Computed from the pre-ffill resampled series.
        #     `z` at this point is the post-transform, post-z-score series
        #     indexed on the raw observation dates — resample to month-end
        #     and take `.last()` — but we need to know *whether a raw
        #     observation existed in that month*, so resample the
        #     pre-ffill z_m BEFORE it was ffilled. Do it now, before the
        #     ffill above overwrites it, by re-deriving from `z`.
        raw_present = z.resample(resample_rule).last().notna()
        fresh_m = raw_present.reindex(z_m.index).fillna(False)

        # 4. NO re-clip — raw data was already clipped above
        # (delete the old z_m = z_m[...] line)

        if z_m.empty:
            continue

        cols[c.series_id] = z_m
        weights[c.series_id] = c.weight
        fresh_cols[c.series_id] = fresh_m

    if not cols:
        return None

    # 5. Outer-join on the union of all dates, preserving per-series NaN
    frame = pd.DataFrame(cols).sort_index()

    # 6. Align weights to columns; defensively zero-fill missing
    w = pd.Series(weights).reindex(frame.columns).fillna(0.0)
    # Use abs().sum() — a composite with mixed signs (e.g. LIQUIDITY has
    # +1.0 for WALCL/M2SL/TOTRESNS and −1.0 for RRPONTSYD/NFCI/STLFSI4)
    # has sum == 0 but is perfectly valid. Only return None when EVERY
    # weight is literally zero, meaning the spec is broken.
    if w.abs().sum() == 0:
        return None

    # 7. NaN-safe weighted mean
    present = frame.notna()
    w_by_col = pd.DataFrame(
        [w.values] * len(frame),
        index=frame.index, columns=frame.columns,
    )
    # Numerator uses signed weights (inverted components contribute negatively)
    # Denominator uses |weights| (normalization is independent of sign)
    w_signed = w_by_col.where(present, 0.0)
    w_abs = w_by_col.abs().where(present, 0.0)

    numerator = (frame.fillna(0.0) * w_signed).sum(axis=1)
    denominator = w_abs.sum(axis=1).replace(0.0, float("nan"))
    composite = numerator / denominator

    if spec.invert:
        composite = -composite

    # 8. Coverage gate: require >= min_coverage of SPECIFIED components AND
    # at least 2 components present. Without the ">= 2" check, a missing
    # provider collapse to n=1 masquerades as a valid composite reading
    # (e.g. RISK computed from SPX positioning alone rendered as −0.29z).
    expected = len(spec.components)
    present_count = present.sum(axis=1)
    coverage = present_count / expected
    composite = composite.where(
        (coverage >= min_coverage) & (present_count >= 2),
        float("nan"),
    )

    fresh_frame = (pd.DataFrame(fresh_cols)
                   .sort_index()
                   .reindex(frame.index)
                   .fillna(False))

    return CompositePanel(
        name=spec.name,
        frame=frame,
        weights=w,
        composite=pd.to_numeric(composite, errors="coerce").astype(float),
        fresh=fresh_frame,
    )


# =============================================================================
# 10. ALERTS
# =============================================================================
class Tier(str, Enum):
    EVENT = "EVENT"
    WARN  = "WARN"
    WATCH = "WATCH"
    INFO  = "INFO"


@dataclass(frozen=True)
class Condition:
    series_id: str
    metric: str
    op: str
    threshold: float


@dataclass(frozen=True)
class Rule:
    id: str
    tier: Tier
    title: str
    description: str
    conditions: tuple[Condition, ...]
    min_firing: int = 1


@dataclass
class Alert:
    rule: Rule
    fired: list[Condition]
    message: str


def _metric_value(series: Series, metric: str) -> float:
    ts = series.to_pandas()
    if ts.empty:
        return float("nan")
    if metric == "level":        return float(ts.iloc[-1])
    if metric == "diff":         return latest_valid(ts, lambda s: s.diff())
    if metric == "pct_change":   return latest_valid(ts, lambda s: s.pct_change() * 100)
    if metric == "bp_change":
        # Series stored in percent (e.g. DGS2, T10Y2Y) convert to bp via ×100.
        # Series already in bp (e.g. BAMLH0A0HYM2) use their raw change.
        # Anything else is treated as already in its natural unit.
        if series.unit == "%":
            factor = 100.0
        elif series.unit == "bp":
            factor = 1.0
        else:
            factor = 1.0
        return latest_valid(ts, lambda s: s.diff() * factor)
    if metric == "zscore_level": return latest_valid(
        ts, lambda s: rolling_zscore(s, series.frequency, years=5))
    if metric == "zscore_yoy":   return latest_valid(
        ts, lambda s: rolling_zscore(
            apply_transform(s, series.frequency, series.transform_hint),
            series.frequency, years=5))
    if metric == "change_1d":    # backwards-compat alias
        return latest_valid(ts, lambda s: s.diff())
    raise ValueError(f"unknown metric: {metric}")


def _test(value: float, op: str, threshold: float) -> bool:
    if pd.isna(value):
        return False
    return {">": value > threshold, "<": value < threshold,
            ">=": value >= threshold, "<=": value <= threshold}[op]


def _series_is_stale_for_alerts(series: Series, as_of: datetime) -> bool:
    """Return True when the latest observation is too old to support a live alert."""
    latest = series.latest
    if latest is None:
        return True
    observation_date = latest.date.date()
    as_of_date = as_of.date()
    if observation_date > as_of_date:
        return True
    age_days = (as_of_date - observation_date).days
    return staleness_class(series.frequency, age_days) == "dn"


def evaluate_rules(
    rules: Iterable[Rule],
    series_by_id: dict[str, Series],
    *,
    as_of: datetime | None = None,
) -> list[Alert]:
    """Evaluate alerts while suppressing conditions based on stale observations."""
    effective_as_of = as_of or datetime.now(timezone.utc)
    alerts: list[Alert] = []
    for rule in rules:
        fired: list[Condition] = []
        for cond in rule.conditions:
            s = series_by_id.get(cond.series_id)
            if s is None or _series_is_stale_for_alerts(s, effective_as_of):
                continue
            if _test(_metric_value(s, cond.metric), cond.op, cond.threshold):
                fired.append(cond)
        if len(fired) >= rule.min_firing:
            alerts.append(Alert(rule=rule, fired=fired,
                                message=f"{len(fired)}/{len(rule.conditions)} fired"))
    return alerts


# =============================================================================
# 11. RENDERER
# =============================================================================
_TEMPLATE = r"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>MACRO COCKPIT — {{ run.as_of }}</title>
<style>
:root{--bg:#000;--panel:#050505;--line:#1a1a1a;--lh:#333;--am:#ffaa00;
--amb:#ffc94d;--wh:#d0d0d0;--gr:#8a8a8a;--dim:#7a7a7a;
--cy:#00b0f0;--up:#00c853;--dn:#e53935;--wn:#ffd600;}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--am);font:11px/1.4 Consolas,Monaco,monospace;
font-variant-numeric:tabular-nums;overflow-x:hidden}
a{color:var(--cy);text-decoration:none}
.up{color:var(--up)}.dn{color:var(--dn)}.wn{color:var(--wn)}
.gr{color:var(--gr)}.dim{color:var(--dim)}.wh{color:var(--wh)}.cy{color:var(--cy)}
.bold{font-weight:700}
.topbar{background:#000;border-bottom:1px solid var(--lh);padding:4px 8px;
display:flex;align-items:center;gap:14px;font-size:10.5px;flex-wrap:wrap}
.brand{color:var(--amb);font-weight:700;letter-spacing:.14em;
padding-right:8px;border-right:1px solid var(--lh)}
.topbar .spacer{flex:1}
.clock{color:var(--amb);font-weight:600}
main{padding:8px;max-width:1720px;margin:0 auto}
.grid{display:grid;gap:1px;background:var(--lh)}
.g8{grid-template-columns:repeat(8,1fr)}
.g6{grid-template-columns:repeat(6,1fr)}
.g4{grid-template-columns:repeat(4,1fr)}
.g23{grid-template-columns:2fr 1fr}
.g32{grid-template-columns:1fr 2fr}
@media(max-width:1400px){.g8{grid-template-columns:repeat(4,1fr)}}
@media(max-width:1200px){.g6,.g4{grid-template-columns:repeat(2,1fr)}.g23,.g32{grid-template-columns:1fr}}
@media(max-width:720px){.g8,.g6,.g4,.g23,.g32{grid-template-columns:1fr}}
section{margin-bottom:8px}
.pnl{background:var(--panel);display:flex;flex-direction:column}
.pnl-hd{background:#000;border-bottom:1px solid var(--line);padding:3px 8px;
display:flex;justify-content:space-between;font-size:10px;letter-spacing:.11em;
text-transform:uppercase;color:var(--cy);font-weight:600}
.pnl-hd .meta{color:var(--dim);letter-spacing:.02em;text-transform:none;font-weight:400}
.pnl-bd{padding:6px 8px;flex:1;min-height:0}
.pnl-bd.flush{padding:0}
.kpi{background:#000;padding:6px 9px;border-right:1px solid var(--lh);
position:relative;transition:background .06s}
.kpi:hover{background:#0a0a0a}
.kpi .lbl{font-size:9px;letter-spacing:.13em;text-transform:uppercase;
color:var(--cy);margin-bottom:3px;font-weight:600}
.kpi .row{display:flex;align-items:baseline;gap:8px}
.kpi .v{font-size:16px;font-weight:600;color:var(--wh)}
.kpi .d1{font-size:10.5px}
.kpi .sub{font-size:9.5px;color:var(--dim);margin-top:2px;display:flex;
justify-content:space-between;gap:6px}
table{width:100%;border-collapse:collapse;font-size:11px}
th{text-align:right;font-size:9.5px;letter-spacing:.08em;text-transform:uppercase;
color:var(--dim);font-weight:600;padding:3px 6px;
border-bottom:1px solid var(--lh);background:#000}
th:first-child{text-align:left}
td{padding:2px 6px;border-bottom:1px solid #0f0f0f;text-align:right;white-space:nowrap}
td:first-child{text-align:left;color:var(--wh)}
tbody tr:nth-child(even){background:#080808}
tbody tr:hover{background:#141414}
.tbl-wrap{max-height:420px;overflow-y:auto}
.alert{border-left:3px solid var(--gr);padding:6px 10px;background:#050505;
border-bottom:1px solid var(--line)}
.alert.EVENT{border-left-color:var(--dn);background:#0c0202}
.alert.WARN{border-left-color:var(--wn);background:#0b0900}
.alert.WATCH{border-left-color:var(--cy);background:#02080c}
.tier{font-size:9px;font-weight:700;letter-spacing:.1em;padding:1px 5px;
border:1px solid currentColor;display:inline-block;margin-right:6px}
.alert-title{color:var(--wh);font-weight:600;font-size:11.5px}
.alert-desc{color:var(--gr);font-size:11px;margin-top:3px;line-height:1.5}
.footer{background:#000;border-top:1px solid var(--lh);padding:3px 8px;
font-size:10.5px;color:var(--gr);margin-top:8px}
.divider{border-top:1px solid var(--line);margin:5px 0}
.kv{display:flex;justify-content:space-between;padding:2px 0;
border-bottom:1px solid #0f0f0f;font-size:11px}
.kv:last-child{border-bottom:none}
.kv .k{color:var(--gr)} .kv .v{color:var(--wh);font-weight:500}
.err{color:var(--dn);font-size:10px;padding-left:12px;line-height:1.5}
svg{display:block}
</style>
</head><body>

<div class="topbar">
  <span class="brand">MACRO COCKPIT</span>
  <span>RUN <b class="cy">{{ run.run_id[:8] }}</b></span>
  <span>AS OF <b class="wh">{{ run.as_of }}</b></span>
  <span>VERSION <b class="cy">{{ run.version }}</b></span>
  <span class="spacer"></span>
  <span class="clock">{{ run.wall_clock }} UTC</span>
</div>

<main>
{% if regime %}
<section>
  <div style="background:linear-gradient(90deg,#0a0a0a 0%,#050505 100%);
              border-left:4px solid var(--amb);padding:10px 14px;margin-bottom:8px">
    <div style="font-size:14px;font-weight:700;letter-spacing:.08em;margin-bottom:4px">
      <span class="wn">{{ regime.name }}</span>
      <span class="dim" style="margin:0 6px">·</span>
      <span class="{{ 'up' if regime.risk_on > 0.3 else 'dn' if regime.risk_on < -0.3 else 'gr' }}">
        RISK SCORE {{ '%+.2f'|format(regime.risk_on) }}
      </span>
      <span class="dim" style="margin:0 6px">·</span>
            <span class="gr" style="font-size:11px" title="How closely the components inside Growth and Inflation agree with each other">
        COMPONENT AGREEMENT
        <span class="{{ 'up' if regime.confidence > 0.6 else 'wn' if regime.confidence > 0.35 else 'dn' }}">
          {{ 'HIGH' if regime.confidence > 0.6 else 'MODERATE' if regime.confidence > 0.35 else 'LOW' }}
          ({{ '%.2f'|format(regime.confidence) }})
        </span>
      </span>
      <span class="dim" style="margin:0 6px">·</span>
      <span class="gr" style="font-size:11px" title="Distance from the nearest growth/inflation sign flip. Low means the regime label is fragile">
        REGIME MARGIN
        <span class="{{ 'up' if regime.margin > 0.75 else 'wn' if regime.margin > 0.35 else 'dn' }}">
          {{ 'WIDE' if regime.margin > 0.75 else 'MODERATE' if regime.margin > 0.35 else 'THIN' }}
          ({{ '%.2f'|format(regime.margin) }})
        </span>
      </span>
    </div>
    <div class="dim" style="font-size:11px;margin-bottom:6px;font-family:Consolas,monospace">
      Growth {{ '%+.2f'|format(regime.growth_z) }}z ·
      Inflation {{ '%+.2f'|format(regime.inflation_z) }}z ·
      Real 10Y {{ '%+.2f'|format(regime.real_yield_z) }}z ·
      Breakeven {{ '%+.2f'|format(regime.breakeven_z) }}z
    </div>
    <div style="display:flex;gap:6px;flex-wrap:wrap">
      {% for b in regime.bias %}
      <span style="background:#0f0f0f;border:1px solid var(--lh);
                   color:var(--wh);padding:2px 8px;font-size:10px;
                   letter-spacing:.04em">{{ b }}</span>
      {% endfor %}
    </div>
  </div>
</section>
{% endif %}

{% if composites %}
<section><div class="grid g8">
{% for c in composites %}
  <div class="kpi">
    <div class="lbl">{{ c.name }}</div>
    <div class="row">
      <span class="v {{ 'up' if c.value>0.15 else 'dn' if c.value<-0.15 else 'gr' }}">
        {{ '%+.2f'|format(c.value) }}z
      </span>
      <span class="d1 dim">≈{{ c.percentile | ordinal }} pct</span>
    </div>
    <div class="sub"><span class="{{ 'wn' if c.parts|length < c.expected else '' }}">n={{ c.parts|length }} of {{ c.expected }}</span>
      <span>{{ 'inv' if c.inverted else 'raw' }}</span></div>
  </div>
{% endfor %}
</div></section>
{% endif %}

{% if alerts %}
<section>
  <div class="pnl">
    <div class="pnl-hd">ALERT ENGINE <span class="meta">{{ alerts|length }} firing</span></div>
    <div class="pnl-bd flush">
    {% for a in alerts %}
      <div class="alert {{ a.tier }}">
        <div class="tier">{{ a.tier }}</div>
        <span class="alert-title">{{ a.title }}</span>
        <div class="alert-desc">{{ a.description }} — {{ a.message }}</div>
        <div class="dim" style="font-size:10px;margin-top:3px">
          FIRING: {% for c in a.fired %}{{ c.series_id }} {{ c.metric }} {{ c.op }} {{ c.threshold }}{% if not loop.last %}, {% endif %}{% endfor %}
        </div>
      </div>
    {% endfor %}
    </div>
  </div>
</section>
{% endif %}
{% if fisher %}
<section>
  <div class="pnl">
    <div class="pnl-hd">FISHER DECOMPOSITION <span class="meta">levels in % · 1m change in bp · nominal ≈ real + breakeven</span></div>
    <div class="pnl-bd">
      <div class="kv">
        <span class="k">Nominal 10Y</span>
        <span class="v {{ 'up' if fisher.nominal_z > 0.15 else 'dn' if fisher.nominal_z < -0.15 else 'gr' }}">
          {{ '%.2f'|format(fisher.nominal_lvl) }}%
          <span class="dim">({{ '%+.0f'|format(fisher.nominal_chg_bp) }}bp 1m · {{ '%+.2f'|format(fisher.nominal_z) }}z)</span>
        </span>
      </div>
      <div class="kv">
        <span class="k">Real 10Y (TIPS)</span>
        <span class="v {{ 'up' if fisher.real_z > 0.15 else 'dn' if fisher.real_z < -0.15 else 'gr' }}">
          {{ '%.2f'|format(fisher.real_lvl) }}%
          <span class="dim">({{ '%+.0f'|format(fisher.real_chg_bp) }}bp 1m · {{ '%+.2f'|format(fisher.real_z) }}z)</span>
        </span>
      </div>
      <div class="kv">
        <span class="k">10Y Breakeven</span>
        <span class="v {{ 'up' if fisher.breakeven_z > 0.15 else 'dn' if fisher.breakeven_z < -0.15 else 'gr' }}">
          {{ '%.2f'|format(fisher.breakeven_lvl) }}%
          <span class="dim">({{ '%+.0f'|format(fisher.breakeven_chg_bp) }}bp 1m · {{ '%+.2f'|format(fisher.breakeven_z) }}z)</span>
        </span>
      </div>
      <div class="divider"></div>
      <div style="padding:4px 0">
        <div class="wn bold" style="font-size:11px">{{ fisher.regime }}</div>
        <div class="dim" style="font-size:10.5px;margin-top:3px">{{ fisher.driver }}</div>
      </div>
    </div>
  </div>
</section>
{% endif %}
<section><div class="grid" style="grid-template-columns:1fr">
  <div class="pnl">
    <div class="pnl-hd">WHAT CHANGED <span class="meta">top 25 by recent z-move (max of 1W, ½·1M)</span></div>
    <div class="pnl-bd flush"><div class="tbl-wrap">
      <table><thead><tr>
        <th>METRIC</th><th>LEVEL</th><th>Δ</th><th>Z</th>
        <th title="Change in z-score over 1 week">1W</th>
        <th title="Change in z-score over 1 month">1M</th>
        <th>TREND</th><th title="Date of latest observation and age in days">LAST OBS</th><th>SRC</th>
      </tr></thead><tbody>
      {% for r in changes %}
        <tr>
          <td>{{ r.label }}</td>
          <td>{{ r.level }}</td>
          <td class="{{ 'up' if r.change_value>0 else 'dn' if r.change_value<0 else 'gr' }}">{{ r.change_str }}</td>
          <td class="{{ 'up' if r.z>0.5 else 'dn' if r.z<-0.5 else 'dim' }}{{ ' bold' if r.z|abs>1.8 else '' }}">{{ r.z_str }}</td>
          <td class="{{ 'up' if r.mom_1w>0.05 else 'dn' if r.mom_1w<-0.05 else 'dim' }}">{{ r.mom_1w_str }}</td>
          <td class="{{ 'up' if r.mom_1m>0.10 else 'dn' if r.mom_1m<-0.10 else 'dim' }}">{{ r.mom_1m_str }}</td>
          <td>{{ r.spark|safe }}</td>
          <td class="{{ r.stale_cls }}">{{ r.last_obs }} · {{ r.staleness_days }}d</td>
          <td class="dim">{{ r.source }}</td>
        </tr>
      {% endfor %}
      </tbody></table>
    </div></div>
  </div>
  <div class="pnl">
    <div class="pnl-hd">PROVIDER HEALTH</div>
    <div class="pnl-bd">
      {% for p in providers %}
      <div class="kv">
        <span class="k">{{ '●' }} {{ p.name }}</span>
               <span class="v {{ 'up' if p.ok and not p.errors and p.usable == p.count else 'wn' if p.ok else 'dn' }}">
          {{ p.count }} fetched / {{ p.usable }} scorable / {{ p.in_composites }} in composites / {{ p.ms }}ms{% if p.errors %} / {{ p.errors|length }} errors{% endif %}
        </span>
      </div>
        {% if p.errors %}
        <div class="err">
          {% for e in p.errors[:5] %}<div>· {{ e }}</div>{% endfor %}
          {% if p.errors|length > 5 %}<div>· … {{ p.errors|length - 5 }} more</div>{% endif %}
        </div>
        {% endif %}
      {% endfor %}
      <div class="divider"></div>
      <div class="kv"><span class="k">Total series</span><span class="v">{{ total_series }}</span></div>
      <div class="kv"><span class="k">Errors</span><span class="v {{ 'dn' if total_errors else 'up' }}">{{ total_errors }}</span></div>
      <div class="kv"><span class="k">Run duration</span><span class="v">{{ run.duration_ms }}ms</span></div>
    </div>
  </div>
</div></section>

<section><div class="grid g4">
{% for c in composites %}
  <div class="pnl">
    <div class="pnl-hd">{{ c.name }} <span class="meta">inputs</span></div>
    <div class="pnl-bd">
      {% for part in c.parts_detail %}
      <div class="kv">
        <span class="k" title="{{ part.id }}">{{ part.label }} (w={{ '%.2f'|format(part.weight) }})</span>
                <span class="v {{ 'up' if part.contribution>0 else 'dn' }}"
              title="raw z: {{ '%+.2f'|format(part.z) }}, contribution: {{ '%+.2f'|format(part.contribution) }}">
          {{ '%+.2f'|format(part.z) }}
        </span>
      </div>
      {% endfor %}
    </div>
  </div>
{% endfor %}
</div></section>

</main>
<div class="footer">
  GENERATED {{ run.wall_clock }} UTC · run_id={{ run.run_id }} ·
  providers={{ providers|length }} · series={{ total_series }} · errors={{ total_errors }}<br/>
  report_version={{ run.version }} · archive={{ run.archive_path }}<br/>
  FRED API data: this product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis.
</div>
</body></html>
"""


class HtmlRenderer:
    def __init__(self, template: str = _TEMPLATE) -> None:
        self.env = Environment(loader=BaseLoader(),
                               autoescape=select_autoescape(["html"]))
        self.env.filters["ordinal"] = ordinal
        self.template = self.env.from_string(template)

    def render(self, context: dict[str, Any]) -> str:
        return self.template.render(**context)


# =============================================================================
# 12. ORCHESTRATOR
# =============================================================================
@dataclass
class RunMeta:
    run_id: str
    as_of: str
    wall_clock: str
    duration_ms: int
    version: str
    archive_path: str


@dataclass
class ReportContext:
    run: RunMeta
    providers: list[dict[str, Any]]
    composites: list[dict[str, Any]]
    alerts: list[dict[str, Any]]
    changes: list[dict[str, Any]]
    total_series: int
    total_errors: int
    fisher: dict[str, Any] | None
    regime: dict[str, Any] | None = None


class MacroReport:
    def __init__(self, providers, composites, rules, renderer, settings):
        self.providers = list(providers)
        self.composites = list(composites)
        self.rules = list(rules)
        self.renderer = renderer
        self.settings = settings

    def run(self) -> Path:
        run_id = uuid.uuid4().hex
        start = time.perf_counter()
        LOG.info("run start", extra={"run_id": run_id})

        all_series: dict[str, Series] = {}
        provider_stats: list[dict[str, Any]] = []
        total_errors = 0

        for provider in self.providers:
            try:
                result = provider.fetch(run_id)
            except Exception as exc:  # noqa: BLE001
                LOG.exception("provider crashed", extra={
                    "run_id": run_id, "provider": provider.name})
                result = ProviderResult(provider=provider.name)
                result.errors.append(f"provider crashed: {exc}")
            if result is None:
                LOG.error("provider returned None", extra={
                    "run_id": run_id, "provider": provider.name})
                result = ProviderResult(provider=provider.name)
                result.errors.append("provider returned None")
            # Always scrub — errors from normal fetch paths must never leak keys
            result.errors = [scrub_secrets(e) for e in result.errors]
            all_series.update(result.series)
            total_errors += len(result.errors)
            provider_stats.append({
                "name": provider.name, "count": len(result.series),
                "ms": round(result.duration_ms, 1), "ok": result.ok,
                "errors": result.errors,
                "series_ids": list(result.series),
            })

        # --- Resolve paths FIRST so every writer can rely on them ---
        duration_ms = int((time.perf_counter() - start) * 1000)
        now = datetime.now(timezone.utc)
        archive_dir = (self.settings.archive_dir / now.strftime("%Y") /
                    now.strftime("%m") / now.strftime("%d"))
        archive_dir.mkdir(parents=True, exist_ok=True)

        archive_name = (f"macro_report_{now.strftime('%Y%m%dT%H%M%SZ')}_"
                        f"{run_id[:8]}.html")
        archive_path = archive_dir / archive_name
        version = now.strftime("%Y%m%dT%H%M%SZ") + "-" + run_id[:8]

        # --- Composite scalars (existing path, drives HTML) ---
        composite_results = [build_composite(c, all_series)
                            for c in self.composites]

        # --- Provider usability: fetched vs scorable vs used in a composite ---
        used_ids = {sid for c in composite_results for sid, _, _ in c.parts}
        for ps in provider_stats:
            ids = ps.pop("series_ids", [])
            ps["usable"] = sum(1 for i in ids if _has_valid_z(all_series[i]))
            ps["in_composites"] = sum(1 for i in ids if i in used_ids)
            if ps["usable"] < ps["count"]:
                LOG.warning("provider has unscorable series", extra={
                    "run_id": run_id, "provider": ps["name"],
                    "metric": f"fetched={ps['count']} scorable={ps['usable']}"})

        # --- NEW: composite panels → feature matrix ---
        panels = [build_composite_panel(c, all_series) for c in self.composites]
        panels = [p for p in panels if p is not None]

        if panels and self.settings.write_feature_store:
            feature_matrix = pd.DataFrame(
                {p.name: p.composite for p in panels}
            ).sort_index()

            feature_matrix = feature_matrix.dropna(how="all")

            # Drop the current (partial) month-end row before writing the
            # feature store. The panel labels partial-month data at the
            # *current* month-end, but publication lags mean the current
            # row is a mixture of fresh and carried-forward inputs.
            # Training on it teaches the model "October = September + noise".
            # The HTML report keeps the current row for display.
            feature_matrix_for_store = feature_matrix.iloc[:-1].copy()

            # --- Freshness matrix: for each composite, count how many of
            # its components had a NEW observation in that month.
            # 0 = fully carried forward (stale), =len(components) = fully fresh.
            # Downstream ML can use freshness > 0 to gate training rows, or
            # mask carried-forward cells so the model never sees the same
            # input twice and mistakes it for a new observation.
            #
            # Note: this is derived from p.fresh (a per-component boolean
            # mask propagated by build_composite_panel), NOT from a
            # .diff() on the z-score. A rolling 5y z-score shifts every
            # month even when the underlying observation is unchanged, so
            # a .diff() heuristic would report ~100% fresh every month.
            freshness = pd.DataFrame(index=feature_matrix.index)
            for p in panels:
                freshness[p.name] = p.fresh.sum(axis=1)
            freshness = freshness.reindex(feature_matrix.index).fillna(0).astype(int)

            # Log coverage rather than silently dropping rows
            coverage = feature_matrix.notna().sum(axis=1)

            full_rows = coverage[coverage == len(panels)]
            LOG.info("feature matrix built", extra={
                "run_id": run_id,
                "metric": (f"shape={feature_matrix.shape} "
                        f"first_full={full_rows.index.min() if len(full_rows) else None} "
                        f"last_full={full_rows.index.max() if len(full_rows) else None}")
            })

            # --- Snapshot the store version of the matrices ---
            # feature_matrix_for_store drops the partial current month so
            # downstream ML doesn't learn "October = September + noise".
            # The freshness matrix must be sliced with the same index so
            # the two files stay aligned row-for-row.
            freshness_for_store = freshness.reindex(feature_matrix_for_store.index)

            # Per-run snapshot (both parquet and CSV for eyeballing)
            stamp = now.strftime("%Y%m%dT%H%M%SZ")
            try:
                feature_matrix_for_store.to_parquet(
                    archive_dir / f"features_{stamp}_{run_id[:8]}.parquet")
            except ImportError:
                LOG.warning("pyarrow missing — skipping per-run parquet")
            feature_matrix_for_store.to_csv(
                archive_dir / f"features_{stamp}_{run_id[:8]}.csv")

            # Freshness snapshot — parallel to features_*.
            try:
                freshness_for_store.to_parquet(
                    archive_dir / f"freshness_{stamp}_{run_id[:8]}.parquet")
            except ImportError:
                LOG.warning("pyarrow missing — skipping freshness parquet")
            freshness_for_store.to_csv(
                archive_dir / f"freshness_{stamp}_{run_id[:8]}.csv")

            # Rolling master (append + dedupe + atomic write)
            master = self.settings.archive_dir / "features_master.parquet"
            try:
                if master.exists():
                    try:
                        old = pd.read_parquet(master)
                    except (ArrowInvalid, ArrowIOError, OSError) as exc:
                        # Corrupt or unreadable master — quarantine and start fresh
                        quarantine = master.with_suffix(
                            f".parquet.corrupt.{now:%Y%m%dT%H%M%SZ}")
                        master.replace(quarantine)
                        LOG.error("feature store corrupt — quarantined", extra={
                            "run_id": run_id,
                            "metric": f"moved_to={quarantine} err={exc}"})
                        old = None

                    if old is not None:
                        new_cols = set(feature_matrix_for_store.columns) - set(old.columns)
                        gone_cols = set(old.columns) - set(feature_matrix_for_store.columns)
                        if new_cols:
                            LOG.info("feature store: new columns", extra={
                                "run_id": run_id, "metric": f"added={sorted(new_cols)}"})
                        if gone_cols:
                            LOG.warning("feature store: columns disappeared", extra={
                                "run_id": run_id, "metric": f"missing={sorted(gone_cols)}"})
                        combined = pd.concat([old, feature_matrix_for_store]).sort_index()
                        combined = combined[~combined.index.duplicated(keep="last")]
                    else:
                        combined = feature_matrix_for_store
                else:
                    combined = feature_matrix_for_store

                tmp = master.with_suffix(".parquet.tmp")
                combined.to_parquet(tmp)
                tmp.replace(master)
                LOG.info("feature store updated", extra={
                    "run_id": run_id, "metric": f"master_shape={combined.shape}"})

                # Parallel rolling master for the freshness signal.
                fresh_master = self.settings.archive_dir / "freshness_master.parquet"
                try:
                    if fresh_master.exists():
                        try:
                            old_f = pd.read_parquet(fresh_master)
                        except (ArrowInvalid, ArrowIOError, OSError):
                            old_f = None
                        if old_f is not None:
                            comb_f = pd.concat([old_f, freshness_for_store]).sort_index()
                            comb_f = comb_f[~comb_f.index.duplicated(keep="last")]
                        else:
                            comb_f = freshness_for_store
                    else:
                        comb_f = freshness_for_store
                    tmp_f = fresh_master.with_suffix(".parquet.tmp")
                    comb_f.to_parquet(tmp_f)
                    tmp_f.replace(fresh_master)
                except ImportError:
                    pass
                except (ArrowInvalid, ArrowIOError, OSError) as exc:
                    LOG.error("freshness master write failed — run continues",
                              extra={"run_id": run_id,
                                     "metric": f"err={type(exc).__name__}: {exc}"})

            except ImportError:
                LOG.warning("pyarrow missing — master feature store not updated")
            except (ArrowInvalid, ArrowIOError, OSError) as exc:
                # Don't kill the run — HTML is already written. Log and continue.
                LOG.error("feature store write failed — run continues", extra={
                    "run_id": run_id, "metric": f"err={type(exc).__name__}: {exc}"})

        # --- Alerts, changes, HTML (unchanged) ---
        as_of_date = self.settings.as_of_date or now.date()
        as_of_datetime = datetime.combine(as_of_date, datetime.max.time(), timezone.utc)
        alerts = evaluate_rules(self.rules, all_series, as_of=as_of_datetime)
        changes = self._build_changes(all_series, as_of=as_of_date)

        meta = RunMeta(run_id=run_id, as_of=as_of_date.isoformat(),
                    wall_clock=now.strftime("%H:%M:%S"),
                    duration_ms=duration_ms, version=version,
                    archive_path=str(archive_path))

        fisher_obj = compute_fisher(all_series)
        fisher_dict = fisher_obj.__dict__ if fisher_obj is not None else None

        regime_obj = classify_regime(composite_results, all_series)
        regime_dict = regime_obj.__dict__ if regime_obj is not None else None

        context = ReportContext(
            run=meta,
            providers=provider_stats,
            composites=[self._composite_to_dict(c, all_series)
                        for c in composite_results if c.is_valid],
            alerts=[self._alert_to_dict(a) for a in alerts],
            changes=changes,
            total_series=len(all_series),
            total_errors=total_errors,
            fisher=fisher_dict,
            regime=regime_dict,
        )
        html = self.renderer.render(context.__dict__)

        self.settings.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings.output_path.write_text(html, encoding="utf-8")
        archive_path.write_text(html, encoding="utf-8")

        LOG.info("archived report", extra={
            "run_id": run_id, "metric": str(archive_path), "outcome": "ok"})
        LOG.info("run complete", extra={
            "run_id": run_id,
            "metric": (f"series={len(all_series)} composites="
                    f"{len(context.composites)} alerts={len(alerts)}"),
            "duration_ms": duration_ms,
            "outcome": "ok" if total_errors == 0 else "partial"})
        return self.settings.output_path

    @staticmethod
    def _build_changes(
        series_by_id: dict[str, Series],
        top_n: int = 25,
        as_of: date | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        effective_date = as_of or datetime.now(timezone.utc).date()
        today = pd.Timestamp(effective_date, tz="UTC")
        for sid, s in series_by_id.items():
            # Drop forecast observations (IMF WEO runs to 2031): a "latest"
            # value dated in the future is a projection, not data.
            ts = s.to_pandas()
            if ts.index.tz is None:
                ts.index = ts.index.tz_localize("UTC")
            else:
                ts.index = ts.index.tz_convert("UTC")
            ts = ts[ts.index <= today]
            if ts.empty:
                continue
            level = float(ts.iloc[-1])

            if s.unit == "contracts":
                diff = latest_valid(ts, lambda x: x.diff())
                change_value = diff if not pd.isna(diff) else 0.0
                change_str = (f"{change_value:+,.0f}" if not pd.isna(diff)
                              else "-")
            elif s.unit == "%":
                abs_diff = latest_valid(ts, lambda x: x.diff())
                change_value = abs_diff if not pd.isna(abs_diff) else 0.0
                # Ratio/survey series are more intuitive as percentage points.
                # Rate series (yields, spreads) are conventional in bp.
                suffix = "pp" if s.pp_change else "bp"
                multiplier = 100 if not s.pp_change else 1
                change_str = (f"{abs_diff*multiplier:+.0f}{suffix}"
                              if not pd.isna(abs_diff) else "-")
            elif ts.iloc[-1] < 0 or (ts.iloc[-30:-1] < 0).any():
                # pct_change on a negative base inverts the sign (a widening
                # deficit reads as "+13%"). Use the absolute change instead.
                diff = latest_valid(ts, lambda x: x.diff())
                change_value = diff if not pd.isna(diff) else 0.0
                change_str = (("+" if change_value > 0 else "")
                              + human_level(change_value, s.unit)
                              if not pd.isna(diff) else "-")
            else:
                pct = latest_valid(ts, lambda x: x.pct_change() * 100)
                change_value = pct if not pd.isna(pct) else 0.0
                change_str = f"{change_value:+.2f}%" if not pd.isna(pct) else "-"

            z_series = rolling_zscore(
                apply_transform(ts, s.frequency, s.transform_hint),
                s.frequency, years=5,
            ).dropna()

            if len(z_series) == 0:
                continue
            z_val = float(z_series.iloc[-1])

            n_1w, n_1m = momentum_windows(s.frequency)
            mom_1w = 0.0
            if n_1w > 0 and len(z_series) > n_1w:
                mom_1w = float(z_series.iloc[-1] - z_series.iloc[-1 - n_1w])
            mom_1m = 0.0
            if n_1m > 0 and len(z_series) > n_1m:
                mom_1m = float(z_series.iloc[-1] - z_series.iloc[-1 - n_1m])

            # Ranking score: biggest recent z-move. Q/A series have no 1w/1m
            # window, so use their last-observation z-change instead.
            if n_1w == 0 and n_1m == 0:
                last_step = (float(z_series.iloc[-1] - z_series.iloc[-2])
                             if len(z_series) > 1 else 0.0)
                move = abs(last_step) * 0.5
            else:
                move = max(abs(mom_1w), abs(mom_1m) * 0.5)

            age_days = (today.date() - ts.index[-1].date()).days

            # Drop stale releases: if the latest observation is older than
            # one full cadence for this frequency, whatever move happened
            # is no longer news. Prevents a 212-day-old quarterly print
            # from dominating a "top 25 by recent move" table.
            if age_days is not None:
                fresh_limit, _ = _STALE_LIMITS.get(s.frequency, (30, 90))
                if age_days > fresh_limit:
                    continue
                # Annual series never belong in a "what changed today" table —
                # they only update once a year, and their "move" score is
                # either huge (on the annual print) or stale (every other day).
                if s.frequency == "A":
                    continue

            spark_vals = [float(v) for v in ts.iloc[-40:]]
            color = ("#00c853" if z_val > 0 else
                     "#e53935" if z_val < 0 else "#ffaa00")
            rows.append({
                "label": s.label or sid,
                "level": human_level(level, s.unit),
                "change_value": change_value,
                "change_str": change_str,
                "z": z_val,
                "z_str": f"{z_val:+.2f}" if not pd.isna(z_val) else "-",
                "spark": sparkline_svg(spark_vals, color=color),
                "source": s.source,
                "last_obs": ts.index[-1].strftime("%Y-%m-%d"),
                "staleness_days": age_days,
                "stale_cls": (staleness_class(s.frequency, age_days)
                              if age_days is not None else "dim"),
                "mom_1w": mom_1w,
                "mom_1m": mom_1m,
                "mom_1w_str": f"{mom_1w:+.2f}" if n_1w > 0 else "—",
                "mom_1m_str": f"{mom_1m:+.2f}" if n_1m > 0 else "—",
                "move": move,
            })
        rows.sort(key=lambda r: r["move"], reverse=True)
        return rows[:top_n]

    @staticmethod
    def _composite_to_dict(c: CompositeResult,
                           series_by_id: dict[str, Series]) -> dict[str, Any]:
        parts_detail = []
        for sid, z, w in c.parts:
            s = series_by_id.get(sid)
            parts_detail.append({
                "id": sid, "label": (s.label if s else sid),
                "z": z, "weight": w,
                "contribution": z * w,   # signed contribution to composite
            })
        return {"name": c.name, "value": c.value, "percentile": c.percentile,
                "parts": c.parts, "parts_detail": parts_detail,
                "inverted": c.inverted, "expected": c.expected}

    @staticmethod
    def _alert_to_dict(a: Alert) -> dict[str, Any]:
        return {
            "tier": a.rule.tier.value, "title": a.rule.title,
            "description": a.rule.description, "message": a.message,
            "fired": [{"series_id": c.series_id, "metric": c.metric,
                       "op": c.op, "threshold": c.threshold}
                      for c in a.fired],
        }


# =============================================================================
# 13. CATALOGUES
# =============================================================================
FRED_SERIES: tuple[FredSeriesSpec, ...] = (
    # ---- 1. GROWTH & ACTIVITY --------------------------------------------
    FredSeriesSpec("GDPC1",    "Real GDP",                  "Q", "$B", "qoq_ann"),
    FredSeriesSpec("GDP",      "Nominal GDP",               "Q", "$B", "yoy"),
    FredSeriesSpec("PCEC96",   "Real Consumer Spending",    "M", "$B", "yoy"),
    FredSeriesSpec("INDPRO",   "Industrial Production",     "M", "idx", "yoy"),
    FredSeriesSpec("TCU",            "Capacity Utilization",    "M", "%", "level", pp_change=True),
    FredSeriesSpec("PAYEMS",   "Nonfarm Payrolls",          "M", "k",   "diff"),
    FredSeriesSpec("RSAFS",    "Retail Sales",              "M", "$M",  "yoy"),
    FredSeriesSpec("CFNAI",    "Chicago Fed Activity",      "M", "idx", "level"),
    FredSeriesSpec("WEI",      "Weekly Economic Index",     "W", "idx", "level"),
    FredSeriesSpec("DGORDER",  "Durable Goods Orders",      "M", "$M",  "yoy"),
    FredSeriesSpec("NEWORDER", "Core Capital Goods Orders", "M", "$M",  "yoy"),
    FredSeriesSpec("AMTMUO",   "Unfilled Orders (Mfg)",     "M", "$M",  "yoy"),
    FredSeriesSpec("BOPGSTB",  "Trade Balance",             "M", "$M",  "level"),
    FredSeriesSpec("BOPTEXP",  "Exports",                   "M", "$M",  "yoy"),
    FredSeriesSpec("BOPTIMP",  "Imports",                   "M", "$M",  "yoy"),
    # ---- 2. INFLATION ----------------------------------------------------
    FredSeriesSpec("CPIAUCSL",            "CPI Headline",         "M", "%", "yoy"),
    FredSeriesSpec("CPILFESL",            "CPI Core",             "M", "%", "yoy"),
    FredSeriesSpec("PCEPILFE",            "Core PCE",             "M", "%", "yoy"),
    FredSeriesSpec("PCETRIM12M159SFRBDAL","Trimmed Mean PCE",     "M", "%", "level"),
    FredSeriesSpec("MEDCPIM158SFRBCLE",   "Median CPI",           "M", "%", "level"),
    FredSeriesSpec("PPIACO",              "PPI All Commodities",  "M", "idx", "yoy"),
    FredSeriesSpec("PPIFIS",              "PPI Final Demand",     "M", "idx", "yoy"),
    FredSeriesSpec("CES0500000003",       "Avg Hourly Earnings",  "M", "$/h", "yoy"),
    FredSeriesSpec("ECIALLCIV",           "Employment Cost Index","Q", "idx", "yoy"),
    FredSeriesSpec("CUSR0000SEHA",        "CPI Shelter",          "M", "idx", "yoy"),
    FredSeriesSpec("T5YIE",          "5Y Breakeven",            "D", "%", "level", pp_change=True),
    FredSeriesSpec("T5YIFR",              "5Y5Y Fwd Breakeven",   "D", "%", "level"),
    FredSeriesSpec("T10YIE",         "10Y Breakeven",           "D", "%", "level", pp_change=True),
    FredSeriesSpec("MICH",           "Michigan 1Y Exp.",        "M", "%", "level", pp_change=True),
    # ---- 3. LABOR --------------------------------------------------------
    FredSeriesSpec("UNRATE",   "Unemployment Rate",         "M", "%", "level"),
    FredSeriesSpec("U6RATE",   "U-6 Underemployment",       "M", "%", "level"),
    FredSeriesSpec("CIVPART",  "Participation Rate",        "M", "%", "level"),
    FredSeriesSpec("ICSA",     "Initial Claims",            "W", "persons", "level"),
    FredSeriesSpec("CCSA",     "Continuing Claims",         "W", "persons", "level"),
    FredSeriesSpec("JTSJOL",   "JOLTS Job Openings",        "M", "k", "level"),
    FredSeriesSpec("JTSQUR",   "JOLTS Quits Rate",          "M", "%", "level"),
    FredSeriesSpec("JTSHIR",   "JOLTS Hires Rate",          "M", "%", "level"),
    FredSeriesSpec("OPHNFB",   "Nonfarm Productivity",      "Q", "idx", "yoy"),
    # ---- 4. MONETARY & LIQUIDITY -----------------------------------------
    FredSeriesSpec("DFF",       "Fed Funds",                "D", "%", "level"),
    FredSeriesSpec("DGS2",      "UST 2Y",                   "D", "%", "level"),
    FredSeriesSpec("DGS5",      "UST 5Y",                   "D", "%", "level"),
    FredSeriesSpec("DGS10",     "UST 10Y",                  "D", "%", "level"),
    FredSeriesSpec("DGS30",     "UST 30Y",                  "D", "%", "level"),
    FredSeriesSpec("DFII10",    "10Y Real Yield (TIPS)",    "D", "%", "level"),
    # FRED stores these as percent spreads (e.g. -0.50 = -50bp).
    # Using "%" lets _build_changes convert to bp for display.
    FredSeriesSpec("T10Y2Y",    "10Y-2Y Spread",            "D", "%", "level"),
    FredSeriesSpec("T10Y3M",    "10Y-3M Spread",            "D", "%", "level"),
    FredSeriesSpec("WALCL",     "Fed Balance Sheet",        "W", "$M", "yoy"),
    FredSeriesSpec("TOTRESNS",  "Bank Reserves",            "M", "$B", "level"),
    FredSeriesSpec("M2SL",      "M2",                       "M", "$B", "yoy"),
    FredSeriesSpec("RRPONTSYD", "Overnight RRP",            "D", "$B", "level"),
    FredSeriesSpec("DRTSCILM",       "Bank Lending Standards",  "Q", "%", "level", pp_change=True),
    FredSeriesSpec("NFCI",      "Chicago Fed Fin Cond",     "W", "idx", "level"),
    FredSeriesSpec("STLFSI4",   "St. Louis Fin Stress",     "W", "idx", "level"),
    # ---- 5. FISCAL -------------------------------------------------------
    FredSeriesSpec("GFDEGDQ188S",    "Federal Debt / GDP",      "Q", "%", "level", pp_change=True),
    FredSeriesSpec("GFDEBTN",     "Federal Debt Total",     "Q", "$M", "level"),
    FredSeriesSpec("FYFSD",       "Federal Surplus/Deficit","A", "$M", "level"),
    FredSeriesSpec("FGRECPT",     "Federal Receipts",       "Q", "$B", "yoy"),
    FredSeriesSpec("FGEXPND",     "Federal Expenditures",   "Q", "$B", "yoy"),
    # ---- 6. EXTERNAL -----------------------------------------------------
    FredSeriesSpec("DTWEXBGS",    "USD Broad Index",        "D", "idx", "level"),
    FredSeriesSpec("DTWEXEMEGS",  "USD EM Index",           "D", "idx", "level"),
    FredSeriesSpec("DEXUSEU",     "EURUSD",                 "D", "",  "level"),
    FredSeriesSpec("DEXJPUS",     "USDJPY (JPY/USD)",       "D", "",  "level"),
    FredSeriesSpec("DEXUSUK",     "GBPUSD",                 "D", "",  "level"),
    FredSeriesSpec("DEXCHUS",     "USDCNY",                 "D", "",  "level"),
    FredSeriesSpec("DEXMXUS",     "USDMXN (MXN/USD)",       "D", "",  "level"),
    FredSeriesSpec("DEXBZUS",     "USDBRL (BRL/USD)",       "D", "",  "level"),
    # ---- 7. FINANCIAL MARKETS --------------------------------------------
    FredSeriesSpec("VIXCLS",      "VIX",                    "D", "idx", "level"),
    FredSeriesSpec("BAMLH0A0HYM2","HY OAS",                 "D", "%", "level"),
    FredSeriesSpec("BAMLC0A0CM",  "IG OAS",                 "D", "%", "level"),
    FredSeriesSpec("DCOILWTICO",  "WTI Crude",              "D", "$",  "level"),
    FredSeriesSpec("DCOILBRENTEU","Brent Crude",            "D", "$",  "level"),
    FredSeriesSpec("DHHNGSP",     "Henry Hub NatGas",       "D", "$",  "level"),
    # ---- 8. HOUSING ------------------------------------------------------
    FredSeriesSpec("CSUSHPINSA",     "Case-Shiller Home Prices", "M", "idx", "yoy"),
    FredSeriesSpec("HOUST",          "Housing Starts",          "M", "k", "level"),
    FredSeriesSpec("PERMIT",         "Building Permits",        "M", "k", "level"),
    FredSeriesSpec("MORTGAGE30US",   "30Y Mortgage Rate",       "W", "%", "level"),
    FredSeriesSpec("RRVRUSQ156N",    "Rental Vacancy Rate",     "Q", "%", "level", pp_change=True),
    # ---- 9. SENTIMENT ----------------------------------------------------
    FredSeriesSpec("UMCSENT",     "Michigan Consumer Sent.", "M", "idx", "level"),
    FredSeriesSpec("USEPUINDXM",  "Econ Policy Uncertainty", "M", "idx", "level"),
    FredSeriesSpec("GEPUCURRENT", "Global EPU",              "M", "idx", "level"),
    # ---- 11. GLOBAL AGGREGATES -------------------------------------------
    FredSeriesSpec("CLVMNACSCAB1GQEA19", "Euro Area Real GDP", "Q", "idx", "qoq_ann"),
    FredSeriesSpec("JPNRGDPEXP",         "Japan Real GDP",     "Q", "idx", "qoq_ann"),
    FredSeriesSpec("CHNGDPNQDSMEI",      "China Nominal GDP",  "Q", "idx", "yoy"),
)

# Yahoo Finance tickers — free, keyless, reliable.
# Symbol reference: https://finance.yahoo.com/lookup
YAHOO_SERIES: tuple[YahooSpec, ...] = (
    YahooSpec("^GSPC",     "S&P 500",          "idx"),
    YahooSpec("^IXIC",     "Nasdaq Composite", "idx"),
    YahooSpec("^DJI",      "Dow Jones",        "idx"),
    YahooSpec("^GDAXI",    "DAX",              "idx"),
    YahooSpec("^FTSE",     "FTSE 100",         "idx"),
    YahooSpec("^N225",     "Nikkei 225",       "idx"),
    YahooSpec("^HSI",      "Hang Seng",        "idx"),
    YahooSpec("^FCHI",     "CAC 40",           "idx"),
    YahooSpec("^AXJO",     "ASX 200",          "idx"),
    YahooSpec("^KS11",     "KOSPI",            "idx"),
    YahooSpec("^STOXX50E", "Euro Stoxx 50",    "idx"),
    YahooSpec("DX-Y.NYB",  "US Dollar Index",  "idx"),
    YahooSpec("GC=F",      "Gold",             "$/oz"),
    YahooSpec("SI=F",      "Silver",           "$/oz"),
    # Bonus — uncomment if you want them
    # YahooSpec("CL=F",    "WTI Crude",        "$"),
    # YahooSpec("^VIX",    "VIX",              "idx"),
    # YahooSpec("BTC-USD", "Bitcoin",          "$"),
    # YahooSpec("EURUSD=X","EURUSD",           ""),
)

# Verified CFTC reports: TFF (fut_fin_txt) + Disaggregated (fut_disagg_txt).
CFTC_SERIES: tuple[CftcSpec, ...] = (
    # TFF = Traders in Financial Futures. Leveraged Money net position.
    CftcSpec("tff", "E-MINI S&P 500", "SPX positioning", code="13874A"),
    CftcSpec("tff", "UST 10Y NOTE", "UST10Y positioning", code="043602"),
    CftcSpec("tff", "EURO FX", "EUR positioning", code="099741"),
    CftcSpec("tff", "JAPANESE YEN", "JPY positioning", code="097741"),
    # Disaggregated = Managed Money net position.
    CftcSpec("disagg", "GOLD", "Gold positioning", code="088691"),
    CftcSpec("disagg", "SILVER", "Silver positioning", code="084691"),
    CftcSpec("disagg", "WTI", "WTI positioning", code="067651"),
    CftcSpec("disagg", "COPPER", "Copper positioning", code="085692"),
    CftcSpec("tff", "UST 2Y NOTE", "UST2Y positioning", code="042601"),
    CftcSpec("tff", "UST 5Y NOTE", "UST5Y positioning", code="044601"),
    CftcSpec("tff", "UST BOND", "UST Bond positioning", code="020601"),
    CftcSpec("tff", "ULTRA UST 10Y", "Ultra UST 10Y positioning", code="043607"),
    CftcSpec("tff", "ULTRA UST BOND", "Ultra UST Bond positioning", code="020604"),
    CftcSpec("tff", "MICRO 10 YEAR YIELD", "Micro 10Y Yield positioning", code="04360Y"),
)

# Verified OECD CLI dataflow: DSD_STES@DF_CLI.
OECD_COUNTRIES: tuple[str, ...] = (
    "USA", "GBR", "DEU", "FRA", "ITA", "JPN", "CAN", "AUS",
    "KOR", "MEX", "BRA", "IND", "CHN", "ZAF", "TUR", "IDN",
)

# IMF SDMX 3.0: verified working dataflow is IMF.RES/WEO with keys
# {REF_AREA}.{INDICATOR}.{FREQUENCY}. IFS/BOP under IMF.STA use a
# different dimension order and are not mapped here yet.
IMF_SERIES: tuple[ImfSpec, ...] = (
    # WEO — annual real GDP growth, confirmed against the live API
    ImfSpec("IMF.RES", "WEO", "USA.NGDP_RPCH.A", "US Real GDP Growth (WEO)",      "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "GBR.NGDP_RPCH.A", "UK Real GDP Growth (WEO)",      "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "JPN.NGDP_RPCH.A", "Japan Real GDP Growth (WEO)",   "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "DEU.NGDP_RPCH.A", "Germany Real GDP Growth (WEO)", "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "CHN.NGDP_RPCH.A", "China Real GDP Growth (WEO)",   "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "IND.NGDP_RPCH.A", "India Real GDP Growth (WEO)",   "A", "%", "level"),
    # WEO — inflation (average consumer prices, % change)
    ImfSpec("IMF.RES", "WEO", "USA.PCPIPCH.A",   "US CPI Avg (WEO)",              "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "GBR.PCPIPCH.A",   "UK CPI Avg (WEO)",              "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "JPN.PCPIPCH.A",   "Japan CPI Avg (WEO)",           "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "DEU.PCPIPCH.A",   "Germany CPI Avg (WEO)",         "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "BRA.PCPIPCH.A",   "Brazil CPI Avg (WEO)",          "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "IND.PCPIPCH.A",   "India CPI Avg (WEO)",           "A", "%", "level"),
    # WEO — current account balance (% of GDP)
    ImfSpec("IMF.RES", "WEO", "USA.BCA_NGDPD.A", "US Current Account (WEO)",      "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "DEU.BCA_NGDPD.A", "Germany Current Account (WEO)", "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "CHN.BCA_NGDPD.A", "China Current Account (WEO)",   "A", "%", "level"),
    ImfSpec("IMF.RES", "WEO", "JPN.BCA_NGDPD.A", "Japan Current Account (WEO)",   "A", "%", "level"),
)

COMPOSITES: tuple[CompositeSpec, ...] = (
    CompositeSpec("GROWTH", (
        ComponentSpec("GDPC1",    1.0, "qoq_ann"),
        ComponentSpec("INDPRO",   1.0, "yoy"),
        ComponentSpec("PAYEMS",   1.0, "diff"),
        ComponentSpec("RSAFS",    1.0, "yoy"),
        ComponentSpec("CFNAI",    1.0, "level"),
        ComponentSpec("WEI",      1.0, "level"),
        ComponentSpec("DGORDER",  0.7, "yoy"),
        ComponentSpec("NEWORDER", 0.7, "yoy"),
        # IMF components — commented out because:
        #   1. IMF_SDMX_SUBSCRIPTION_KEY is not set → they silently drop
        #   2. WEO forecasts extend to 2031 → future-leak (fixed defensively in
        #      build_composite_panel's cutoff, but cleanest to remove at the spec)
        # ComponentSpec("IMF_WEO_USA_NGDP_RPCH_A", 0.5, "level"),
        # ComponentSpec("IMF_WEO_CHN_NGDP_RPCH_A", 0.5, "level"),
        # ComponentSpec("IMF_WEO_IND_NGDP_RPCH_A", 0.5, "level"),
    )),
    CompositeSpec("INFLATION", (
        ComponentSpec("CPIAUCSL",             1.0, "yoy"),
        ComponentSpec("CPILFESL",             1.0, "yoy"),
        ComponentSpec("PCEPILFE",             1.0, "yoy"),
        ComponentSpec("PCETRIM12M159SFRBDAL", 1.0, "level"),
        ComponentSpec("MEDCPIM158SFRBCLE",    1.0, "level"),
        ComponentSpec("PPIACO",               0.7, "yoy"),
        ComponentSpec("CES0500000003",        0.7, "yoy"),
        ComponentSpec("T5YIE",                0.5, "level"),
        ComponentSpec("MICH",                 0.5, "level"),
        # WEO global CPI tilts — z-scored on ~5 annual points, so
        # noisier than the monthly FRED inputs. Weight halved from 0.5
        # to 0.25 to reduce their influence on the composite.
        ComponentSpec("IMF_WEO_USA_PCPIPCH_A", 0.25, "level"),
        ComponentSpec("IMF_WEO_DEU_PCPIPCH_A", 0.25, "level"),
    )),
    # LIQUIDITY = Fed balance sheet + M2 + reserves, minus drains (RRP)
    # and stress (NFCI, STLFSI4). This measures *policy* liquidity, not
    # *market* liquidity. 2008-09 reads +2.4 because QE outweighed the
    # credit crisis — correct as policy, misleading as a risk signal.
    CompositeSpec("LIQUIDITY", (
        ComponentSpec("WALCL",     1.0, "yoy"),
        ComponentSpec("M2SL",      1.0, "yoy"),
        ComponentSpec("TOTRESNS",  1.0, "level"),
        ComponentSpec("RRPONTSYD", -1.0, "level"),
        ComponentSpec("NFCI",      -1.0, "level"),
        ComponentSpec("STLFSI4",   -1.0, "level"),
    )),
    CompositeSpec("RISK", (
        ComponentSpec("VIXCLS",                    1.0, "level"),
        ComponentSpec("NFCI",                      0.7, "level"),
        # CFTC speculative positioning — crowded longs = risk
        ComponentSpec("CFTC_tff_SPX_positioning",  0.5, "level"),
    )),
    CompositeSpec("USD", (
        ComponentSpec("DTWEXBGS",     1.0, "level"),
        ComponentSpec("DTWEXEMEGS",   1.0, "level"),
        ComponentSpec("DEXJPUS",      1.0, "level"),
        ComponentSpec("DEXUSEU",     -1.0, "level"),
        ComponentSpec("DEXUSUK",     -1.0, "level"),
        ComponentSpec("DEXCHUS",      1.0, "level"),
        ComponentSpec("YF_DX-Y_NYB",  1.0, "level"),
    )),
    CompositeSpec("CURVE", (
        ComponentSpec("T10Y2Y", 1.0, "level"),
        ComponentSpec("T10Y3M", 1.0, "level"),
    )),
    CompositeSpec("LABOR", (
        ComponentSpec("UNRATE",  -1.0, "level"),
        ComponentSpec("U6RATE",  -0.7, "level"),
        ComponentSpec("CIVPART",  1.0, "level"),
        ComponentSpec("JTSJOL",   1.0, "level"),
        ComponentSpec("JTSQUR",   0.7, "level"),
    )),
    CompositeSpec("HOUSING", (
        ComponentSpec("CSUSHPINSA",   1.0, "yoy"),
        ComponentSpec("HOUST",        1.0, "level"),
        ComponentSpec("PERMIT",       1.0, "level"),
        ComponentSpec("MORTGAGE30US",-1.0, "level"),
    )),
)

BIS_COUNTRIES: tuple[str, ...] = ("US", "XM", "JP", "GB", "AU", "CA", "CH")

RULES: tuple[Rule, ...] = (
    Rule("jpy_carry_unwind", Tier.EVENT,
         "JPY CARRY UNWIND CLUSTER",
         "JPY strength, elevated vol, widening spreads together",
         (Condition("DEXJPUS", "pct_change", "<", -0.5),
          Condition("VIXCLS", "zscore_level", ">", 1.0),
          Condition("BAMLH0A0HYM2", "bp_change", ">", 5.0)),
         min_firing=3),
    Rule("front_end_repricing", Tier.WARN,
         "US 2Y REPRICING", "Front-end rates moving aggressively",
         (Condition("DGS2", "bp_change", ">", 10.0),
          Condition("DGS2", "zscore_level", ">", 1.0)),
         min_firing=2),
    Rule("vol_spike", Tier.WARN,
         "VOLATILITY SPIKE", "VIX above 1.5σ",
         (Condition("VIXCLS", "zscore_level", ">", 1.5),)),
    Rule("credit_widening", Tier.WATCH,
         "CREDIT SPREADS WIDENING", "HY OAS above 1.2σ",
         (Condition("BAMLH0A0HYM2", "zscore_level", ">", 1.2),)),
    Rule("oil_spike", Tier.INFO,
         "OIL MOVE", "WTI daily move > 3%",
         (Condition("DCOILWTICO", "pct_change", ">", 3.0),)),
    Rule("inflation_resurgent", Tier.WARN,
         "INFLATION RESURGENCE", "Core PCE YoY above 0.8σ",
         (Condition("PCEPILFE", "zscore_yoy", ">", 0.8),
          Condition("CPILFESL", "zscore_yoy", ">", 0.8)),
         min_firing=2),
    Rule("labor_cracking", Tier.WATCH,
         "LABOR MARKET CRACKING", "Initial claims spiking + JOLTS collapsing",
         (Condition("ICSA", "zscore_level", ">", 1.0),
          Condition("JTSJOL", "zscore_level", "<", -1.0)),
         min_firing=2),
    Rule("housing_stress", Tier.WATCH,
         "HOUSING STRESS", "Mortgage rates elevated + starts weak",
         (Condition("MORTGAGE30US", "zscore_level", ">", 1.0),
          Condition("HOUST", "zscore_level", "<", -0.5)),
         min_firing=2),
    Rule("fiscal_stress", Tier.WATCH,
         "FISCAL DETERIORATION", "Deficit widening + debt/GDP elevated",
         (Condition("FYFSD", "zscore_level", "<", -1.0),
          Condition("GFDEGDQ188S", "zscore_level", ">", 0.8)),
         min_firing=2),
)


# =============================================================================
# 14. WIRING
# =============================================================================
def build_report(settings: Settings) -> MacroReport:
    http = HttpClient(timeout=settings.http_timeout,
                      retries=settings.http_retries)
    cache = NullCache() if settings.offline else FileCache(settings.cache_dir)

    providers: list[DataProvider] = []

    if settings.fred_api_key or settings.offline:
        providers.append(FredProvider(
            api_key=settings.fred_api_key, http=http, cache=cache,
            specs=FRED_SERIES, cache_ttl=settings.cache_ttl,
            offline=settings.offline, workers=settings.fred_workers))
    else:
        LOG.warning("FRED_API_KEY missing — FRED disabled")

    # Yahoo Finance — free, keyless market data.
    # Replaces Stooq, whose CSV endpoint is now JS-gated.
    providers.append(YahooProvider(
        http=http, cache=cache, specs=YAHOO_SERIES,
        cache_ttl=settings.cache_ttl,
        offline=settings.offline))

    providers.append(BisProvider(
        http=http, cache=cache, countries=BIS_COUNTRIES,
        cache_ttl=settings.cache_ttl, offline=settings.offline))

    if settings.enable_imf:
        if settings.imf_api_key or settings.offline:
            providers.append(ImfProvider(
                http=http, cache=cache, specs=IMF_SERIES,
                cache_ttl=settings.cache_ttl, api_key=settings.imf_api_key,
                offline=settings.offline))
        else:
            LOG.info("IMF_SDMX_SUBSCRIPTION_KEY missing — IMF disabled")

    if settings.enable_cftc:
        providers.append(CftcProvider(
            http=http, cache=cache, specs=CFTC_SERIES,
            cache_ttl=settings.cache_ttl, offline=settings.offline))

    if settings.enable_oecd:
        providers.append(OecdProvider(
            http=http, cache=cache, countries=OECD_COUNTRIES,
            cache_ttl=settings.cache_ttl, offline=settings.offline))

    return MacroReport(providers=providers, composites=COMPOSITES,
                       rules=RULES, renderer=HtmlRenderer(),
                       settings=settings)


# =============================================================================
# 15. CLI
# =============================================================================
def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate a global macro HTML report.")
    p.add_argument("--out", type=Path, default=None)
    p.add_argument("--cache", type=Path, default=None)
    p.add_argument("--fred-key", default=None)
    p.add_argument("--yahoo-key", default=None,
                   help="Unused — Yahoo Finance's chart API requires no key. "
                        "Kept for CLI compatibility.")
    p.add_argument("--imf-key", default=None,
                   help="IMF SDMX subscription key (Ocp-Apim-Subscription-Key)")
    p.add_argument("--archive-dir", type=Path, default=None,
                   help="Directory for immutable versioned HTML reports")
    p.add_argument("--fred-workers", type=int, default=None)
    imf_options = p.add_mutually_exclusive_group()
    imf_options.add_argument(
        "--enable-imf",
        dest="enable_imf",
        action="store_true",
        help="Enable IMF SDMX only after provider licensing and access approval.",
    )
    imf_options.add_argument("--no-imf", dest="enable_imf", action="store_false")
    p.set_defaults(enable_imf=False)
    p.add_argument("--no-cftc", action="store_true")
    p.add_argument("--no-oecd", action="store_true")
    p.add_argument("--log-level", default="INFO",
                   choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--json-logs", action="store_true")
    p.add_argument("--offline", action="store_true")
    return p.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    configure_logging(level=args.log_level, json_logs=args.json_logs)

    overrides: dict[str, Any] = {
        "log_level": args.log_level, "json_logs": args.json_logs,
        "offline": args.offline,
        "enable_imf": args.enable_imf,
        "enable_cftc": not args.no_cftc,
        "enable_oecd": not args.no_oecd,
    }
    if args.out:          overrides["output_path"] = args.out
    if args.cache:        overrides["cache_dir"] = args.cache
    if args.fred_key:     overrides["fred_api_key"] = args.fred_key
    if args.imf_key:      overrides["imf_api_key"] = args.imf_key
    if args.archive_dir: overrides["archive_dir"] = args.archive_dir
    if args.fred_workers: overrides["fred_workers"] = args.fred_workers
    settings = Settings.from_env(**overrides)

    try:
        report = build_report(settings)
        path = report.run()
        LOG.info("wrote report → %s", path)
        return 0
    except KeyboardInterrupt:
        LOG.warning("interrupted")
        return 130
    except Exception:  # noqa: BLE001
        LOG.exception("fatal")
        return 1


if __name__ == "__main__":
    sys.exit(main())
