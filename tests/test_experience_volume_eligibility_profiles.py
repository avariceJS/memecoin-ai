"""Persisted profile and interval-boundary checks for volume eligibility."""

import pytest

from memecoin_experience.observations import Source
from memecoin_experience.volume_eligibility import inspect, validate_context_source_rows
from test_experience_candle_volume_context import _bars, _events, _volume_source


CONTEXT_FEATURES = [
    ("prior_close_log_return", "log_ratio"),
    ("recent_close_position", "fraction_of_observed_range"),
    ("context_count", "observed_bar_count"),
    ("context_span_s", "seconds"),
    ("context_max_gap_s", "seconds"),
    ("context_contiguous", "indicator"),
    ("context_ready", "indicator"),
    ("context_zero_range", "indicator"),
]
VOLUME_FEATURES = [
    ("prior_volume_count", "observed_bar_count"),
    ("volume_log1p_delta", "log1p_USD_difference"),
]


@pytest.mark.parametrize(
    ("profile", "volume_features"),
    [
        ("candle-context-v1", []),
        ("candle-volume-context-v1", VOLUME_FEATURES),
    ],
)
def test_persisted_context_profiles_reset_at_touching_windows_and_validate_singletons(
    tmp_path, profile, volume_features
):
    pool = "J" * 32
    # The first interval has three contiguous zero-volume bars; the touching
    # second interval begins a fresh singleton context.
    bars = _bars([300000, 300300, 300600, 300900], [0.0, 0.0, 0.0, 0.0])
    _, store, pin = _volume_source(
        tmp_path,
        [dict(pool=pool, bars=bars)],
        profile=profile,
        intervals={pool: [[300000, 300900], [300900, 301200]]},
        end_s=301200,
    )
    source = Source(store, pin, role="train")
    validate_context_source_rows(source)
    features = source.schema["streams"]["qualified_price_bar"]["features"]
    names_units = [(item["name"], item["unit"]) for item in features]
    assert names_units[-len(CONTEXT_FEATURES + volume_features) :] == (
        CONTEXT_FEATURES + volume_features
    )
    entity = "solana/pool/" + pool
    rows = _events(store, pin)
    # Context count is feature 13; volume count/delta are only in the v1 volume profile.
    names = [item["name"] for item in features]
    context_count = names.index("context_count")
    assert [rows[(entity, t)]["values"][context_count] for t in (300000, 300300, 300600, 300900)] == [1, 2, 3, 1]

    if profile == "candle-volume-context-v1":
        result = inspect(store, pin)
        assert result["global"] == {
            "observed": 4,
            "eligible": 1,
            "insufficient_prior": 3,
            "gapped_history": 0,
            "eligibility_fraction": 0.25,
        }
        volume_count = names.index("prior_volume_count")
        delta = names.index("volume_log1p_delta")
        assert [rows[(entity, t)]["values"][volume_count] for t in (300000, 300300, 300600, 300900)] == [0, 1, 2, 0]
        # A finite 0.0 is an observed eligible delta. Missing is a distinct
        # value used while the two-prior eligibility requirement is unmet.
        assert rows[(entity, 300600)]["values"][delta] == 0.0
        assert rows[(entity, 300000)]["values"][delta] is None
    else:
        with pytest.raises(ValueError, match="observation_profile"):
            inspect(store, pin)
