import copy
import json
import struct

import pytest

from test_experience_coordinate_samples import _row, _schema
from memecoin_experience import coordinate_samples
from memecoin_experience.representation_inspection import _bounded_row_chunk, inspect_snapshot, main
from memecoin_experience.storage import Snapshot, atomic_json, build, digest, object_path, seal_files


def _snapshot(tmp_path, rows=None, *, role="train", schema=None):
    schema = _schema() if schema is None else schema
    rows = rows or [
        _row(1, status="exact", value=0),
        _row(2, status="pending"),
        _row(3, status="masked"),
    ]
    store = tmp_path / "snapshot-store"
    built = build(
        store, rows, sources=[{"kind": "synthetic", "pin": "a" * 64}],
        cutoff=1000, schema=schema, role=role, chunk=2,
    )
    return store, built["snapshot"], schema


def test_inspection_reports_ordered_per_column_support_and_is_immutable(tmp_path):
    first = _row(1, status="exact", value=0)
    first["values"] = [[None]]
    store, pin, schema = _snapshot(tmp_path, [first, _row(2, status="pending"), _row(3, status="masked")])
    before = {
        entry["pin"]: {
            item.name: item.read_bytes()
            for item in (store / "objects" / entry["pin"][:2] / entry["pin"]).iterdir()
        }
        for entry in Snapshot(store, pin).parts
    }
    report = inspect_snapshot(store, pin, expected_schema=copy.deepcopy(schema), row_chunk=1)
    again = inspect_snapshot(store, pin, expected_schema=copy.deepcopy(schema), row_chunk=2)
    assert report == again
    assert report["feature_columns"] == [{
        "name": "prior_count", "denominator": 3, "observed": 2, "missing": 1, "zero": 0,
    }]
    assert report["target_columns"][0]["status_counts"] == {"exact": 1, "masked": 1, "pending": 1}
    assert report["target_columns"][0]["zero"] == 1
    assert report["admission"]["training_support_verified"] is False
    assert before == {
        entry["pin"]: {
            item.name: item.read_bytes()
            for item in (store / "objects" / entry["pin"][:2] / entry["pin"]).iterdir()
        }
        for entry in Snapshot(store, pin).parts
    }


def test_inspection_rejects_infinite_feature_value(tmp_path):
    store, pin, schema = _snapshot(tmp_path, [_row(1)])
    snapshot = Snapshot(store, pin)
    path, _ = snapshot.partition(0)
    values = bytearray((path / "x.f64").read_bytes())
    struct.pack_into("<d", values, 0, float("inf"))
    (path / "x.f64").write_bytes(values)
    (path / "manifest.json").unlink()
    new_part_pin = seal_files(path)
    target = object_path(store, new_part_pin)
    target.parent.mkdir(parents=True, exist_ok=True)
    path.rename(target)
    manifest = copy.deepcopy(snapshot.manifest)
    manifest["partitions"][0]["pin"] = new_part_pin
    new_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{new_pin}.json", manifest)
    with pytest.raises(ValueError, match="representation_inspection_feature_infinity"):
        inspect_snapshot(store, new_pin, expected_schema=schema)


def test_inspection_rejects_snapshot_schema_reorder_and_reserved_role(tmp_path):
    schema = coordinate_samples.schema(
        context=1,
        features=[
            {"name": "prior_count", "unit": "events", "modality": "process"},
            {"name": "prior_volume", "unit": "tokens", "modality": "process"},
        ],
        targets=[{"name": "next_slot_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )
    rows = [_row(1), _row(2), _row(3)]
    for row in rows:
        coordinate = row["origin"]["coordinate"]
        row["values"] = [[float(coordinate), float(coordinate + 1)]]
    store, pin, schema = _snapshot(tmp_path, rows, schema=schema)
    reordered = copy.deepcopy(schema)
    reordered["features"].reverse()
    with pytest.raises(ValueError, match="representation_inspection_snapshot_contract"):
        inspect_snapshot(store, pin, expected_schema=reordered)
    reserved_store, reserved_pin, reserved_schema = _snapshot(tmp_path / "reserved", role="research_evaluation")
    with pytest.raises(ValueError, match="representation_inspection_reserved_role"):
        inspect_snapshot(reserved_store, reserved_pin, expected_schema=reserved_schema)


def test_inspection_requires_explicit_store_to_authenticate_expected_profile(tmp_path):
    store, pin, schema = _snapshot(tmp_path)
    # A persisted descriptor is never treated as authenticated without explicit source bytes.
    snapshot = Snapshot(store, pin)
    manifest = copy.deepcopy(snapshot.manifest)
    manifest["binding"]["selection"] = {
        "observation_profile": {"name": "candle-context-v1", "source_pin": "b" * 64},
        "sparse_plan": {},
    }
    manifest["binding"]["sources"] = [{"kind": "observations", "pin": "b" * 64}]
    changed_pin = digest(manifest)
    from memecoin_experience.storage import atomic_json

    atomic_json(store / "snapshots" / f"{changed_pin}.json", manifest)
    with pytest.raises(ValueError, match="representation_inspection_source_store_required"):
        inspect_snapshot(store, changed_pin, expected_schema=schema, expected_profile="candle-context-v1")
    report = inspect_snapshot(store, changed_pin, expected_schema=schema)
    assert report["profile"]["status"] == "declared_unverified"
    with pytest.raises(ValueError, match="representation_inspection_profile_authentication"):
        inspect_snapshot(
            store, changed_pin, expected_schema=schema, expected_profile="candle-context-v1",
            source_store=tmp_path / "empty-source-store",
        )


def test_inspection_reports_zero_row_snapshot_with_undefined_support(tmp_path):
    store, pin, schema = _snapshot(tmp_path)
    manifest = copy.deepcopy(Snapshot(store, pin).manifest)
    manifest["partitions"] = []
    manifest["decisions"] = 0
    manifest["target_statuses"] = {}
    zero_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{zero_pin}.json", manifest)
    report = inspect_snapshot(store, zero_pin, expected_schema=schema)
    assert report["rows"] == 0
    assert report["feature_columns"][0]["denominator"] == 0
    assert report["target_columns"][0]["denominator"] == 0


def test_inspection_rejects_finite_value_under_masked_target_status(tmp_path):
    store, pin, schema = _snapshot(tmp_path)
    snapshot = Snapshot(store, pin)
    path, _ = snapshot.partition(0)
    values = bytearray((path / "y.f64").read_bytes())
    struct.pack_into("<d", values, 8, 0.25)
    (path / "y.f64").write_bytes(values)
    (path / "manifest.json").unlink()
    new_part_pin = seal_files(path)
    target = object_path(store, new_part_pin)
    target.parent.mkdir(parents=True, exist_ok=True)
    path.rename(target)
    manifest = copy.deepcopy(snapshot.manifest)
    manifest["partitions"][0]["pin"] = new_part_pin
    new_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{new_pin}.json", manifest)
    with pytest.raises(ValueError, match="representation_inspection_target_mask_mismatch"):
        inspect_snapshot(store, new_pin, expected_schema=schema)


def test_cli_emits_bounded_structured_error_for_bad_job(capsys):
    assert main(["--job", "{}"] ) == 2
    err = json.loads(capsys.readouterr().err)
    assert err == {"error": "representation_inspection_job_required_field"}


def test_row_budget_rejects_a_single_oversized_read():
    with pytest.raises(ValueError, match="representation_inspection_row_size"):
        _bounded_row_chunk(1, context=1, feature_count=(16 * 1024 * 1024) // 8, target_count=1)
    assert _bounded_row_chunk(4096, context=1, feature_count=2, target_count=1) > 1
