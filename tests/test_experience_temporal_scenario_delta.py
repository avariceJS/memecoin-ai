"""Focused strict paired-report checks using sealed synthetic snapshots."""

from __future__ import annotations

import copy
import shutil

import pytest

from memecoin_experience.temporal_scenario_delta import analyze_artifacts
from temporal_snapshot_challenge_fixture import build_challenge


def _payload(request, before=None, after=None):
    review = request["review"]
    return {"snapshot_ref": request["snapshot_ref"], "scenarios": [
        {"name": "declared-before", "review": before or copy.deepcopy(review), "embargo": 0},
        {"name": "declared-after", "review": after or copy.deepcopy(review), "embargo": 0},
    ]}


def test_strict_comparison_retains_native_reports_and_exact_conflict_pairs(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    report = analyze_artifacts(_payload(request))
    assert report["schema"] == "brain-snapshot-temporal-scenario-delta.v1"
    assert report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert len(report["scenarios"]) == 2
    assert all(s["report"]["schema"] == "brain-snapshot-temporal-review.v1" for s in report["scenarios"])
    assert report["common_snapshot"]["row_ids"] == sorted(request["review"]["snapshot"]["row_ids"])
    pairs = report["conflict_changes"]["row_pairs"]
    assert pairs["added"] == [] and pairs["removed"] == []
    assert {(x["train_row_id"], x["test_row_id"], x["reason"], x["evidence_status"])
            for x in pairs["unchanged"]} == {
                ("train-A", "test-B", "overlap", "complete"),
                ("train-A", "pending-D", "overlap", "partial"),
            }
    segments = report["conflict_changes"]["segment_pairs"]
    assert len(segments["unchanged"]) == 3
    assert report["denominators"]["transition_matrix_rows"] == 8
    assert len(report["row_transitions"]["rows"]) == 8
    assert report["content_sha256"] == analyze_artifacts(_payload(request))["content_sha256"]


def test_report_semantics_do_not_depend_on_snapshot_store_location(tmp_path):
    snapshot, _review, request = build_challenge(tmp_path / "original")
    first = analyze_artifacts(_payload(request))
    relocated = tmp_path / "relocated-store"
    shutil.copytree(snapshot.store, relocated)
    moved_request = copy.deepcopy(request)
    moved_request["snapshot_ref"]["store"] = str(relocated)
    second = analyze_artifacts(_payload(moved_request))
    assert first == second


def test_exclusion_is_reported_as_partition_and_observation_change(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    after = copy.deepcopy(request["review"])
    next(item for item in after["decisions"] if item["row_id"] == "train-A")["disposition"] = "excluded"
    report = analyze_artifacts(_payload(request, after=after))
    row = next(item for item in report["row_transitions"]["rows"] if item["row_id"] == "train-A")
    assert row["before"]["partition"] == "eligible"
    assert row["after"]["partition"] == "excluded"
    assert report["conflict_changes"]["row_pairs"]["removed"]
    assert any("not resolution" in text for text in report["limitations"])
    assert report["denominators"]["transition_matrix_rows"] == 8


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(extra=True),
    lambda p: p["scenarios"].pop(),
    lambda p: p["scenarios"][1].update(name="declared-before"),
    lambda p: p["scenarios"][0].update(embargo=True),
    lambda p: p["scenarios"][0].update(review={}),
])
def test_request_shape_and_scenario_declarations_are_strict(tmp_path, mutate):
    _snapshot, _review, request = build_challenge(tmp_path)
    payload = _payload(request)
    mutate(payload)
    with pytest.raises(ValueError):
        analyze_artifacts(payload)
