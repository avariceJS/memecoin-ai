"""Independent checks for sealed synthetic temporal revision pair inputs."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from memecoin_experience.temporal_revision_delta_fixtures import build_pair, build_unchanged_pair
from memecoin_experience.temporal_snapshot_binding import analyze_artifacts


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _reports(payload: dict) -> list[dict]:
    return [analyze_artifacts({
        "snapshot_ref": revision["snapshot_ref"],
        "review": revision["review"],
        "embargo": revision["embargo"],
    }) for revision in payload["revisions"]]


def _payload_at(root: Path, builder) -> dict:
    payload = builder(root)
    # Locators are expected to move; all request declarations and pins remain
    # equal between repeat builds at different absolute paths.
    return payload


def test_pair_has_same_row_identity_and_choices_and_native_report_shows_extent_change(tmp_path):
    root = tmp_path / "pair"
    payload = build_pair(root)
    assert set(payload) == {"revisions"}
    before, after = payload["revisions"]
    assert [before["name"], after["name"]] == ["before", "after"]
    assert set(before) == set(after) == {"name", "snapshot_ref", "review", "embargo"}
    assert before["review"]["snapshot"]["row_ids"] == after["review"]["snapshot"]["row_ids"]
    assert before["review"]["decisions"] == after["review"]["decisions"]
    assert before["review"]["assignments"] == after["review"]["assignments"]
    assert before["review"]["split_plan"] == after["review"]["split_plan"]
    assert before["review"]["snapshot"]["snapshot_sha256"] == before["snapshot_ref"]["pin"]
    assert after["review"]["snapshot"]["snapshot_sha256"] == after["snapshot_ref"]["pin"]

    before_report, after_report = _reports(payload)
    assert before_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert after_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    before_target = next(segment for segment in before_report["mapping"]["segments"]
                         if segment["row_id"] == "synthetic-test" and segment["kind"] == "target_window")
    after_target = next(segment for segment in after_report["mapping"]["segments"]
                        if segment["row_id"] == "synthetic-test" and segment["kind"] == "target_window")
    assert (before_target["start_coordinate"], before_target["end_coordinate_exclusive"]) == (16, 18)
    assert (after_target["start_coordinate"], after_target["end_coordinate_exclusive"]) == (17, 20)
    assert before_report["row_accounting"]["eligible"] == after_report["row_accounting"]["eligible"]


def test_unchanged_pair_is_native_self_control_and_stores_are_immutable(tmp_path):
    root = tmp_path / "unchanged"
    payload = build_unchanged_pair(root)
    assert payload["revisions"][0]["name"] != payload["revisions"][1]["name"]
    first, second = payload["revisions"]
    assert first["snapshot_ref"] == second["snapshot_ref"]
    assert first["review"] == second["review"]
    before_hash = _tree_hash(root / "snapshot-store")
    left, right = _reports(payload)
    assert left == right
    assert _tree_hash(root / "snapshot-store") == before_hash


def test_repeated_and_relocated_builds_are_deterministic_and_empty_directory_is_safe(tmp_path):
    first_root = tmp_path / "first"
    moved_root = tmp_path / "moved"
    first = _payload_at(first_root, build_pair)
    relocated = _payload_at(moved_root, build_pair)
    for a, b in zip(first["revisions"], relocated["revisions"], strict=True):
        assert a["snapshot_ref"]["pin"] == b["snapshot_ref"]["pin"]
        assert a["review"] == b["review"]
    first_reports = _reports(first)
    moved_reports = _reports(relocated)
    assert first_reports == moved_reports
    assert _tree_hash(first_root / "before-store") == _tree_hash(moved_root / "before-store")
    assert _tree_hash(first_root / "after-store") == _tree_hash(moved_root / "after-store")

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    marker = occupied / "preserve.txt"
    marker.write_text("unrelated", encoding="utf-8")
    with pytest.raises(ValueError, match="directory_must_be_new_or_empty"):
        build_pair(occupied)
    assert marker.read_text(encoding="utf-8") == "unrelated"
    assert sorted(path.name for path in occupied.iterdir()) == ["preserve.txt"]


def test_pair_rejects_symlink_directory_without_writing_through_it(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises(ValueError, match="directory_must_not_be_symlink"):
            build_pair(link)
        assert list(target.iterdir()) == []
    finally:
        link.unlink(missing_ok=True)
