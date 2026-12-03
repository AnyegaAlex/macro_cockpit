from __future__ import annotations

import pytest

from app.main import build_parser


def test_sync_fred_accepts_repeated_series() -> None:
    args = build_parser().parse_args(["sync-fred", "--series", "DGS10", "--series", "fred.PAYEMS"])
    assert args.command == "sync-fred"
    assert args.series == ["DGS10", "fred.PAYEMS"]


def test_build_site_accepts_historical_as_of_date() -> None:
    args = build_parser().parse_args(["build-site", "--as-of", "2020-03-31"])
    assert args.command == "build-site"
    assert args.as_of.isoformat() == "2020-03-31"


def test_build_site_rejects_invalid_as_of_date() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["build-site", "--as-of", "not-a-date"])


def test_cost_check_command() -> None:
    assert build_parser().parse_args(["cost-check"]).command == "cost-check"


def test_command_is_required() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([])
