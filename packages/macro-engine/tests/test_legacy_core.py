from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest
from macro_engine.legacy_dashboard import (
    FRED_SERIES,
    ComponentSpec,
    CompositeSpec,
    Condition,
    Observation,
    Rule,
    Series,
    Tier,
    _parse_args,
    apply_transform,
    build_composite_panel,
    classify_regime,
    compute_risk_on_score,
    evaluate_rules,
)


def _daily_series(series_id: str, values: list[float], end: datetime) -> Series:
    start = end - timedelta(days=len(values) - 1)
    observations = [Observation(start + timedelta(days=i), value) for i, value in enumerate(values)]
    return Series(
        id=series_id,
        label=series_id,
        frequency="D",
        unit="",
        source="test",
        values=observations,
    )


def test_unknown_transform_fails_explicitly() -> None:
    with pytest.raises(ValueError, match="unknown transform"):
        apply_transform(pd.Series([1.0, 2.0, 3.0]), "D", "yoyy")


def test_totresns_is_declared_monthly() -> None:
    spec = next(spec for spec in FRED_SERIES if spec.series_id == "TOTRESNS")
    assert spec.frequency == "M"


def test_missing_growth_or_inflation_does_not_create_a_regime() -> None:
    liquidity_only = SimpleNamespace(
        name="LIQUIDITY",
        value=0.5,
        is_valid=True,
        parts=[],
    )
    assert classify_regime([liquidity_only], {}) is None


def test_stronger_yen_is_directionally_risk_off() -> None:
    as_of = datetime(2026, 12, 3, tzinfo=UTC)
    # USDJPY falls over time as the yen strengthens. Its directional
    # contribution should therefore be negative (risk-off).
    usd_jpy = _daily_series(
        "DEXJPUS",
        [160.0 - i * 0.01 for i in range(1400)],
        as_of,
    )
    score = compute_risk_on_score({"DEXJPUS": usd_jpy})
    assert score < 0


def test_stale_observations_cannot_fire_live_alerts() -> None:
    as_of = datetime(2026, 12, 3, tzinfo=UTC)
    stale = _daily_series(
        "VIXCLS",
        [30.0],
        as_of - timedelta(days=60),
    )
    rule = Rule(
        id="stale-vol",
        tier=Tier.WARN,
        title="VOLATILITY SPIKE",
        description="Test stale suppression",
        conditions=(Condition("VIXCLS", "level", ">", 20.0),),
    )

    assert evaluate_rules([rule], {"VIXCLS": stale}, as_of=as_of) == []


def test_fresh_observations_can_fire_alerts() -> None:
    as_of = datetime(2026, 12, 3, tzinfo=UTC)
    fresh = _daily_series(
        "VIXCLS",
        [30.0],
        as_of - timedelta(days=2),
    )
    rule = Rule(
        id="fresh-vol",
        tier=Tier.WARN,
        title="VOLATILITY SPIKE",
        description="Test fresh observation",
        conditions=(Condition("VIXCLS", "level", ">", 20.0),),
    )

    alerts = evaluate_rules([rule], {"VIXCLS": fresh}, as_of=as_of)
    assert len(alerts) == 1
    assert alerts[0].fired == list(rule.conditions)


def test_legacy_cli_keeps_imf_disabled_unless_explicitly_enabled() -> None:
    assert _parse_args([]).enable_imf is False
    assert _parse_args(["--enable-imf"]).enable_imf is True
    assert _parse_args(["--no-imf"]).enable_imf is False

    with pytest.raises(SystemExit):
        _parse_args(["--enable-imf", "--no-imf"])


def test_composite_panel_handles_timezone_aware_database_observations() -> None:
    start = datetime(2018, 1, 31, tzinfo=UTC)
    observations = [
        Observation(start + timedelta(days=30 * index), 100.0 + index) for index in range(108)
    ]
    series = Series(
        id="TEST_SERIES",
        label="Test series",
        frequency="M",
        unit="index",
        source="test",
        values=observations,
    )
    spec = CompositeSpec(
        name="TEST",
        components=(ComponentSpec("TEST_SERIES", transform="level"),),
    )

    panel = build_composite_panel(
        spec,
        {"TEST_SERIES": series},
        cutoff=pd.Timestamp("2026-12-03"),
        start_date=pd.Timestamp("1990-01-01"),
    )

    assert panel is not None
    assert not panel.frame.empty
    assert panel.frame.index.tz is not None
