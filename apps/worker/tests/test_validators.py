from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.core.errors import DataValidationError
from app.quality.validators import validate_rows
from app.sources.base import ParsedRow

TODAY = date(2026, 9, 20)


def _row(obs: date, vintage: date, value: str) -> ParsedRow:
    return ParsedRow(obs_date=obs, vintage_date=vintage, value=Decimal(value))


def test_accepts_a_normal_series() -> None:
    validate_rows("X", [_row(date(2024, 1, 1), date(2024, 2, 2), "1")], today=TODAY)


def test_rejects_empty() -> None:
    with pytest.raises(DataValidationError, match="no usable observations"):
        validate_rows("X", [], today=TODAY)


def test_rejects_future_observation() -> None:
    with pytest.raises(DataValidationError, match="obs_date"):
        validate_rows("X", [_row(date(2027, 1, 1), date(2024, 2, 2), "1")], today=TODAY)


def test_rejects_future_vintage() -> None:
    with pytest.raises(DataValidationError, match="vintage_date"):
        validate_rows("X", [_row(date(2024, 1, 1), date(2027, 1, 1), "1")], today=TODAY)


def test_rejects_conflicting_duplicates() -> None:
    rows = [
        _row(date(2024, 1, 1), date(2024, 2, 2), "1"),
        _row(date(2024, 1, 1), date(2024, 2, 2), "2"),
    ]
    with pytest.raises(DataValidationError, match="conflicting"):
        validate_rows("X", rows, today=TODAY)


def test_allows_identical_duplicates() -> None:
    row = _row(date(2024, 1, 1), date(2024, 2, 2), "1")
    validate_rows("X", [row, row], today=TODAY)
