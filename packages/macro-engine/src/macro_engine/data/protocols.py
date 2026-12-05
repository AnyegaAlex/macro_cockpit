"""Provider- and storage-neutral read-only research data interfaces."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from macro_engine.contracts import ResearchContext, ResearchDataset


@runtime_checkable
class ResearchDataSource(Protocol):
    """Load a reproducible dataset without exposing a storage implementation.

    Implementations must:
    - exclude observations after context.as_of and outside the sample window;
    - select no vintage later than context.as_of;
    - return at most one selected vintage per series/observation date;
    - preserve source, vintage and availability provenance;
    - preserve missing values as missing (no implicit forward fill);
    - return a manifest identifier that pins the exact input snapshot.

    The interface is intentionally read-only. Database adapters belong outside
    the pure research calculation package; this protocol performs no writes.
    """

    def load_series(
        self,
        series_ids: Sequence[str],
        *,
        context: ResearchContext,
    ) -> ResearchDataset:
        """Return the eligible, selected observations for the requested series."""
        ...
