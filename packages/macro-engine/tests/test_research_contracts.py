from __future__ import annotations

from datetime import date

import pytest
from macro_engine.contracts import (
    AvailabilityMethod,
    AvailabilityPolicy,
    ResearchContext,
    ResearchDataset,
    ResearchObservation,
    ResearchResult,
    VintageMethod,
    VintagePolicy,
)
from macro_engine.data import ResearchDataSource, select_as_of_observations


def observation(
    *,
    obs_date: date = date(2020, 1, 1),
    vintage_date: date = date(2020, 1, 2),
    value: float = 1.0,
    available_date: date | None = date(2020, 1, 3),
    availability_method: AvailabilityMethod = AvailabilityMethod.PROVIDER_RELEASE,
) -> ResearchObservation:
    return ResearchObservation(
        series_id="fred.TEST",
        obs_date=obs_date,
        value=value,
        vintage_date=vintage_date,
        vintage_method=VintageMethod.PROVIDER_NATIVE,
        source_id="fred",
        unit="index",
        frequency="M",
        available_date=available_date,
        availability_method=availability_method,
    )


def test_as_of_selection_uses_latest_vintage_known_at_cutoff() -> None:
    rows = [
        observation(vintage_date=date(2020, 1, 2), value=10.0),
        observation(vintage_date=date(2020, 2, 2), value=11.0),
        observation(vintage_date=date(2020, 4, 2), value=12.0),
    ]

    selected = select_as_of_observations(
        rows,
        as_of=date(2020, 3, 1),
        sample_start=date(2019, 1, 1),
        sample_end=date(2020, 3, 1),
    )

    assert len(selected) == 1
    assert selected[0].value == 11.0
    assert selected[0].vintage_date == date(2020, 2, 2)


def test_first_release_policy_selects_earliest_eligible_vintage() -> None:
    rows = [
        observation(vintage_date=date(2020, 1, 2), value=10.0),
        observation(vintage_date=date(2020, 2, 2), value=11.0),
    ]

    selected = select_as_of_observations(
        rows,
        as_of=date(2020, 3, 1),
        sample_start=date(2019, 1, 1),
        sample_end=date(2020, 3, 1),
        vintage_policy=VintagePolicy.FIRST_RELEASE_ONLY,
    )

    assert len(selected) == 1
    assert selected[0].value == 10.0
    assert selected[0].vintage_date == date(2020, 1, 2)


def test_as_of_selection_excludes_future_observation_dates() -> None:
    rows = [
        observation(obs_date=date(2020, 3, 2), vintage_date=date(2020, 3, 3)),
    ]

    selected = select_as_of_observations(
        rows,
        as_of=date(2020, 3, 1),
        sample_start=date(2019, 1, 1),
        sample_end=date(2020, 3, 1),
    )

    assert selected == ()


def test_availability_date_is_independent_of_vintage_date() -> None:
    row = observation(
        vintage_date=date(2020, 2, 1),
        available_date=date(2020, 3, 5),
    )

    selected = select_as_of_observations(
        [row],
        as_of=date(2020, 3, 1),
        sample_start=date(2019, 1, 1),
        sample_end=date(2020, 3, 1),
    )

    assert selected == ()


def test_unknown_availability_requires_explicit_allow_policy() -> None:
    row = observation(
        available_date=None,
        availability_method=AvailabilityMethod.UNKNOWN,
    )
    args = {
        "as_of": date(2020, 3, 1),
        "sample_start": date(2019, 1, 1),
        "sample_end": date(2020, 3, 1),
    }

    assert select_as_of_observations([row], **args) == ()
    selected = select_as_of_observations(
        [row],
        **args,
        availability_policy=AvailabilityPolicy.ALLOW_UNKNOWN,
    )
    assert selected == (row,)
    assert selected[0].availability_method is AvailabilityMethod.UNKNOWN


def test_duplicate_same_vintage_fails_closed() -> None:
    row = observation()
    with pytest.raises(ValueError, match="ambiguous duplicate vintage"):
        select_as_of_observations(
            [row, row],
            as_of=date(2020, 3, 1),
            sample_start=date(2019, 1, 1),
            sample_end=date(2020, 3, 1),
        )


def test_observation_does_not_allow_fabricated_availability() -> None:
    with pytest.raises(ValueError, match="must not carry an inferred available_date"):
        observation(
            available_date=date(2020, 1, 3),
            availability_method=AvailabilityMethod.UNKNOWN,
        )


def test_dataset_rejects_future_vintage_and_duplicate_selected_values() -> None:
    row = observation()
    common = {
        "requested_series_ids": ("fred.TEST",),
        "as_of": date(2020, 3, 1),
        "sample_start": date(2019, 1, 1),
        "sample_end": date(2020, 3, 1),
        "manifest_id": "manifest:test",
        "vintage_policy": VintagePolicy.LATEST_KNOWN_AS_OF,
        "availability_policy": AvailabilityPolicy.REQUIRE_KNOWN,
    }

    with pytest.raises(ValueError, match="multiple selected vintages"):
        ResearchDataset(observations=(row, row), **common)

    future = observation(vintage_date=date(2020, 4, 2))
    with pytest.raises(ValueError, match="future vintage"):
        ResearchDataset(observations=(future,), **common)


def test_first_release_policy_rejects_first_observed_vintage_metadata() -> None:
    row = observation()
    row = ResearchObservation(
        series_id=row.series_id,
        obs_date=row.obs_date,
        value=row.value,
        vintage_date=row.vintage_date,
        vintage_method=VintageMethod.FIRST_OBSERVED,
        source_id=row.source_id,
        unit=row.unit,
        frequency=row.frequency,
        available_date=row.available_date,
        availability_method=row.availability_method,
    )

    with pytest.raises(ValueError, match="requires provider-native vintage evidence"):
        select_as_of_observations(
            [row],
            as_of=date(2020, 3, 1),
            sample_start=date(2019, 1, 1),
            sample_end=date(2020, 3, 1),
            vintage_policy=VintagePolicy.FIRST_RELEASE_ONLY,
        )


def test_dataset_rejects_known_availability_after_cutoff_even_when_unknowns_allowed() -> None:
    row = observation(available_date=date(2020, 3, 5))
    with pytest.raises(ValueError, match="not yet available"):
        ResearchDataset(
            observations=(row,),
            requested_series_ids=("fred.TEST",),
            as_of=date(2020, 3, 1),
            sample_start=date(2019, 1, 1),
            sample_end=date(2020, 3, 1),
            manifest_id="manifest:test",
            vintage_policy=VintagePolicy.LATEST_KNOWN_AS_OF,
            availability_policy=AvailabilityPolicy.ALLOW_UNKNOWN,
        )


def test_dataset_first_release_policy_requires_provider_native_vintage() -> None:
    row = observation()
    first_observed = ResearchObservation(
        series_id=row.series_id,
        obs_date=row.obs_date,
        value=row.value,
        vintage_date=row.vintage_date,
        vintage_method=VintageMethod.FIRST_OBSERVED,
        source_id=row.source_id,
        unit=row.unit,
        frequency=row.frequency,
        available_date=row.available_date,
        availability_method=row.availability_method,
    )

    with pytest.raises(ValueError, match="requires provider-native vintage evidence"):
        ResearchDataset(
            observations=(first_observed,),
            requested_series_ids=("fred.TEST",),
            as_of=date(2020, 3, 1),
            sample_start=date(2019, 1, 1),
            sample_end=date(2020, 3, 1),
            manifest_id="manifest:test",
            vintage_policy=VintagePolicy.FIRST_RELEASE_ONLY,
            availability_policy=AvailabilityPolicy.REQUIRE_KNOWN,
        )


def test_context_and_result_pin_methodology_and_dataset_manifest() -> None:
    context = ResearchContext(
        as_of=date(2020, 3, 1),
        sample_start=date(2019, 1, 1),
        sample_end=date(2020, 2, 29),
        dataset_manifest_id="manifest:abc123",
        methodology_version="0.1.0",
    )
    result = ResearchResult(
        research_id="gold-real-yield",
        methodology_version=context.methodology_version,
        as_of=context.as_of,
        sample_start=context.sample_start,
        sample_end=context.sample_end,
        observation_count=12,
        dataset_manifest_id=context.dataset_manifest_id,
        metrics={"mean_return": 0.01},
        limitations=("Exploratory sample",),
        provenance={"source": "synthetic"},
    )

    assert result.dataset_manifest_id == context.dataset_manifest_id
    assert result.methodology_version == context.methodology_version


def test_context_rejects_sample_end_after_as_of() -> None:
    with pytest.raises(ValueError, match="sample_end must not be after as_of"):
        ResearchContext(
            as_of=date(2020, 3, 1),
            sample_start=date(2019, 1, 1),
            sample_end=date(2020, 3, 2),
            dataset_manifest_id="manifest:test",
            methodology_version="0.1.0",
        )


def test_research_data_source_is_a_runtime_checkable_protocol() -> None:
    class InMemorySource:
        def load_series(self, series_ids, *, context):
            return ResearchDataset(
                observations=(),
                requested_series_ids=tuple(series_ids),
                as_of=context.as_of,
                sample_start=context.sample_start,
                sample_end=context.sample_end,
                manifest_id=context.dataset_manifest_id,
                vintage_policy=context.vintage_policy,
                availability_policy=context.availability_policy,
                missing_series_ids=tuple(series_ids),
            )

    assert isinstance(InMemorySource(), ResearchDataSource)
