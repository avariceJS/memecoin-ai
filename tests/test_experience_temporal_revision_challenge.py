"""Independent cross-source challenge for the integrated revision consumer.

Expected witnesses and row states come from the literal interval oracle in
``test_experience_temporal_revision_oracle``. Rejection inputs are separately
sealed and independently readable fixtures from
``test_experience_temporal_revision_boundaries``.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest

from memecoin_experience.temporal_revision_delta import analyze_artifacts
from test_experience_temporal_revision_boundaries import _make_pair, _strict_report
from test_experience_temporal_revision_oracle import _review, _sealed


def _pair(directory: Path) -> dict:
    revisions = []
    for name in ("before", "after"):
        reference, evidence = _sealed(directory, name)
        revisions.append({"name": name, "snapshot_ref": reference,
                          "review": _review(evidence), "embargo": 1})
    return {"revisions": revisions}


def _tree_hashes(path: Path) -> dict[str, str]:
    return {item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
            for item in sorted(path.rglob("*")) if item.is_file()}


def _request(left: dict, right: dict) -> dict:
    return {"revisions": [
        {"name": "left", "snapshot_ref": left["reference"],
         "review": left["review"], "embargo": 0},
        {"name": "right", "snapshot_ref": right["reference"],
         "review": right["review"], "embargo": 0},
    ]}


def test_integrated_api_matches_hand_derived_maturation_extent_and_witness_oracle(tmp_path):
    payload = _pair(tmp_path)
    stores = [Path(item["snapshot_ref"]["store"]) for item in payload["revisions"]]
    hashes_before = [_tree_hashes(path) for path in stores]

    report = analyze_artifacts(payload)
    reverse = analyze_artifacts({"revisions": list(reversed(copy.deepcopy(payload["revisions"])))} )

    assert report["schema"] == "brain-snapshot-temporal-revision-delta.v1"
    assert report["correspondence"]["row_ids"] == [
        "alpha", "beta", "excluded", "maturing", "pending", "unassigned", "unknown", "validation"]
    assert report["denominators"]["snapshot_rows"] == 8
    assert report["denominators"]["transition_matrix_rows"] == 8
    assert report["denominators"]["partition_rows"] == {
        "eligible": {"before": 2, "after": 3},
        "excluded": {"before": 1, "after": 1},
        "unassigned": {"before": 1, "after": 1},
        "unknown": {"before": 4, "after": 3},
    }

    transitions = {item["row_id"]: item for item in report["row_transitions"]["rows"]}
    assert transitions["maturing"]["before"]["partition"] == "unknown"
    assert transitions["maturing"]["after"]["partition"] == "eligible"
    assert transitions["maturing"]["before"]["mapping"]["targets"][0]["status"] == "pending"
    assert transitions["maturing"]["after"]["mapping"]["targets"][0]["status"] == "exact"
    assert transitions["pending"]["before"]["partition"] == transitions["pending"]["after"]["partition"] == "unknown"

    # The exact row pair remains while one complete segment witness disappears
    # when [0,2) becomes [0,1) and only touches beta's [1,3) extent.
    row_delta = report["conflict_changes"]["row_pairs"]
    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in row_delta["unchanged"]
            if item["train_row_id"] == "alpha" and item["evidence_status"] == "complete"} == {
        ("alpha", "beta", "overlap")}
    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in row_delta["unchanged"]
            if item["train_row_id"] == "alpha" and item["evidence_status"] == "partial"} == {
        ("alpha", "pending", "overlap")}
    segment_delta = report["conflict_changes"]["segment_pairs"]
    alpha_beta_removed = [item for item in segment_delta["removed"]
                          if item["train_row_id"] == "alpha" and item["test_row_id"] == "beta"]
    alpha_beta_unchanged = [item for item in segment_delta["unchanged"]
                            if item["train_row_id"] == "alpha" and item["test_row_id"] == "beta"]
    assert len(alpha_beta_removed) == 1
    assert (alpha_beta_removed[0]["train_segment"]["start_coordinate"],
            alpha_beta_removed[0]["train_segment"]["end_coordinate_exclusive"],
            alpha_beta_removed[0]["test_segment"]["start_coordinate"],
            alpha_beta_removed[0]["test_segment"]["end_coordinate_exclusive"]) == (0, 2, 1, 3)
    assert len(alpha_beta_unchanged) == 1
    assert (alpha_beta_unchanged[0]["train_segment"]["start_coordinate"],
            alpha_beta_unchanged[0]["train_segment"]["end_coordinate_exclusive"]) == (8, 9)

    partial = report["revisions"][0]["report"]["partial_conflicts"]
    assert len(partial) == 1
    assert (partial[0]["train_row_id"], partial[0]["test_row_id"], partial[0]["reason"]) == (
        "alpha", "pending", "overlap")
    assert report["denominators"]["row_pair_conflicts_before"] == 2
    assert report["denominators"]["row_pair_conflicts_after"] == 2
    assert report["denominators"]["segment_pair_conflicts_before"] == 3
    assert report["denominators"]["segment_pair_conflicts_after"] == 2

    reverse_transitions = {item["row_id"]: item for item in reverse["row_transitions"]["rows"]}
    assert reverse_transitions["maturing"]["before"]["partition"] == "eligible"
    assert reverse_transitions["maturing"]["after"]["partition"] == "unknown"
    assert reverse["conflict_changes"]["segment_pairs"]["added"] == segment_delta["removed"]
    assert reverse["conflict_changes"]["segment_pairs"]["removed"] == segment_delta["added"]
    assert report["metadata_changes"]["numeric_values_and_targets"] == "unsupported_not_present_in_snapshot_evidence"
    assert "causality" in " ".join(report["limitations"])
    assert [_tree_hashes(path) for path in stores] == hashes_before


def test_independently_valid_boundary_pairs_are_rejected_by_integrated_api(tmp_path):
    left, roster_mismatch = _make_pair(tmp_path / "roster", after_row_ids=["row-A", "row-C"])
    assert _strict_report(left)["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert _strict_report(roster_mismatch)["verification"]["snapshot_membership"] == "strict_reader_verified"
    with pytest.raises(ValueError, match="roster_mismatch"):
        analyze_artifacts(_request(left, roster_mismatch))

    left_pair = _make_pair(tmp_path / "domain-left")
    alternate = {"version": "typed-coordinate-domain-v1", "name": "synthetic_test_counter",
                 "network": "synthetic", "kind": "ordered_test_counter", "unit": "tick"}
    right_pair = _make_pair(tmp_path / "domain-right", domain=alternate)
    assert _strict_report(left_pair[0])["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert _strict_report(right_pair[0])["verification"]["snapshot_membership"] == "strict_reader_verified"
    with pytest.raises(ValueError, match="coordinate_identity_mismatch"):
        analyze_artifacts(_request(left_pair[0], right_pair[0]))

    choice_pair = _make_pair(tmp_path / "choices")
    left_choice, right_choice = choice_pair
    changed = copy.deepcopy(right_choice)
    changed["review"]["assignments"][0]["split"] = "test"
    assert _strict_report(left_choice)["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert _strict_report(changed)["verification"]["snapshot_membership"] == "strict_reader_verified"
    with pytest.raises(ValueError, match="review_choices_mismatch"):
        analyze_artifacts(_request(left_choice, changed))


def test_native_tamper_and_reader_limit_fail_before_cross_revision_report(tmp_path):
    left, right = _make_pair(tmp_path / "tamper")
    store = Path(right["reference"]["store"])
    obj = next((store / "objects").glob("*/*/rows.jsonl"))
    with obj.open("ab") as stream:
        stream.write(b"tamper\n")
    with pytest.raises((ValueError, OSError)):
        analyze_artifacts(_request(left, right))

    left, right = _make_pair(tmp_path / "limit")
    right["reference"]["max_rows"] = 1
    with pytest.raises(ValueError, match="row_limit"):
        analyze_artifacts(_request(left, right))
