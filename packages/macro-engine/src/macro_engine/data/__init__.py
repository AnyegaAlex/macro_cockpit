"""Read-only research data access contracts and PIT selection helpers."""

from .protocols import ResearchDataSource
from .selection import select_as_of_observations

__all__ = ["ResearchDataSource", "select_as_of_observations"]
