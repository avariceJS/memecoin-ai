"""Hand-calculated native fixtures for representation recurrence and support.

These declarations are independent of the not-yet-present series runtime. They
exercise only the accepted snapshot inspection and declared-use APIs; the
integrator can consume the literal occurrence tables in a separate test.
"""

import copy

from memecoin_experience import coordinate_samples
from memecoin_experience.representation_compatibility import describe_use
from memecoin_experience.representation_inspection import inspect_snapshot
from memecoin_experience.storage import build
from test_experience_coordinate_samples import _row, _schema


PIN_A = "a" * 64
PIN_B = "b" * 64
PROFILE = {
    "name": "synthetic-profile-v1",
    "source_pin": PIN_B,
    "continuous_source_pin": None,
    "stream": "synthetic-stream",
    "features": [{"name": "close", "unit": "usd"}],
    "availability": "point_in_time",
    "cutoff_ns": 100,
    "producer": {"implementation": "c" * 64},
}


def _use(schema, *, pin=PIN_A, cutoff=100, profile=PROFILE, dependency="receipts-v1"):
    return {
        "schema": copy.deepcopy(schema),
        "role": "train",
        "cutoff_ns": cutoff,
        "snapshot_pin": pin,
        "profile": copy.deepcopy(profile),
        "dependency_semantics": dependency,
    }


def _schema(*, features=None, availability="historical_replay", context=1):
    return coordinate_samples.schema(
        context=context,
        features=features or [
            {"name": "prior_count", "unit": "events", "modality": "process"},
            {"name": "prior_volume", "unit": "tokens", "modality": "process"},
        ],
        targets=[{
            "name": "next_slot_count",
            "unit": "events",
            "kind": "observed_process_count@1slots",
        }],
        availability=availability,
    )


def _representation_variant(schema, name):
    changed = copy.deepcopy(schema)
    changed["representation"]["name"] = name
    changed["representation"]["code_sha"] = ("f" if name == "variant-b" else "9") * 64
    return changed


# The expected maximal inclusive runs were written from these labels before any
# series implementation exists. Missing is a hard break; recurrence is by
# contract identity and must not carry state across that break.
OCCURRENCE_CASES = (
    {"labels": ("A", "B", "A"), "runs": ((0, 0, "A"), (1, 1, "B"), (2, 2, "A")), "recurs": (False, False, True)},
    {"labels": ("A", "A"), "runs": ((0, 1, "A"),), "recurs": (False,), "repeated_indices": ((0, 1),)},
    {"labels": ("A", None, "A"), "runs": ((0, 0, "A"), (2, 2, "A")), "recurs": (False, True)},
    {"labels": ("A", "order", "unit", "context", "availability", "A"),
     "runs": ((0, 0, "A"), (1, 1, "order"), (2, 2, "unit"), (3, 3, "context"),
              (4, 4, "availability"), (5, 5, "A")),
     "recurs": (False, False, False, False, False, True)},
)


def test_hand_written_recurrence_tables_and_native_use_identities():
    base = _schema()
    variant_b = _representation_variant(base, "variant-b")
    reversed_features = _schema(features=list(reversed(base["features"])))
    changed_unit = _schema(features=[
        dict(base["features"][0]),
        {**base["features"][1], "unit": "lamports"},
    ])
    changed_context = _schema(context=2)
    changed_availability = _schema(availability="point_in_time")

    declared = {
        "A": describe_use(_use(base)),
        "B": describe_use(_use(variant_b)),
        "order": describe_use(_use(reversed_features)),
        "unit": describe_use(_use(changed_unit)),
        "context": describe_use(_use(changed_context)),
        "availability": describe_use(_use(changed_availability)),
    }
    assert OCCURRENCE_CASES[0]["runs"] == ((0, 0, "A"), (1, 1, "B"), (2, 2, "A"))
    assert OCCURRENCE_CASES[1]["repeated_indices"] == ((0, 1),)
    assert OCCURRENCE_CASES[2]["runs"] == ((0, 0, "A"), (2, 2, "A"))
    assert declared["A"]["features"] == base["features"]
    assert declared["B"]["representation_pin"] != declared["A"]["representation_pin"]
    assert declared["order"]["features"] == list(reversed(base["features"]))
    assert declared["unit"]["features"][1]["unit"] == "lamports"
    assert declared["context"]["context"] == 2
    assert declared["availability"]["availability"] == "point_in_time"

    # Identical contract declarations retain different pin/cutoff provenance;
    # their equal contract is not independent evidence or equal support.
    repeat = describe_use(_use(base, pin=PIN_B, cutoff=101))
    assert repeat["schema_pin"] == declared["A"]["schema_pin"]
    assert repeat["use"]["snapshot_pin"] == PIN_B
    assert repeat["use"]["cutoff_ns"] == 101


def test_snapshot_support_oracle_keeps_missing_zero_and_status_denominators_separate(tmp_path):
    schema = _schema()
    rows = [
        _row(1, status="exact", value=0),
        _row(2, status="lower_bound", value=2),
        _row(3, status="masked"),
        _row(4, status="pending"),
    ]
    rows[0]["values"] = [[0.0, 2.0]]
    rows[1]["values"] = [[None, 0.0]]
    rows[2]["values"] = [[3.0, 4.0]]
    rows[3]["values"] = [[5.0, 6.0]]
    store = tmp_path / "store"
    receipt = build(
        store,
        rows,
        sources=[{"kind": "synthetic", "pin": "d" * 64}],
        cutoff=1000,
        schema=schema,
        role="train",
        chunk=4,
    )

    report = inspect_snapshot(store, receipt["snapshot"], expected_schema=schema, row_chunk=1)
    assert report["rows"] == 4
    assert report["feature_columns"] == [
        {"name": "prior_count", "denominator": 4, "observed": 3, "missing": 1, "zero": 1},
        {"name": "prior_volume", "denominator": 4, "observed": 4, "missing": 0, "zero": 1},
    ]
    assert report["target_columns"] == [{
        "name": "next_slot_count",
        "denominator": 4,
        "observed": 1,
        "missing": 3,
        "zero": 1,
        "status_counts": {"exact": 1, "lower_bound": 1, "masked": 1, "pending": 1},
    }]
    assert report["admission"]["training_support_verified"] is False


def test_declared_unknown_profile_is_not_promoted_to_authenticated_state(tmp_path):
    schema = _schema()
    store = tmp_path / "store"
    receipt = build(
        store,
        [dict(_row(1), values=[[1.0, 2.0]])],
        sources=[{"kind": "synthetic", "pin": "e" * 64}],
        cutoff=1000,
        schema=schema,
        role="train",
    )
    unknown = inspect_snapshot(store, receipt["snapshot"], expected_schema=schema)
    assert unknown["profile"] == {"descriptor": None, "status": "declared_unverified"}
    description = describe_use(_use(schema, profile=None))
    assert description["profile_status"] == "unknown_missing"
    assert description["verification_status"] == "declared_only"


def test_authenticated_profile_state_requires_native_source_bytes(tmp_path):
    # Reuse the repository's sealed synthetic source builder, then exercise the
    # public API directly. No profile state is inferred from schema stability.
    from test_experience_representation_sealed_review import _produce

    _, source_store, _, snapshot_store, snapshot_pin, schema = _produce(
        tmp_path, "candle-context-v1"
    )
    declared = inspect_snapshot(snapshot_store, snapshot_pin, expected_schema=schema)
    authenticated = inspect_snapshot(
        snapshot_store,
        snapshot_pin,
        expected_schema=schema,
        expected_profile="candle-context-v1",
        source_store=source_store,
        row_chunk=3,
    )
    assert declared["profile"]["status"] == "declared_unverified"
    assert authenticated["profile"]["status"] == "authenticated"
    assert authenticated["profile"]["descriptor"]["name"] == "candle-context-v1"
    assert authenticated["schema_pin"] == declared["schema_pin"]
