import hashlib
import json
import shutil

import pytest

from memecoin_experience.snapshot_evidence import read
from memecoin_experience.storage import Snapshot, digest
from test_experience_historical_snapshot_reader import artifact
from test_experience_sparse_sealed_replay import _read


def _sealed(tmp_path):
    source, _produced, _checked, snapshot, _persisted = _read(
        tmp_path,
        [("base", 3, 5, 10.0), ("endpoint", 13, 20, 20.0)],
    )
    return source, snapshot


def _ref(source, snapshot, **overrides):
    value = dict(
        store=snapshot.store,
        pin=snapshot.pin,
        role="train",
        sources=[
            dict(kind="observations", store=source.store, pin=source.pin, role="train")
        ],
    )
    value.update(overrides)
    return value


def _object(store, pin):
    return store / "objects" / pin[:2] / pin


def test_reader_exports_verified_rows_metadata_and_read_only_identity(tmp_path):
    source, snapshot = _sealed(tmp_path)
    before = read(_ref(source, snapshot))
    again = read(_ref(source, snapshot))
    assert before == again
    assert before["schema"] == "brain-snapshot-evidence.v1"
    assert before["denominators"] == dict(
        snapshot_rows=2, snapshot_partitions=len(snapshot.parts)
    )
    assert before["snapshot"]["row_ids"] == sorted(before["snapshot"]["row_ids"])
    assert before["sources"][0]["status"] == "verified_artifact_bytes"
    row = before["rows"][0]
    assert row["input_dependencies"]
    assert row["target_status"]
    assert row["target_details"]
    assert before["binding"]["contract"]["availability"] == "historical_replay"
    assert any(
        dependency["available_ns"] > row["decision_ns"]
        for dependency in row["input_dependencies"]
    )
    assert "values" not in row and "targets" not in row
    assert before["content_sha256"] == hashlib.sha256(
        json.dumps(
            {k: v for k, v in before.items() if k != "content_sha256"},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode()
    ).hexdigest()


def test_reader_keeps_missing_source_reference_unresolved(tmp_path):
    _source_obj, snapshot = _sealed(tmp_path)
    output = read(dict(store=snapshot.store, pin=snapshot.pin, role="train", sources=[]))
    assert output["sources"][0]["status"] == "unresolved_missing_reference"


def test_reader_rejects_wrong_role_and_bounds_before_payload(tmp_path):
    source, snapshot = _sealed(tmp_path)
    with pytest.raises(ValueError, match="snapshot_evidence_role_mismatch"):
        read(_ref(source, snapshot, role="research_evaluation"))
    with pytest.raises(ValueError, match="snapshot_evidence_row_limit"):
        read(_ref(source, snapshot, max_rows=1))
    with pytest.raises(ValueError, match="snapshot_evidence_partition_limit"):
        read(_ref(source, snapshot, max_partitions=0))


def test_reader_rejects_snapshot_and_source_object_tampering(tmp_path):
    source, snapshot = _sealed(tmp_path)
    partition_pin = snapshot.parts[0]["pin"]
    object_path = _object(snapshot.store, partition_pin) / "rows.jsonl"
    original = object_path.read_bytes()
    object_path.write_bytes(original + b" ")
    with pytest.raises(ValueError):
        read(_ref(source, snapshot))
    object_path.write_bytes(original)

    source_part = source.parts[0]["pin"]
    source_path = _object(source.store, source_part) / "facts.jsonl"
    original = source_path.read_bytes()
    source_path.write_bytes(original + b" ")
    with pytest.raises(ValueError):
        read(_ref(source, snapshot))


def test_reader_rejects_snapshot_and_source_manifest_tampering(tmp_path):
    source, snapshot = _sealed(tmp_path)
    snapshot_manifest = snapshot.store / "snapshots" / (snapshot.pin + ".json")
    original = snapshot_manifest.read_bytes()
    changed = json.loads(original)
    changed["input_records"] += 1
    snapshot_manifest.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="experience_snapshot_checksum"):
        read(_ref(source, snapshot))
    snapshot_manifest.write_bytes(original)

    source_manifest = source.store / "observation-sources" / (source.pin + ".json")
    original = source_manifest.read_bytes()
    changed = json.loads(original)
    changed["records"] += 1
    source_manifest.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="observation_checksum"):
        read(_ref(source, snapshot))


def test_reader_accepts_strict_empty_manifest_without_building(tmp_path):
    store, pin = artifact(tmp_path / "empty-store")
    path = store / "snapshots" / (pin + ".json")
    manifest = json.loads(path.read_text())
    manifest["partitions"] = []
    manifest["decisions"] = 0
    manifest["target_statuses"] = {}
    manifest["input_records"] = 0
    empty_pin = digest(manifest)
    (store / "snapshots" / (empty_pin + ".json")).write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    )
    output = read(dict(store=store, pin=empty_pin, role="train", sources=[]))
    assert output["snapshot"]["row_ids"] == []
    assert output["denominators"] == dict(snapshot_rows=0, snapshot_partitions=0)


def test_reader_content_hash_is_independent_of_store_locator(tmp_path):
    source, snapshot = _sealed(tmp_path)
    first = read(_ref(source, snapshot))
    copied_snapshot = tmp_path / "snapshot-copy"
    shutil.copytree(snapshot.store, copied_snapshot)
    copied_source = tmp_path / "source-copy"
    shutil.copytree(source.store, copied_source)
    moved_snapshot = Snapshot(copied_snapshot, snapshot.pin)
    moved_source = type(source)(copied_source, source.pin, role="train")
    moved = read(_ref(moved_source, moved_snapshot))
    assert moved["content_sha256"] == first["content_sha256"]
