from __future__ import annotations

import shutil
import math

import pytest
from memecoin_experience import observations, sparse

from memecoin_experience.observations import Source
from memecoin_experience.storage import Snapshot
from tests.workbench_artifact_fixtures import (
    CANDLE_STREAM, NS, PROFILES, build_artifact, build_candle_artifact,
    build_status_artifact, inspect_partition_columns, inspect_snapshot, tree_sha256,
)


def test_real_source_snapshot_facts_and_read_only_tree_bytes(tmp_path):
    ref = build_artifact(tmp_path / "one")
    before = (tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"]))
    source_rows = list(Source(ref["source_store"], ref["source_pin"], role=ref["role"].strip()).rows())
    facts = inspect_snapshot(ref)
    after = (tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"]))
    assert before == after
    assert {row["id"] for row in source_rows if row["kind"] == "event"} == set(ref["row_ids"])
    assert facts
    assert all(len(row["target_status"]) == 2 for row in facts)
    # Duplicate revised origin is represented as an unsupported target, not coerced.
    assert any("ambiguous_origin" in str(row["target_details"]) for row in facts)


def test_fresh_temp_locators_reproduce_logical_source_and_snapshot_pins(tmp_path):
    a, b = build_artifact(tmp_path / "a"), build_artifact(tmp_path / "b")
    assert a["source_pin"] == b["source_pin"]
    assert a["snapshot_pin"] == b["snapshot_pin"]


def test_reader_rejects_corrupted_copy_while_original_remains_valid(tmp_path):
    ref = build_artifact(tmp_path / "original")
    copied = tmp_path / "copy"
    shutil.copytree(ref["source_store"], copied)
    fact = next((copied / "objects").rglob("facts.jsonl"))
    fact.write_bytes(fact.read_bytes() + b"{}\n")
    with pytest.raises(ValueError):
        list(Source(copied, ref["source_pin"], role="train").rows())
    assert list(Source(ref["source_store"], ref["source_pin"], role="train").rows())


def test_snapshot_reader_checks_partition_bytes_and_valid_empty_control(tmp_path):
    ref = build_artifact(tmp_path / "original", include_endpoint=False)
    snap = Snapshot(ref["snapshot_store"], ref["snapshot_pin"], expected_schema=ref["schema"])
    assert inspect_snapshot(ref)  # source has real origin facts even when future is absent
    copied = tmp_path / "snapshot-copy"
    shutil.copytree(ref["snapshot_store"], copied)
    part_pin = snap.parts[0]["pin"]
    part = copied / "objects" / part_pin[:2] / part_pin / "rows.jsonl"
    part.write_bytes(part.read_bytes() + b"{}\n")
    with pytest.raises(ValueError):
        Snapshot(copied, ref["snapshot_pin"], expected_schema=ref["schema"]).partition(0)
    assert snap.parts


@pytest.mark.parametrize("profile", PROFILES)
def test_real_candle_profiles_preserve_exact_source_values_and_snapshot_columns(tmp_path, profile):
    ref = build_candle_artifact(tmp_path / profile, profile=profile)
    source_before = tree_sha256(ref["source_store"])
    snapshot_before = tree_sha256(ref["snapshot_store"])
    rows = list(Source(ref["source_store"], ref["source_pin"], role="train").rows())
    events = {(row["entity"], row["id"]): row for row in rows if row["kind"] == "event"}
    assert ref["source"].manifest["binding"]["contract"]["availability"] == "historical_replay"
    assert ref["snapshot"].schema["schema"] == "brain-experience-v2"
    assert ref["snapshot"].manifest["decisions"] == 8
    assert ref["snapshot"].manifest["target_statuses"] == {"observed": 8}

    for entity, reset_id, next_id in (
        ("synthetic/market/touching", "bar-1500", "bar-1800"),
        ("synthetic/market/gapped", "bar-2100", "bar-2400"),
    ):
        assert events[entity, reset_id]["values"][0] == 13.0
        if profile != "legacy-v1":
            values = events[entity, reset_id]["values"]
            assert type(values[11]) is int and values[11] == 1
            assert values[12] == 0 and values[13] is None
            assert values[14] is None and values[15] == 0.0 and values[16] is None
            next_values = events[entity, next_id]["values"]
            assert type(next_values[11]) is int and next_values[11] == 2
        if profile == "candle-volume-context-v1":
            assert type(events[entity, reset_id]["values"][17]) is int
            assert events[entity, reset_id]["values"][17] == 0
            assert events[entity, reset_id]["values"][3] == 0.0  # observed zero volume
            assert events[entity, reset_id]["values"][18] is None
            second = events[entity, next_id]["values"]
            assert type(second[17]) is int and second[17] == 1
            assert second[18] is None

    feature_count = len(ref["schema"]["features"])
    columns = inspect_partition_columns(ref)
    assert len(columns) == 8
    exact_counts = set()
    for metadata, x_row, y_row in columns:
        origin = next(event for (entity, _), event in events.items()
                      if entity == metadata["pool"]
                      and "event:" + CANDLE_STREAM + ":" + event["id"] == metadata["id"])
        has_prior = origin["id"] in {"bar-600", "bar-1800", "bar-2400"}
        expected_x = tuple(float("nan") if value is None else float(value)
                           for value in origin["values"] + [1.0, 1.0, 0.0,
                               math.log1p(300) if has_prior else None, None])
        assert len(x_row) == feature_count
        assert all((math.isnan(actual) and math.isnan(expected)) or actual == expected
                   for actual, expected in zip(x_row, expected_x, strict=True))
        assert metadata["target_status"] == ["observed"]
        assert type(y_row[0]) is float and y_row[0] in (0.0, 1.0)
        exact_counts.add(y_row[0])
    assert exact_counts == {0.0, 1.0}
    assert tree_sha256(ref["source_store"]) == source_before
    assert tree_sha256(ref["snapshot_store"]) == snapshot_before


@pytest.mark.parametrize("profile", PROFILES)
def test_candle_profile_pins_reproduce_at_fresh_locators(tmp_path, profile):
    left = build_candle_artifact(tmp_path / "left", profile=profile)
    right = build_candle_artifact(tmp_path / "right", profile=profile)
    assert left["source_pin"] == right["source_pin"]
    assert left["snapshot_pin"] == right["snapshot_pin"]


def test_source_wide_invalid_unselected_context_rejected_with_valid_control(tmp_path):
    valid = build_candle_artifact(tmp_path / "valid", profile="candle-volume-context-v1")
    assert list(Source(valid["source_store"], valid["source_pin"], role="train").rows())
    hostile = build_candle_artifact(tmp_path / "hostile", profile="candle-volume-context-v1",
                                    invalid_unselected=True)
    # Generic immutable Source reading accepts the well-shaped, re-sealed raw row;
    # strict profile admission scans the complete source, including unselected rows.
    assert list(Source(hostile["source_store"], hostile["source_pin"], role="train").rows())
    output = tmp_path / "must-not-publish"
    with pytest.raises(ValueError, match="volume_eligibility_count_consistency"):
        sparse.materialize(hostile["source_store"], hostile["source_pin"], output,
                           plan=hostile["plan"], role="train",
                           profile="candle-volume-context-v1")
    assert not output.exists()


def test_pending_and_missing_future_remain_distinct_in_snapshot_masks(tmp_path):
    ref = build_status_artifact(tmp_path / "status")
    rows = [row for i in range(len(ref["snapshot"].parts))
            for row in ref["snapshot"].partition(i)[1]]
    by_origin = {row["id"].rsplit(":", 1)[-1]: row for row in rows}
    assert by_origin["event-13"]["target_status"] == ["missing_future"]
    assert by_origin["event-45"]["target_status"] == ["pending"]
    assert by_origin["event-3"]["target_status"] == ["observed"]
    columns = inspect_partition_columns(ref)
    by_id = {row["id"].rsplit(":", 1)[-1]: y for row, _x, y in columns}
    assert math.isnan(by_id["event-13"][0])
    assert math.isnan(by_id["event-45"][0])
    assert by_id["event-3"][0] == pytest.approx(math.log(11.0 / 10.0))


def test_late_revisions_keep_historical_and_point_in_time_limits_separate(tmp_path):
    historical = build_artifact(tmp_path / "historical", availability="historical_replay")
    point_in_time = build_artifact(tmp_path / "point-in-time", availability="point_in_time")
    assert historical["source_pin"] != point_in_time["source_pin"]
    pit_rows = [row for i in range(len(point_in_time["snapshot"].parts))
                for row in point_in_time["snapshot"].partition(i)[1]]
    assert point_in_time["snapshot"].manifest["binding"]["contract"]["availability"] == "point_in_time"
    assert {row["decision_ns"] for row in pit_rows} == {20*NS, 25*NS}
    first_revision = next(row for row in pit_rows if row["decision_ns"] == 20*NS)
    later_revision = next(row for row in pit_rows if row["decision_ns"] == 25*NS)
    assert first_revision["input_available_ns"] == 20*NS
    assert all(dep["available_ns"] <= 20*NS for dep in first_revision["input_dependencies"])
    assert later_revision["input_available_ns"] == 25*NS
    assert any(dep["available_ns"] == 25*NS for dep in later_revision["input_dependencies"])
    # At a late-arrival decision there is no price observation at the decision time;
    # the return remains unsupported instead of pretending historical replay was PIT.
    assert first_revision["target_status"][0] == "unsupported"
    assert first_revision["target_details"][0]["reason"] == "no_decision_price"
    assert point_in_time["snapshot_pin"] != historical["snapshot_pin"]


def test_native_materializer_reports_zero_decision_snapshot_unsupported(tmp_path):
    root = tmp_path / "empty-source"
    source_store, snapshot_store = root / "source", root / "snapshot"
    entity = "synthetic/market/no-events"
    evidence = ["0" * 64]
    schema = dict(version="market-observations-v1", role="train",
        availability="historical_replay", streams={"ticks": dict(process="synthetic ticks",
            features=[dict(name="price", unit="USD", modality="price")])})
    facts = [dict(kind="enrollment", entity=entity, start_ns=0, end_ns=40*NS,
                   available_ns=0, evidence=evidence),
             dict(kind="support", entity=entity, stream="ticks", start_ns=0, end_ns=40*NS,
                  available_ns=40*NS, status="complete", evidence=evidence)]
    pin = observations.publish(source_store, facts, schema=schema, cutoff=50*NS,
                               sources=[dict(kind="synthetic", id="empty-population")])
    plan = dict(stream="ticks", context=1, max_history_ns=40*NS, lifecycle=[],
        lifecycle_origins=False, relative_features=[], targets=[dict(name="count",
            kind="observed_process_count", horizon_ns=10*NS, feature=None)])
    with pytest.raises(ValueError, match="experience_empty_or_truncated_input"):
        sparse.materialize(source_store, pin, snapshot_store, plan=plan)
    assert not list((snapshot_store / "snapshots").glob("*.json"))
