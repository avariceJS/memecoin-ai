"""Focused tests for retained and turnover populations on sealed snapshots."""

from __future__ import annotations

import pytest

from memecoin_experience.storage import Snapshot, build
from memecoin_experience.temporal_population_delta import analyze_artifacts
from temporal_snapshot_challenge_fixture import _row, _sha, schema


_ROWS = {
    "train-A": (9, [(0, 2), (8, 9)], (20, 22), "train"),
    "test-B": (10, [(1, 3), (8, 10)], (22, 24), "test"),
    "test-C": (13, [(9, 10)], (15, 18), "test"),
    "test-D": (17, [(1, 2)], (30, 31), "test"),
}


def _revision(directory, name, row_names):
    rows = [_row(row_id, _ROWS[row_id][0], _ROWS[row_id][1], _ROWS[row_id][2])
            for row_id in row_names]
    result = build(directory / "store", rows,
                   sources=[{"kind": "synthetic", "pin": _sha("population-delta") }],
                   cutoff=100_000, schema=schema(), chunk=2)
    snapshot = Snapshot(directory / "store", result["snapshot"])
    ids = sorted(row["id"] for i in range(len(snapshot.parts))
                 for row in snapshot.partition(i)[1])
    splits = {row_id: _ROWS[row_id][3] for row_id in row_names}
    review = {"snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin,
                           "row_ids": ids},
              "decisions": [{"row_id": row_id, "group_id": row_id, "disposition": "included"}
                            for row_id in ids],
              "assignments": [{"group_id": row_id, "split": split}
                              for row_id, split in sorted(splits.items())],
              "split_plan": {"plan_id": "population-delta-v1", "plan_sha256": _sha("population-delta-v1"),
                             "declared_splits": ["train", "test"]},
              "strata": [], "row_strata": []}
    return {"name": name, "snapshot_ref": {"store": str(snapshot.store), "pin": snapshot.pin,
                                           "role": "train", "sources": []},
            "review": review, "embargo": 0}


def _pair(tmp_path):
    return {"revisions": [_revision(tmp_path / "before", "before", ["train-A", "test-B", "test-C"]),
                           _revision(tmp_path / "after", "after", ["train-A", "test-B", "test-D"])]}


def test_population_turnover_conserves_rows_and_preserves_native_reports(tmp_path):
    result = analyze_artifacts(_pair(tmp_path))
    assert result["schema"] == "brain-snapshot-temporal-population-delta.v1"
    assert [item["name"] for item in result["revisions"]] == ["before", "after"]
    assert all(item["report"]["verification"]["snapshot_membership"] == "strict_reader_verified"
               for item in result["revisions"])
    assert result["population"]["retained"] == ["test-B", "train-A"]
    assert result["population"]["entering"] == ["test-D"]
    assert result["population"]["leaving"] == ["test-C"]
    assert result["population"]["union"] == ["test-B", "test-C", "test-D", "train-A"]
    assert result["denominators"]["before"] == 3
    assert result["denominators"]["after"] == 3
    assert result["denominators"]["retained"] + result["denominators"]["entering"] == 3
    assert result["denominators"]["retained"] + result["denominators"]["leaving"] == 3
    assert result["denominators"]["union"] == 4
    assert result["rows"]["entering"][0]["row_id"] == "test-D"
    assert result["rows"]["leaving"][0]["row_id"] == "test-C"
    assert result["denominators"]["before_complete_witnesses"] > 0
    assert result["witnesses"]["by_revision"]["before"]["all_retained_endpoints"]
    assert result["witnesses"]["by_revision"]["after"]["touching_entering_or_leaving"]
    assert all("evidence_status" in item for item in result["witnesses"]["by_revision"]["before"]["all_retained_endpoints"])
    assert result["content_sha256"] == analyze_artifacts(_pair_again(tmp_path))["content_sha256"]


def _pair_again(tmp_path):
    # Reuse the exact same sealed stores and declarations for determinism.
    return {"revisions": [_revision_from_existing(tmp_path / "before", "before"),
                           _revision_from_existing(tmp_path / "after", "after")]}


def _revision_from_existing(directory, name):
    # Rebuilding a deterministic store is idempotent and returns the same pin.
    return _revision(directory, name, ["train-A", "test-B", "test-C"] if name == "before"
                     else ["train-A", "test-B", "test-D"])


def test_review_choices_for_retained_rows_must_match_but_turnover_choices_are_local(tmp_path):
    payload = _pair(tmp_path)
    # Change only the entering row's choice: retained choices remain fixed.
    entrant = next(d for d in payload["revisions"][1]["review"]["decisions"] if d["row_id"] == "test-D")
    entrant["group_id"] = "local-new-group"
    next(a for a in payload["revisions"][1]["review"]["assignments"] if a["group_id"] == "test-D")["group_id"] = "local-new-group"
    result = analyze_artifacts(payload)
    assert result["population"]["entering"] == ["test-D"]

    payload = _pair(tmp_path / "changed")
    next(d for d in payload["revisions"][1]["review"]["decisions"] if d["row_id"] == "train-A")["group_id"] = "changed"
    with pytest.raises(ValueError, match="temporal_population_delta_retained_review_choices_mismatch"):
        analyze_artifacts(payload)


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(extra=True),
    lambda p: p["revisions"].pop(),
    lambda p: p["revisions"][1].update(name="before"),
    lambda p: p["revisions"][0].update(embargo=True),
])
def test_population_request_is_strict(tmp_path, mutate):
    payload = _pair(tmp_path)
    mutate(payload)
    with pytest.raises(ValueError, match="temporal_population_delta_"):
        analyze_artifacts(payload)


def test_changed_retained_embargo_is_rejected(tmp_path):
    payload = _pair(tmp_path)
    payload["revisions"][1]["embargo"] = 1
    with pytest.raises(ValueError, match="temporal_population_delta_embargo_mismatch"):
        analyze_artifacts(payload)
