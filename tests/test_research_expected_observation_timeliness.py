from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from memecoin_experience.expected_observation_timeliness import analyze


def test_expected_slot_deadline_counts_and_deterministic_hash() -> None:
    payload = {
        "intervals": [{"id": "i", "stream": "s", "start_ns": 0, "end_ns": 20,
                       "slot_width_ns": 2, "deadline_ns": 10}],
        "observations": [
            {"id": "timely", "stream": "s", "event_ns": 0, "available_ns": 10, "receipt_ns": 10},
            {"id": "late_availability", "stream": "s", "event_ns": 4, "available_ns": 11, "receipt_ns": 12},
            {"id": "late_receipt", "stream": "s", "event_ns": 6, "available_ns": 9, "receipt_ns": 11},
            {"id": "both_late", "stream": "s", "event_ns": 8, "available_ns": 11, "receipt_ns": 12},
            {"id": "missing", "stream": "s", "event_ns": 10, "available_ns": None, "receipt_ns": 8},
            {"id": "dup1", "stream": "s", "event_ns": 12, "available_ns": 8, "receipt_ns": 9},
            {"id": "dup2", "stream": "s", "event_ns": 13, "available_ns": 8, "receipt_ns": 9},
            {"id": "timely2", "stream": "s", "event_ns": 18, "available_ns": 7, "receipt_ns": 8},
            {"id": "outside", "stream": "s", "event_ns": 20, "available_ns": 8, "receipt_ns": 8},
            {"id": "no_event", "stream": "s", "event_ns": None, "available_ns": 8, "receipt_ns": 8},
        ],
    }
    result = analyze(payload)
    summary = result["summary"]
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    assert result["schema"] == "brain-research-diagnostic.v1"
    assert result["kind"] == "expected_observation_timeliness"
    assert result["input_sha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert result == analyze(payload)
    assert summary["expected_slot_count"] == 10
    assert summary["usable_slot_count"] == 1
    assert summary["usable_fraction"] == 0.1
    assert summary["absent_slot_count"] == 3
    assert summary["duplicate_slot_count"] == 1
    assert summary["duplicate_observation_count"] == 1
    assert summary["unclassifiable_observation_count"] == 2
    assert summary["missing_timestamp_observation_count"] == 2
    assert summary["missing_available_ns_count"] == 1
    assert summary["late_availability_count"] == 2
    assert summary["late_receipt_count"] == 3
    assert summary["invalid_timestamp_order_observation_count"] == 4
    assert [item["reason"] for item in result["details"]["unclassifiable_observations"]] == [
        "missing_event_ns", "outside_declared_intervals"
    ]


def test_zero_expected_support_has_null_fraction() -> None:
    result = analyze({"intervals": [], "observations": []})
    assert result["summary"]["expected_slot_count"] == 0
    assert result["summary"]["usable_fraction"] is None


def test_cutoff_equality_impossible_order_absence_and_touching_intervals() -> None:
    payload = {
        "intervals": [
            {"id": "first", "stream": "s", "start_ns": 0, "end_ns": 4,
             "slot_width_ns": 2, "deadline_ns": 5},
            {"id": "touching", "stream": "s", "start_ns": 4, "end_ns": 8,
             "slot_width_ns": 2, "deadline_ns": 5},
        ],
        "observations": [
            {"id": "at_cutoff", "stream": "s", "event_ns": 0, "available_ns": 5, "receipt_ns": 5},
            {"id": "impossible", "stream": "s", "event_ns": 2, "available_ns": 1, "receipt_ns": 2},
            {"id": "at_touch", "stream": "s", "event_ns": 4, "available_ns": 4, "receipt_ns": 4},
        ],
    }
    result = analyze(payload)
    summary = result["summary"]
    assert {key: summary[key] for key in (
        "expected_slot_count", "usable_slot_count", "absent_slot_count",
        "duplicate_slot_count", "duplicate_observation_count",
        "unclassifiable_observation_count", "missing_timestamp_observation_count",
        "late_availability_count", "late_receipt_count",
        "invalid_timestamp_order_observation_count",
    )} == {
        "expected_slot_count": 4, "usable_slot_count": 2, "absent_slot_count": 1,
        "duplicate_slot_count": 0, "duplicate_observation_count": 0,
        "unclassifiable_observation_count": 0, "missing_timestamp_observation_count": 0,
        "late_availability_count": 0, "late_receipt_count": 0,
        "invalid_timestamp_order_observation_count": 1,
    }  # exact-deadline receipt counts as timely
    assert [row["id"] for row in result["details"]["intervals"]] == ["first", "touching"]
    assert [row["absent_slot_count"] for row in result["details"]["intervals"]] == [0, 1]


def test_empty_eligible_population_and_unclassifiable_diagnostics_are_order_independent() -> None:
    empty = analyze({"intervals": [], "observations": [
        {"id": "outside", "stream": "s", "event_ns": 1, "available_ns": 1, "receipt_ns": 1},
    ]})
    assert empty["summary"]["expected_slot_count"] == 0
    assert empty["summary"]["usable_fraction"] is None
    assert empty["summary"]["unclassifiable_observation_count"] == 1

    interval = {"id": "i", "stream": "s", "start_ns": 0, "end_ns": 2,
                "slot_width_ns": 1, "deadline_ns": 2}
    outside = {"id": "z", "stream": "s", "event_ns": 5, "available_ns": 5, "receipt_ns": 5}
    no_event = {"id": "a", "stream": "s", "event_ns": None, "available_ns": None, "receipt_ns": None}
    forward = analyze({"intervals": [interval], "observations": [outside, no_event]})
    reverse = analyze({"intervals": [interval], "observations": [no_event, outside]})
    assert forward["input_sha256"] != reverse["input_sha256"]
    assert {key: value for key, value in forward.items() if key != "input_sha256"} == {
        key: value for key, value in reverse.items() if key != "input_sha256"
    }
    assert [row["id"] for row in forward["details"]["unclassifiable_observations"]] == ["a", "z"]


@pytest.mark.parametrize("payload", [
    {"intervals": [{"id": "i", "stream": "s", "start_ns": True, "end_ns": 2,
                    "slot_width_ns": 1, "deadline_ns": 2}], "observations": []},
    {"intervals": [{"id": "i", "stream": "s", "start_ns": 0, "end_ns": 2,
                    "slot_width_ns": 1, "deadline_ns": 2}],
     "observations": [{"id": "o", "stream": "s", "event_ns": 0,
                       "available_ns": float("nan"), "receipt_ns": 1}]},
    {"intervals": [], "observations": [
        {"id": "o", "stream": "s", "event_ns": 0, "available_ns": None, "receipt_ns": None},
        {"id": "o", "stream": "s", "event_ns": 0, "available_ns": None, "receipt_ns": None},
    ]},
])
def test_rejects_malformed_nonfinite_boolean_and_duplicate_identities(payload: dict) -> None:
    with pytest.raises(ValueError):
        analyze(payload)


def test_cli_json_success_and_duplicate_key_failure() -> None:
    payload = {"intervals": [], "observations": []}
    completed = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.expected_observation_timeliness"],
        input=json.dumps(payload), text=True, capture_output=True, check=True,
    )
    assert json.loads(completed.stdout) == analyze(payload)
    invalid = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.expected_observation_timeliness"],
        input='{"intervals":[],"intervals":[],"observations":[]}', text=True, capture_output=True,
    )
    assert invalid.returncode == 2
