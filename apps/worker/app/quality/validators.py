"""Structural validation shared by all source adapters."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal

from app.core.errors import DataValidationError
from app.sources.base import ParsedRow

MAX_FUTURE_DAYS = 7


def validate_rows(
    source_code: str,
    rows: Sequence[ParsedRow],
    *,
    today: date,
    allow_empty: bool = False,
) -> None:
    """Raise DataValidationError when rows violate a storage rule.

    Rules:
      - at least one row unless the source explicitly validated an empty response
      - obs_date and vintage_date are not more than MAX_FUTURE_DAYS in the future
      - a (obs_date, vintage_date) pair never appears twice with different values
    """
    if not rows and not allow_empty:
        raise DataValidationError(f"{source_code}: source returned no usable observations")

    limit = today + timedelta(days=MAX_FUTURE_DAYS)
    seen: dict[tuple[date, date], Decimal] = {}
    for row in rows:
        if row.obs_date > limit:
            raise DataValidationError(f"{source_code}: obs_date {row.obs_date} is in the future")
        if row.vintage_date > limit:
            raise DataValidationError(
                f"{source_code}: vintage_date {row.vintage_date} is in the future"
            )
        key = (row.obs_date, row.vintage_date)
        previous = seen.get(key)
        if previous is not None and previous != row.value:
            raise DataValidationError(
                f"{source_code}: conflicting values for obs_date={row.obs_date} "
                f"vintage_date={row.vintage_date}: {previous} vs {row.value}"
            )
        seen[key] = row.value
