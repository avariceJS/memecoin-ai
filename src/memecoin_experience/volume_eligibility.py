"""Read-only prior-volume eligibility summary over authenticated candle observations."""

import math
from collections import Counter

from . import observations, sparse

_STREAM = "qualified_price_bar"
_PROFILE = "candle-volume-context-v1"


def _count(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"volume_eligibility_{name}")
    return int(value)


def _fraction(eligible, observed):
    return eligible / observed if observed else None


def _validate_context_state(values, indices, *, error_prefix="volume_eligibility"):
    """Validate producer-defined shared candle context state on one qualified row."""
    context = _count(values[indices["context_count"]], "context_count")
    contiguous = values[indices["context_contiguous"]]
    max_gap = values[indices["context_max_gap_s"]]
    span = values[indices["context_span_s"]]
    if not 1 <= context <= 12:
        raise ValueError(f"{error_prefix}_count_consistency")
    if context == 1:
        if type(span) is not int or span != 0 or max_gap is not None or contiguous is not None:
            raise ValueError(f"{error_prefix}_singleton_context")
    else:
        if (
            type(span) is not int
            or span <= 0
            or span > 3600
            or type(max_gap) is not int
            or max_gap <= 0
            or max_gap < 300
            or span < 300 * (context - 1)
            or span % 300 != 0
            or max_gap % 300 != 0
            or max_gap > span
            or span < max_gap + 300 * (context - 2)
            or span > max_gap * (context - 1)
            or type(contiguous) not in (int, float)
            or contiguous not in (0, 1)
        ):
            raise ValueError(f"{error_prefix}_gap_consistency")
        if contiguous == 1 and (max_gap != 300 or span != 300 * (context - 1)):
            raise ValueError(f"{error_prefix}_contiguity_consistency")
        if contiguous == 0 and max_gap == 300:
            raise ValueError(f"{error_prefix}_contiguity_consistency")

    # Older direct callers pass the volume-only feature subset. Sealed candle
    # profiles always contain the full shared context fields.
    if "context_ready" not in indices:
        return context, contiguous
    ready = values[indices["context_ready"]]
    if type(ready) not in (int, float) or ready not in (0, 1):
        raise ValueError(f"{error_prefix}_readiness_domain")
    expected_ready = int(context == 12 and contiguous == 1)
    if ready != expected_ready:
        raise ValueError(f"{error_prefix}_readiness_consistency")

    position = values[indices["recent_close_position"]]
    zero_range = values[indices["context_zero_range"]]
    if context == 1:
        if position is not None or zero_range is not None:
            raise ValueError(f"{error_prefix}_singleton_context")
    else:
        if type(zero_range) not in (int, float) or zero_range not in (0, 1):
            raise ValueError(f"{error_prefix}_zero_range_domain")
        if zero_range == 1:
            if position is not None:
                raise ValueError(f"{error_prefix}_position_missingness")
        elif (
            type(position) not in (int, float)
            or not math.isfinite(position)
            or not 0 <= position <= 1
        ):
            raise ValueError(f"{error_prefix}_position_domain")
    return context, contiguous


def _counts(counter):
    observed = counter["eligible"] + counter["insufficient_prior"] + counter["gapped_history"]
    return {
        "observed": observed,
        "eligible": counter["eligible"],
        "insufficient_prior": counter["insufficient_prior"],
        "gapped_history": counter["gapped_history"],
        "eligibility_fraction": _fraction(counter["eligible"], observed),
    }


def _validate_row(row, indices):
    values = row["values"]
    prior = _count(values[indices["prior_volume_count"]], "prior_count")
    context, contiguous = _validate_context_state(values, indices)
    delta = values[indices["volume_log1p_delta"]]

    if prior != context - 1:
        raise ValueError("volume_eligibility_count_consistency")

    eligible = prior >= 2 and contiguous == 1
    expected_delta = eligible
    if (delta is None) == expected_delta:
        raise ValueError("volume_eligibility_delta_missingness")
    return "eligible" if eligible else "insufficient_prior" if prior < 2 else "gapped_history"


def validate_source_rows(source):
    """Reject contradictory volume states anywhere in an authenticated source."""
    stream = source.schema["streams"][_STREAM]
    names = [feature["name"] for feature in stream["features"]]
    indices = {name: names.index(name) for name in (
        "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
        "prior_volume_count", "volume_log1p_delta",
    )}
    indices.update({name: names.index(name) for name in (
        "context_ready", "recent_close_position", "context_zero_range",
    )})
    for row in source.rows():
        if row["kind"] == "event" and row["stream"] == _STREAM:
            _validate_row(row, indices)


def validate_context_source_rows(source):
    """Validate shared context state for every qualified row in either context profile."""
    stream = source.schema["streams"][_STREAM]
    names = [feature["name"] for feature in stream["features"]]
    indices = {name: names.index(name) for name in (
        "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
        "context_ready", "recent_close_position", "context_zero_range",
    )}
    for row in source.rows():
        if row["kind"] == "event" and row["stream"] == _STREAM:
            _validate_context_state(row["values"], indices)


def inspect(store, pin, *, role="train"):
    """Summarize prior-volume eligibility from a sealed, authenticated Source."""
    source = observations.Source(store, pin, role=role)
    descriptor = sparse._observation_profile(
        source, _PROFILE, {"stream": _STREAM, "relative_features": []}
    )
    # Validate the complete source before deriving any summary counters.
    validate_source_rows(source)
    names = [feature["name"] for feature in descriptor["features"]]
    indices = {name: names.index(name) for name in (
        "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
        "prior_volume_count", "volume_log1p_delta",
    )}
    total = Counter()
    entities = {}
    for row in source.rows():
        if row["kind"] != "event" or row["stream"] != _STREAM:
            continue
        category = _validate_row(row, indices)
        total[category] += 1
        entities.setdefault(row["entity"], Counter())[category] += 1
    return {
        "schema": "candle-volume-eligibility-v1",
        "source_pin": descriptor["source_pin"],
        "continuous_source_pin": descriptor["continuous_source_pin"],
        "profile": {"name": _PROFILE, "version": 1},
        "limitation": "historical_replay",
        "denominator": _STREAM,
        "global": _counts(total),
        "entities": {entity: _counts(entities[entity]) for entity in sorted(entities)},
    }
