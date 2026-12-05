"""Immutable contracts for reproducible, point-in-time macro research.

A provider vintage date is not an availability date. The two fields are kept
separate deliberately: adapters must not infer publication availability from
an observation date or silently treat a revision timestamp as a release time.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from math import isfinite
from typing import Any


class VintageMethod(StrEnum):
    """How the source's historical version was established."""

    PROVIDER_NATIVE = "provider_native"
    FIRST_OBSERVED = "first_observed"
    UNKNOWN = "unknown"


class AvailabilityMethod(StrEnum):
    """Evidence used to establish when a value became knowable."""

    PROVIDER_RELEASE = "provider_release"
    INDEPENDENTLY_VERIFIED = "independently_verified"
    FIRST_OBSERVED = "first_observed"
    UNKNOWN = "unknown"


class VintagePolicy(StrEnum):
    """Rule for choosing a version of each observation."""

    LATEST_KNOWN_AS_OF = "latest_known_as_of"
    FIRST_RELEASE_ONLY = "first_release_only"


class AvailabilityPolicy(StrEnum):
    """How research handles values whose availability is not established."""

    REQUIRE_KNOWN = "require_known"
    ALLOW_UNKNOWN = "allow_unknown"


@dataclass(frozen=True, slots=True)
class ResearchObservation:
    """One value for one series and observation date, with explicit lineage."""

    series_id: str
    obs_date: date
    value: float
    vintage_date: date
    vintage_method: VintageMethod
    source_id: str
    unit: str
    frequency: str
    available_date: date | None = None
    availability_method: AvailabilityMethod = AvailabilityMethod.UNKNOWN
    quality_status: str = "valid"
    provenance_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("series_id", "source_id", "frequency", "quality_status"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")
        if isinstance(self.value, bool) or not isfinite(float(self.value)):
            raise ValueError("value must be a finite numeric value")
        if self.vintage_date is None:
            raise ValueError("vintage_date is required even when vintage_method is unknown")
        if self.availability_method is AvailabilityMethod.UNKNOWN:
            if self.available_date is not None:
                raise ValueError("unknown availability must not carry an inferred available_date")
        elif self.available_date is None:
            raise ValueError("known availability method requires available_date")


@dataclass(frozen=True, slots=True)
class ResearchContext:
    """Frozen research cutoffs and methodology identifiers for one run."""

    as_of: date
    sample_start: date
    sample_end: date
    dataset_manifest_id: str
    methodology_version: str
    vintage_policy: VintagePolicy = VintagePolicy.LATEST_KNOWN_AS_OF
    availability_policy: AvailabilityPolicy = AvailabilityPolicy.REQUIRE_KNOWN
    frequency: str | None = None
    timezone: str = "UTC"

    def __post_init__(self) -> None:
        if self.sample_start > self.sample_end:
            raise ValueError("sample_start must not be after sample_end")
        if self.sample_end > self.as_of:
            raise ValueError("sample_end must not be after as_of")
        if not self.dataset_manifest_id.strip():
            raise ValueError("dataset_manifest_id must be non-empty")
        if not self.methodology_version.strip():
            raise ValueError("methodology_version must be non-empty")
        if not self.timezone.strip():
            raise ValueError("timezone must be non-empty")


@dataclass(frozen=True, slots=True)
class ResearchDataset:
    """A selected, point-in-time dataset returned by a ResearchDataSource.

    This is a cross-section, not a vintage archive: at most one eligible
    version may exist for each (series_id, obs_date). Missing series remain
    explicit in missing_series_ids rather than being filled or fabricated.
    """

    observations: tuple[ResearchObservation, ...]
    requested_series_ids: tuple[str, ...]
    as_of: date
    sample_start: date
    sample_end: date
    manifest_id: str
    vintage_policy: VintagePolicy
    availability_policy: AvailabilityPolicy
    missing_series_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.sample_start > self.sample_end or self.sample_end > self.as_of:
            raise ValueError("dataset date range must satisfy sample_start <= sample_end <= as_of")
        if not self.manifest_id.strip():
            raise ValueError("manifest_id must be non-empty")
        requested = set(self.requested_series_ids)
        if len(requested) != len(self.requested_series_ids):
            raise ValueError("requested_series_ids must not contain duplicates")
        if not set(self.missing_series_ids).issubset(requested):
            raise ValueError("missing_series_ids must be a subset of requested_series_ids")

        observed_series: set[str] = set()
        seen: set[tuple[str, date]] = set()
        for observation in self.observations:
            observed_series.add(observation.series_id)
            if observation.series_id not in requested:
                raise ValueError(f"unexpected series in dataset: {observation.series_id}")
            if not self.sample_start <= observation.obs_date <= self.sample_end:
                raise ValueError("observation date is outside the requested sample")
            if observation.obs_date > self.as_of:
                raise ValueError("future observation date is not eligible at this as_of")
            if observation.vintage_date > self.as_of:
                raise ValueError("future vintage is not eligible at this as_of")
            if (
                self.vintage_policy is VintagePolicy.FIRST_RELEASE_ONLY
                and observation.vintage_method is not VintageMethod.PROVIDER_NATIVE
            ):
                raise ValueError("FIRST_RELEASE_ONLY requires provider-native vintage evidence")
            if observation.available_date is not None and observation.available_date > self.as_of:
                raise ValueError("observation was not yet available at this as_of")
            if (
                self.availability_policy is AvailabilityPolicy.REQUIRE_KNOWN
                and observation.available_date is None
            ):
                raise ValueError("availability policy requires a known available_date")
            key = (observation.series_id, observation.obs_date)
            if key in seen:
                raise ValueError(f"multiple selected vintages for {key!r}")
            seen.add(key)
        if observed_series.intersection(self.missing_series_ids):
            raise ValueError("a series cannot be both present and listed as missing")


@dataclass(frozen=True, slots=True)
class ResearchResult:
    """Common result envelope; module-specific values live in metrics/diagnostics."""

    research_id: str
    methodology_version: str
    as_of: date
    sample_start: date
    sample_end: date
    observation_count: int
    dataset_manifest_id: str
    metrics: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: Mapping[str, Any] = field(default_factory=dict)
    limitations: tuple[str, ...] = ()
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("research_id", "methodology_version", "dataset_manifest_id"):
            if not getattr(self, name).strip():
                raise ValueError(f"{name} must be non-empty")
        if self.sample_start > self.sample_end or self.sample_end > self.as_of:
            raise ValueError("result date range must satisfy sample_start <= sample_end <= as_of")
        if self.observation_count < 0:
            raise ValueError("observation_count must be non-negative")
