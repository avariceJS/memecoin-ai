"""Real sealed-artifact coverage for fixed Workbench reader bindings."""

from __future__ import annotations

import hashlib
import json
import shutil
from copy import deepcopy

import pytest

from memecoin_experience import representation_inspection, snapshot_evidence, split_review
from memecoin_experience.storage import Snapshot, atomic_json, digest
from memecoin_experience.workbench_artifacts import run_reader
from experience_sealed_fixtures import references, review_for, sealed_artifacts, tree_sha256


def _experience_hash(report):
    body = {key: value for key, value in report.items() if key != "content_sha256"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _snapshot_report(root):
    source, snapshot, _, _ = sealed_artifacts(root)
    return source, snapshot


def _inspect(source, snapshot):
    return run_reader("representation_inspection", {
        "store": str(snapshot.store), "snapshot_pin": snapshot.pin,
        "expected_schema": snapshot.schema,
    }, {})["report"]


def test_snapshot_evidence_preserves_native_report_and_hash_without_mutating_request(tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    request = references(source, snapshot)
    before = deepcopy(request)
    actual = run_reader("snapshot_evidence", request, {})
    expected = snapshot_evidence.read(request)
    assert actual == {"adapter": "snapshot_evidence", "producer": "memecoin_experience.snapshot_evidence.read", "producer_version": "1", "report": expected}
    assert actual["report"]["schema"] == "brain-snapshot-evidence.v1"
    assert actual["report"]["content_sha256"] == _experience_hash(actual["report"])
    assert actual["report"]["rows"] and actual["report"]["sources"][0]["status"] == "verified_artifact_bytes"
    assert request == before
    assert run_reader("snapshot_evidence", request, {}) == actual


def test_split_review_uses_actual_artifact_reader_and_retains_declared_lineage(tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    request = {"snapshot_ref": references(source, snapshot), "review": review_for(snapshot)}
    before = deepcopy(request)
    result = run_reader("split_snapshot_review", request, {})
    expected = split_review.analyze_artifacts(request)
    assert result["report"] == expected
    assert result["report"]["schema"] == "brain-snapshot-split-review.v1"
    assert result["report"]["content_sha256"] == _experience_hash(result["report"])
    assert result["report"]["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert result["report"]["verification"]["decisions"] == "declared"
    assert result["report"]["lineage"]["sources"][0]["status"] == "verified_artifact_bytes"
    assert request == before


def test_representation_reader_retains_full_native_report_and_hash(tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    result = run_reader("representation_inspection", {
        "store": str(snapshot.store), "snapshot_pin": snapshot.pin,
        "expected_schema": snapshot.schema,
    }, {})
    expected = representation_inspection.inspect_snapshot(
        snapshot.store, snapshot.pin, expected_schema=snapshot.schema,
    )
    assert result["report"] == expected
    assert result["report"]["schema"] == "memecoin-representation-inspection-v1"
    assert result["report"]["result_sha256"] == digest({k: v for k, v in expected.items() if k != "result_sha256"})
    assert result["report"]["lineage"]["source_truth"] == "declared_unverified"
    assert result["report"]["profile"]["status"] == "declared_unverified"


def test_relocated_sealed_artifacts_reproduce_reports_and_preserve_tree_hashes(tmp_path):
    source, snapshot = _snapshot_report(tmp_path / "original")
    source_before, snapshot_before = tree_sha256(source.store), tree_sha256(snapshot.store)
    first = run_reader("snapshot_evidence", references(source, snapshot), {})["report"]
    first_inspection = _inspect(source, snapshot)
    relocated_source, relocated_snapshot = tmp_path / "relocated-source", tmp_path / "relocated-snapshot"
    shutil.copytree(source.store, relocated_source)
    shutil.copytree(snapshot.store, relocated_snapshot)
    moved_source = type(source)(relocated_source, source.pin, role="train")
    moved_snapshot = Snapshot(relocated_snapshot, snapshot.pin)
    moved = run_reader("snapshot_evidence", references(moved_source, moved_snapshot), {})["report"]
    moved_inspection = _inspect(moved_source, moved_snapshot)
    assert moved == first
    assert moved_inspection == first_inspection
    assert tree_sha256(source.store) == source_before
    assert tree_sha256(snapshot.store) == snapshot_before


def test_missing_source_reference_stays_unresolved(tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    request = references(source, snapshot)
    request["sources"] = []
    report = run_reader("snapshot_evidence", request, {})["report"]
    assert report["sources"][0]["status"] == "unresolved_missing_reference"
    assert "Unresolved ancestry remains declared and is not treated as verified." in report["limitations"]


def test_corrupt_copied_snapshot_and_source_fail_without_verified_report(tmp_path):
    source, snapshot = _snapshot_report(tmp_path / "original")
    bad_snapshot_store = tmp_path / "bad-snapshot"
    bad_source_store = tmp_path / "bad-source"
    shutil.copytree(snapshot.store, bad_snapshot_store)
    shutil.copytree(source.store, bad_source_store)
    (bad_snapshot_store / "snapshots" / f"{snapshot.pin}.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("representation_inspection", {
            "store": str(bad_snapshot_store), "snapshot_pin": snapshot.pin,
            "expected_schema": snapshot.schema,
        }, {})
    (bad_source_store / "observation-sources" / f"{source.pin}.json").write_bytes(b"{}")
    bad_source_ref = references(source, snapshot)
    bad_source_ref["sources"][0]["store"] = str(bad_source_store)
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("snapshot_evidence", bad_source_ref, {})


def test_corrupt_partition_bytes_and_invalid_role_pin_schema_are_rejected(tmp_path):
    source, snapshot = _snapshot_report(tmp_path / "original")
    bad_store = tmp_path / "bad-partition"
    shutil.copytree(snapshot.store, bad_store)
    part = snapshot.parts[0]
    object_dir = snapshot.store / "objects" / part["pin"][:2] / part["pin"]
    bad_object_dir = bad_store / "objects" / part["pin"][:2] / part["pin"]
    if not object_dir.exists():
        object_dir = snapshot.store / "objects" / part["pin"]
        bad_object_dir = bad_store / "objects" / part["pin"]
    (bad_object_dir / "x.f64").write_bytes((bad_object_dir / "x.f64").read_bytes() + b"x")
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("representation_inspection", {
            "store": str(bad_store), "snapshot_pin": snapshot.pin,
            "expected_schema": snapshot.schema,
        }, {})
    ref = references(source, snapshot)
    ref["role"] = "research_evaluation"
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("snapshot_evidence", ref, {})
    ref = references(source, snapshot)
    ref["pin"] = "0" * 64
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("snapshot_evidence", ref, {})
    wrong_schema = deepcopy(snapshot.schema)
    wrong_schema["features"].reverse()
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader("representation_inspection", {
            "store": str(snapshot.store), "snapshot_pin": snapshot.pin,
            "expected_schema": wrong_schema,
        }, {})


def test_representation_reader_authenticates_real_profile_and_source(tmp_path):
    from test_experience_representation_sealed_review import _produce

    _, source_store, source_pin, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    report = run_reader("representation_inspection", {
        "store": str(store), "snapshot_pin": pin, "expected_schema": schema,
        "expected_profile": "candle-context-v1", "source_store": str(source_store),
        "row_chunk": 3,
    }, {})["report"]
    assert report["profile"] == {"descriptor": report["profile"]["descriptor"], "status": "authenticated"}
    assert report["source_pins"] == [{"kind": "observations", "pin": source_pin}]
    assert report["lineage"]["source_truth"] == "declared_unverified"


def test_source_review_reader_preserves_full_native_report_and_hash(tmp_path):
    from test_experience_source_review_sealed import _fixture, _request
    from memecoin_experience import source_review

    store, pin = _fixture(tmp_path)
    request = _request(store, pin)
    before = deepcopy(request)
    result = run_reader("source_review", request, {})
    expected = source_review.inspect(request)
    assert result == {
        "adapter": "source_review",
        "producer": "memecoin_experience.source_review.inspect",
        "producer_version": "1",
        "report": expected,
    }
    assert result["report"]["schema"] == source_review.RESULT_SCHEMA
    assert result["report"]["content_sha256"] == source_review._canonical_hash(
        {key: value for key, value in result["report"].items() if key != "content_sha256"}
    )
    assert request == before


def test_source_review_reader_rejects_malformed_native_report(monkeypatch, tmp_path):
    from test_experience_source_review_sealed import _fixture, _request
    from memecoin_experience import source_review

    store, pin = _fixture(tmp_path)
    real = source_review.inspect
    def malformed(request):
        report = real(request)
        report["content_sha256"] = "0" * 64
        return report
    monkeypatch.setattr(source_review, "inspect", malformed)
    with pytest.raises(ValueError, match="^workbench_native_hash"):
        run_reader("source_review", _request(store, pin), {})


def test_source_review_reader_rejects_wrong_schema_and_input_mutation(monkeypatch, tmp_path):
    from test_experience_source_review_sealed import _fixture, _request
    from memecoin_experience import source_review

    store, pin = _fixture(tmp_path)
    real = source_review.inspect
    def wrong_schema(request):
        report = real(request)
        report["schema"] = "wrong-schema"
        return report
    monkeypatch.setattr(source_review, "inspect", wrong_schema)
    with pytest.raises(ValueError, match="^workbench_native_schema"):
        run_reader("source_review", _request(store, pin), {})

    def mutating(request):
        report = real(request)
        request["parameters"]["cutoff_ns"] -= 1
        return report
    monkeypatch.setattr(source_review, "inspect", mutating)
    with pytest.raises(ValueError, match="^workbench_native_mutation"):
        run_reader("source_review", _request(store, pin), {})


def test_manifest_preflight_reads_only_cap_plus_one_bytes(monkeypatch, tmp_path):
    from memecoin_experience import workbench_artifacts
    source, snapshot = _snapshot_report(tmp_path)
    monkeypatch.setattr(workbench_artifacts, "_MAX_REPORT_BYTES", 64)
    with pytest.raises(ValueError, match="^workbench_resource_limit"):
        run_reader("snapshot_evidence", references(source, snapshot), {})


def test_source_reader_preserves_reserved_role_in_native_preflight(tmp_path):
    from test_experience_source_review_sealed import _fixture, _request
    from memecoin_experience import observations

    source_store, source_pin = _fixture(tmp_path / "train")
    original = observations.Source(source_store, source_pin, role="train")
    schema = deepcopy(original.schema)
    schema["role"] = "research_evaluation"
    reserved_store = tmp_path / "reserved"
    reserved_pin = observations.publish(
        reserved_store, list(original.rows()), schema=schema,
        cutoff=original.manifest["binding"]["cutoff_ns"],
        sources=original.manifest["binding"].get("sources", []),
    )
    request = _request(reserved_store, reserved_pin)
    request["source"]["role"] = "research_evaluation"
    result = run_reader("source_review", request, {})
    assert result["report"]["details"]["manifest"]["binding"]["contract"]["role"] == "research_evaluation"


@pytest.mark.parametrize("adapter,payload,parameters", [
    ("snapshot_evidence", {}, {}),
    ("snapshot_evidence", {"store": "x", "pin": "x", "role": "train", "sources": []}, {"max_rows": 1}),
    ("unknown", {}, {}),
])
def test_invalid_adapter_requests_have_stable_workbench_errors(adapter, payload, parameters):
    with pytest.raises(ValueError, match="^workbench_"):
        run_reader(adapter, payload, parameters)


def test_request_resource_and_nonfinite_values_are_rejected_before_reader(tmp_path):
    with pytest.raises(ValueError, match="workbench_resource_limit"):
        run_reader("snapshot_evidence", {"x": "a" * (1024 * 1024)}, {})
    with pytest.raises(ValueError, match="workbench_request_schema"):
        run_reader("snapshot_evidence", {"x": float("nan")}, {})
    nested = value = {}
    for _ in range(34):
        value["next"] = {}
        value = value["next"]
    with pytest.raises(ValueError, match="workbench_resource_limit"):
        run_reader("snapshot_evidence", nested, {})


def test_native_producer_bad_hash_is_rejected(monkeypatch, tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    real = snapshot_evidence.read
    def malformed(reference):
        report = real(reference)
        report["content_sha256"] = "0" * 64
        return report
    monkeypatch.setattr(snapshot_evidence, "read", malformed)
    with pytest.raises(ValueError, match="workbench_native_hash"):
        run_reader("snapshot_evidence", references(source, snapshot), {})


def test_native_producer_bad_schema_and_input_mutation_are_rejected(monkeypatch, tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    real = snapshot_evidence.read
    def wrong_schema(reference):
        report = real(reference)
        report["schema"] = "wrong-schema"
        return report
    monkeypatch.setattr(snapshot_evidence, "read", wrong_schema)
    with pytest.raises(ValueError, match="workbench_native_schema"):
        run_reader("snapshot_evidence", references(source, snapshot), {})

    def mutating(reference):
        report = real(reference)
        reference["sources"].append({"kind": "unexpected"})
        return report
    monkeypatch.setattr(snapshot_evidence, "read", mutating)
    with pytest.raises(ValueError, match="workbench_native_mutation"):
        run_reader("snapshot_evidence", references(source, snapshot), {})


def test_zero_row_snapshot_is_a_valid_inspection_control(tmp_path):
    source, snapshot = _snapshot_report(tmp_path)
    manifest = deepcopy(snapshot.manifest)
    manifest["partitions"] = []
    manifest["decisions"] = 0
    manifest["target_statuses"] = {}
    pin = digest(manifest)
    atomic_json(snapshot.store / "snapshots" / f"{pin}.json", manifest)
    empty_snapshot = Snapshot(snapshot.store, pin)
    report = _inspect(source, empty_snapshot)
    assert report["rows"] == 0
    assert all(column["denominator"] == 0 for column in report["feature_columns"])
    assert all(column["denominator"] == 0 for column in report["target_columns"])
