"""Pure point-in-time vintage selection helpers for data-source adapters."""

from __future__ import annotations

from collections.abc import Iterable

from macro_engine.contracts import (
    AvailabilityPolicy,
    ResearchObservation,
    VintageMethod,
    VintagePolicy,
)


def select_as_of_observations(
    observations: Iterable[ResearchObservation],
    *,
    as_of,
    sample_start,
    sample_end,
    availability_policy: AvailabilityPolicy = AvailabilityPolicy.REQUIRE_KNOWN,
    vintage_policy: VintagePolicy = VintagePolicy.LATEST_KNOWN_AS_OF,
) -> tuple[ResearchObservation, ...]:
    """Select the latest eligible vintage for each series/observation date.

    Selection is deterministic. Ambiguous duplicate rows with the same
    series, observation date and vintage date fail closed rather than choosing
    an arbitrary value. Unknown availability is only admitted when the caller
    explicitly chooses ALLOW_UNKNOWN; it remains marked unknown in the result.
    """
    if sample_start > sample_end or sample_end > as_of:
        raise ValueError("date range must satisfy sample_start <= sample_end <= as_of")
    if not isinstance(availability_policy, AvailabilityPolicy):
        raise ValueError("availability_policy must be an AvailabilityPolicy")
    if not isinstance(vintage_policy, VintagePolicy):
        raise ValueError("vintage_policy must be a VintagePolicy")

    selected: dict[tuple[str, object], ResearchObservation] = {}
    seen_vintages: set[tuple[str, object, object]] = set()

    for observation in observations:
        if observation.obs_date > as_of:
            continue
        if not sample_start <= observation.obs_date <= sample_end:
            continue
        if observation.vintage_date > as_of:
            continue
        if (
            vintage_policy is VintagePolicy.FIRST_RELEASE_ONLY
            and observation.vintage_method is not VintageMethod.PROVIDER_NATIVE
        ):
            raise ValueError("FIRST_RELEASE_ONLY requires provider-native vintage evidence")
        if availability_policy is AvailabilityPolicy.REQUIRE_KNOWN:
            if observation.available_date is None or observation.available_date > as_of:
                continue

        vintage_key = (
            observation.series_id,
            observation.obs_date,
            observation.vintage_date,
        )
        if vintage_key in seen_vintages:
            raise ValueError(f"ambiguous duplicate vintage: {vintage_key!r}")
        seen_vintages.add(vintage_key)

        key = (observation.series_id, observation.obs_date)
        previous = selected.get(key)
        if previous is None:
            selected[key] = observation
        elif vintage_policy is VintagePolicy.LATEST_KNOWN_AS_OF:
            if observation.vintage_date > previous.vintage_date:
                selected[key] = observation
        elif observation.vintage_date < previous.vintage_date:
            selected[key] = observation

    return tuple(selected[key] for key in sorted(selected, key=lambda item: (item[0], item[1])))
