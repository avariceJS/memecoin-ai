"""Real sealed fixture checks independent of the pending paired comparator."""

from __future__ import annotations

import hashlib

import pytest

from memecoin_experience.temporal_population_delta_fixtures import build_pair
from memecoin_experience.temporal_snapshot_binding import analyze_artifacts


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _reports(payload):
    return [analyze_artifacts({"snapshot_ref": rev["snapshot_ref"],
                               "review": rev["review"], "embargo": rev["embargo"]})
            for rev in payload["revisions"]]


def _state(report, row_id):
    return next(state for state in ("eligible", "excluded", "unassigned", "unknown")
                if row_id in report["row_accounting"][state])


def test_turnover_has_distinct_pins_real_conflicts_and_retained_metadata_change(tmp_path):
    root = tmp_path / "turnover"
    payload = build_pair(root)
    before, after = payload["revisions"]
    assert set(payload) == {"revisions"}
    assert [r["name"] for r in payload["revisions"]] == ["before", "after"]
    assert all(set(r) == {"name", "snapshot_ref", "review", "embargo"} for r in payload["revisions"])
    assert before["snapshot_ref"]["pin"] != after["snapshot_ref"]["pin"]
    assert before["review"]["snapshot"]["row_ids"] == ["leaving-test", "retained-control", "retained-train"]
    assert after["review"]["snapshot"]["row_ids"] == ["entering-test", "retained-control", "retained-train"]
    left, right = _reports(payload)
    assert all(report["verification"]["snapshot_membership"] == "strict_reader_verified"
               for report in (left, right))
    assert left["snapshot_evidence"]["snapshot"]["snapshot_sha256"] == before["snapshot_ref"]["pin"]
    assert right["snapshot_evidence"]["snapshot"]["snapshot_sha256"] == after["snapshot_ref"]["pin"]
    assert _state(left, "retained-train") == _state(right, "retained-train") == "eligible"
    old = {row["id"]: row for row in left["snapshot_evidence"]["rows"]}
    new = {row["id"]: row for row in right["snapshot_evidence"]["rows"]}
    assert old["retained-train"]["input_dependencies"] != new["retained-train"]["input_dependencies"]
    assert any(c["train_row_id"] == "retained-train" and c["test_row_id"] == "leaving-test"
               for c in left["conflicts"])
    assert any(c["train_row_id"] == "retained-train" and c["test_row_id"] == "entering-test"
               for c in right["conflicts"])


@pytest.mark.parametrize("shape, expected", [
    ("equal_roster", (2, 2)), ("disjoint", (1, 1)),
    ("partial", ("unknown", "unknown")), ("unknown", ("unknown", "unknown")),
    ("excluded", ("excluded", "excluded")), ("unassigned", ("unassigned", "unassigned")),
    ("reversal_ready", (3, 3)),
])
def test_supported_shapes_are_independently_native_readable(tmp_path, shape, expected):
    payload = build_pair(tmp_path / shape, shape=shape)
    left, right = _reports(payload)
    assert left["verification"]["snapshot_membership"] == right["verification"]["snapshot_membership"] == "strict_reader_verified"
    if type(expected[0]) is int:
        assert (len(left["row_accounting"]["eligible"]), len(right["row_accounting"]["eligible"])) == expected
    else:
        assert _state(left, "pending-test" if shape == "partial" else "undeclared-row" if shape == "unknown" else shape + "-row") == expected[0]
        assert _state(right, "pending-test" if shape == "partial" else "undeclared-row" if shape == "unknown" else shape + "-row") == expected[1]
    if shape == "equal_roster":
        assert left["snapshot_evidence"]["snapshot"]["row_ids"] == right["snapshot_evidence"]["snapshot"]["row_ids"]
    if shape == "disjoint":
        assert not set(left["snapshot_evidence"]["snapshot"]["row_ids"]) & set(right["snapshot_evidence"]["snapshot"]["row_ids"])


def test_relocation_repetition_and_immutability(tmp_path):
    first_root, moved_root = tmp_path / "first", tmp_path / "moved"
    first, moved = build_pair(first_root), build_pair(moved_root)
    before_hashes = [_tree_hash(first_root / "before-store"), _tree_hash(first_root / "after-store")]
    first_reports = _reports(first)
    again_reports = _reports(first)
    moved_reports = _reports(moved)
    assert first_reports == again_reports
    for a, b in zip(first["revisions"], moved["revisions"], strict=True):
        assert a["snapshot_ref"]["pin"] == b["snapshot_ref"]["pin"]
        assert a["review"] == b["review"]
    # Native reports intentionally retain absolute store paths; compare their
    # semantic payload after removing only those locator strings.
    for a, b in zip(first_reports, moved_reports, strict=True):
        a["snapshot_evidence"]["snapshot"]["store"] = "<store>"
        b["snapshot_evidence"]["snapshot"]["store"] = "<store>"
        assert a == b
    assert before_hashes == [_tree_hash(first_root / "before-store"), _tree_hash(first_root / "after-store")]


def test_empty_and_invalid_shapes_are_explicitly_rejected(tmp_path):
    with pytest.raises(ValueError, match="native_empty_snapshot_unrepresentable:experience_empty_or_truncated_input"):
        build_pair(tmp_path / "empty", shape="empty")
    with pytest.raises(ValueError, match="temporal_population_delta_fixture_shape"):
        build_pair(tmp_path / "invalid", shape="not-a-shape")
