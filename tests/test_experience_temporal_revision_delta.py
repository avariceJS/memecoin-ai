"""Focused strict checks for two independently sealed temporal revisions."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest

from memecoin_experience.storage import Snapshot, build
from memecoin_experience.temporal_revision_delta import analyze_artifacts
from temporal_snapshot_challenge_fixture import _row, _sha, schema


def _make_revision(directory, *, changed=False):
    rows = [
        _row("pending-D", 5, [(0, 1)], (30, 32), status="pending"),
        _row("train-A", 9, [(0, 2), (8, 9)], (20, 22)),
        _row("test-B", 10, [(1, 3), (8, 10)], (22, 24)),
        _row("test-C", 13, [(9, 10)], (15, 18)),
        _row("test-gap", 17, [(4, 5)], (30, 31)),
        _row("validation-E", 40, [(40, 41)], (42, 44)),
        _row("unassigned-F", 50, [(50, 51)], (52, 54)),
        _row("excluded-G", 60, [(0, 1)], (61, 63)),
    ]
    if changed:
        train = next(row for row in rows if row["id"] == "train-A")
        train["input_dependencies"][0]["end_coordinate_exclusive"] = 1
        train["target_windows"][0]["end_coordinate_exclusive"] = 23
        train["target_windows"][0]["maturity_coordinate_exclusive"] = 23
    result = build(directory / "store", rows,
                   sources=[{"kind": "synthetic", "pin": _sha("revision-delta") }],
                   cutoff=100_000, schema=schema(), chunk=3)
    snapshot = Snapshot(directory / "store", result["snapshot"])
    row_ids = sorted(row["id"] for index in range(len(snapshot.parts))
                     for row in snapshot.partition(index)[1])
    splits = {"train-A": "train", "test-B": "test", "test-C": "test",
              "test-gap": "test", "pending-D": "test", "validation-E": "validation",
              "excluded-G": "train"}
    review = {"snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin,
                           "row_ids": row_ids},
              "decisions": [{"row_id": row_id, "group_id": row_id,
                             "disposition": "excluded" if row_id == "excluded-G" else "included"}
                            for row_id in row_ids],
              "assignments": [{"group_id": row_id, "split": split}
                              for row_id, split in sorted(splits.items())],
              "split_plan": {"plan_id": "revision-delta-v1", "plan_sha256": _sha("revision-delta-v1"),
                             "declared_splits": ["train", "test", "validation"]},
              "strata": [], "row_strata": []}
    reference = {"store": str(snapshot.store), "pin": snapshot.pin, "role": "train", "sources": []}
    return {"name": "after" if directory.name == "after" else "before", "snapshot_ref": reference,
            "review": review, "embargo": 0}


def _pair(tmp_path, changed=True):
    before = _make_revision(tmp_path / "before")
    after = _make_revision(tmp_path / "after", changed=changed)
    return {"revisions": [before, after]}


def test_strict_revision_comparison_preserves_reports_and_changed_exact_extents(tmp_path):
    payload = _pair(tmp_path)
    report = analyze_artifacts(payload)
    assert report["schema"] == "brain-snapshot-temporal-revision-delta.v1"
    assert [item["name"] for item in report["revisions"]] == ["before", "after"]
    assert all(item["report"]["verification"]["snapshot_membership"] == "strict_reader_verified"
               for item in report["revisions"])
    assert report["correspondence"]["row_ids"] == sorted(payload["revisions"][0]["review"]["snapshot"]["row_ids"])
    assert report["denominators"]["transition_matrix_rows"] == 8
    assert len(report["row_transitions"]["rows"]) == 8
    assert report["metadata_changes"]["numeric_values_and_targets"] == "unsupported_not_present_in_snapshot_evidence"
    changed = [item for item in report["metadata_changes"]["rows"] if item["row_id"] == "train-A"][0]
    assert {item["field"] for item in changed["fields"] if item["status"] == "changed"} == {
        "input_dependencies", "target_windows"}
    assert report["content_sha256"] == analyze_artifacts(payload)["content_sha256"]


def test_relocated_snapshot_stores_have_same_semantic_digest(tmp_path):
    payload = _pair(tmp_path / "original", changed=False)
    first = analyze_artifacts(payload)
    moved = tmp_path / "moved"
    shutil.copytree(tmp_path / "original", moved)
    relocated = copy.deepcopy(payload)
    for revision in relocated["revisions"]:
        revision["snapshot_ref"]["store"] = str(moved / Path(revision["snapshot_ref"]["store"]).relative_to(tmp_path / "original"))
    second = analyze_artifacts(relocated)
    assert first == second
    assert first["conflict_changes"]["row_pairs"]["added"] == []
    assert first["conflict_changes"]["row_pairs"]["removed"] == []


def test_changed_review_choices_and_roster_are_rejected(tmp_path):
    payload = _pair(tmp_path)
    next(item for item in payload["revisions"][1]["review"]["decisions"]
         if item["row_id"] == "train-A")["disposition"] = "excluded"
    with pytest.raises(ValueError, match="review_choices_mismatch"):
        analyze_artifacts(payload)


@pytest.mark.parametrize("mutate", [
    lambda payload: payload.update(extra=True),
    lambda payload: payload["revisions"].pop(),
    lambda payload: payload["revisions"][1].update(name="before"),
    lambda payload: payload["revisions"][0].update(embargo=True),
])
def test_revision_request_is_strict(tmp_path, mutate):
    payload = _pair(tmp_path)
    mutate(payload)
    with pytest.raises(ValueError):
        analyze_artifacts(payload)
