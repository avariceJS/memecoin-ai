"""Persisted native inspection journeys with hand-derived fixture expectations.

These tests freeze the existing storage/inspection API and module CLI as useful
native evidence. They do not test the proposed contract-series CLI's output
custody, which belongs in candidate integration tests.
"""

import copy
import hashlib
import json
import subprocess
import sys

import pytest

from memecoin_experience import coordinate_samples
from memecoin_experience.representation_inspection import inspect_snapshot
from memecoin_experience.storage import (
    Snapshot,
    atomic_json,
    build,
    digest,
    object_path,
    seal_files,
)


def _schema(*, feature="prior_count", unit="events"):
    return coordinate_samples.schema(
        context=2,
        features=[dict(name=feature, unit=unit, modality="process")],
        targets=[dict(name="next_slot_count", unit="events", kind="observed_process_count@1slots")],
        availability="historical_replay",
    )


def _row(n, *, value, status="exact", target=0):
    domain = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    observed = status == "exact"
    return dict(
        id=f"synthetic:{n}",
        pool="solana/program/pumpswap",
        origin=dict(domain_pin=domain, coordinate=n, position=[]),
        decision_ns=None,
        input_dependencies=[dict(
            artifact_sha="a" * 64, domain_pin=domain, start_coordinate=n,
            end_coordinate_exclusive=n + 1, available_ns=7,
        )],
        input_available_ns=7,
        values=[[None], [value]],
        targets=[target if observed else None],
        target_status=[status],
        target_windows=[dict(
            domain_pin=domain, start_coordinate=n + 1,
            end_coordinate_exclusive=n + 2, maturity_coordinate_exclusive=n + 2,
            completion_status="complete" if observed else "unknown",
            completion_evidence=["b" * 64] if observed else [],
            support_reasons=[] if observed else ["partial_support"],
        )],
        target_available_ns=[9 if observed else None],
        target_details=[{}],
        provenance=["c" * 64],
    )


def _persist(tmp_path, name, rows, *, schema=None, role="train", cutoff=10**40, sources=None):
    store = tmp_path / name
    receipt = build(
        store, rows, schema=schema or _schema(), role=role, cutoff=cutoff, chunk=1,
        sources=sources or [{"kind": "synthetic", "pin": "d" * 64}],
    )
    return store, receipt["snapshot"]


def _repoint_partition(store, pin, mutate):
    snap = Snapshot(store, pin)
    path, _ = snap.partition(0)
    mutate(path)
    (path / "manifest.json").unlink()
    part_pin = seal_files(path)
    target = object_path(store, part_pin)
    target.parent.mkdir(parents=True, exist_ok=True)
    path.rename(target)
    manifest = copy.deepcopy(snap.manifest)
    manifest["partitions"][0]["pin"] = part_pin
    new_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{new_pin}.json", manifest)
    return new_pin


def test_persisted_api_has_hand_derived_support_and_exact_native_pins(tmp_path):
    schema = _schema()
    store, pin = _persist(tmp_path, "native", [
        _row(10, value=0), _row(11, value=None, status="pending"),
    ], schema=schema)
    report = inspect_snapshot(store, pin, expected_schema=schema, row_chunk=1)

    # Two rows x two frames: one observed feature and three missing. There is
    # one exact zero target and one pending mask; denominators stay separate.
    assert report["snapshot_pin"] == pin
    assert report["schema_pin"] == digest(schema)
    assert report["rows"] == 2
    assert report["feature_columns"] == [dict(
        name="prior_count", denominator=4, observed=1, missing=3, zero=1,
    )]
    assert report["target_columns"] == [dict(
        name="next_slot_count", denominator=2, observed=1, missing=1, zero=1,
        status_counts={"exact": 1, "pending": 1},
    )]
    assert report["profile"]["status"] == "declared_unverified"
    assert report["admission"]["training_support_verified"] is False
    unsigned = {key: value for key, value in report.items() if key != "result_sha256"}
    assert report["result_sha256"] == digest(unsigned)
    assert report == inspect_snapshot(store, pin, expected_schema=copy.deepcopy(schema), row_chunk=2)


def test_empty_and_same_schema_different_support_remain_distinct(tmp_path):
    schema = _schema()
    first_store, first_pin = _persist(tmp_path, "one", [_row(1, value=3)], schema=schema)
    second_store, second_pin = _persist(tmp_path, "two", [_row(1, value=None)], schema=schema)
    first = inspect_snapshot(first_store, first_pin, expected_schema=schema)
    second = inspect_snapshot(second_store, second_pin, expected_schema=schema)
    assert first["schema_pin"] == second["schema_pin"]
    assert first["feature_columns"][0]["observed"] == 1
    assert second["feature_columns"][0]["observed"] == 0
    assert first["snapshot_pin"] != second["snapshot_pin"]

    empty_store, empty_pin = _persist(tmp_path, "empty", [_row(1, value=4)], schema=schema)
    manifest = copy.deepcopy(Snapshot(empty_store, empty_pin).manifest)
    manifest.update(partitions=[], decisions=0, target_statuses={})
    zero_pin = digest(manifest)
    atomic_json(empty_store / "snapshots" / f"{zero_pin}.json", manifest)
    empty = inspect_snapshot(empty_store, zero_pin, expected_schema=schema)
    assert empty["rows"] == 0
    assert empty["feature_columns"][0] == dict(
        name="prior_count", denominator=0, observed=0, missing=0, zero=0,
    )
    assert empty["target_columns"][0]["denominator"] == 0


def test_native_profile_metadata_stays_unverified_and_authentication_is_required(tmp_path):
    schema = _schema()
    store, pin = _persist(tmp_path, "profile", [_row(1, value=1)], schema=schema)
    snapshot = Snapshot(store, pin)
    manifest = copy.deepcopy(snapshot.manifest)
    manifest["binding"]["selection"] = {
        "observation_profile": {"name": "synthetic-profile-α", "revision": 2},
        "sparse_plan": {},
    }
    manifest["binding"]["sources"] = [{"kind": "observations", "pin": "f" * 64}]
    profile_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{profile_pin}.json", manifest)
    report = inspect_snapshot(store, profile_pin, expected_schema=schema)
    assert report["profile"] == {
        "descriptor": {"name": "synthetic-profile-α", "revision": 2},
        "status": "declared_unverified",
    }
    with pytest.raises(ValueError, match="representation_inspection_source_store_required"):
        inspect_snapshot(store, profile_pin, expected_schema=schema, expected_profile="synthetic-profile-α")
    with pytest.raises(ValueError, match="representation_inspection_profile_authentication"):
        inspect_snapshot(
            store, profile_pin, expected_schema=schema,
            expected_profile="synthetic-profile-α", source_store=tmp_path / "missing-source",
        )


def test_schema_support_source_and_role_are_pinned_not_inferred(tmp_path):
    schema = _schema()
    store, pin = _persist(
        tmp_path, "pins", [_row(1, value=2)], schema=schema,
        sources=[{"kind": "synthetic", "pin": "e" * 64, "path": "synthetic/δ"}],
    )
    report = inspect_snapshot(store, pin, expected_schema=schema)
    assert report["source_pins"] == [{"kind": "synthetic", "pin": "e" * 64}]
    reordered = _schema(feature="different_count")
    with pytest.raises(ValueError, match="representation_inspection_snapshot_contract"):
        inspect_snapshot(store, pin, expected_schema=reordered)
    eval_store, eval_pin = _persist(
        tmp_path, "eval", [_row(1, value=2)], schema=schema, role="research_evaluation",
    )
    with pytest.raises(ValueError, match="representation_inspection_reserved_role"):
        inspect_snapshot(eval_store, eval_pin, expected_schema=schema)


@pytest.mark.parametrize("tamper", ["partition", "schema", "source_pin"])
def test_tampered_persisted_artifacts_fail_native_authentication(tmp_path, tamper):
    schema = _schema()
    store, pin = _persist(tmp_path, tamper, [_row(1, value=1)], schema=schema)
    if tamper == "partition":
        snapshot = Snapshot(store, pin)
        part, _ = snapshot.partition(0)
        with (part / "x.f64").open("ab") as stream:
            stream.write(b"tampered")
        message = "snapshot_contract|partition_contract|partition_count|partition"
    else:
        manifest = copy.deepcopy(Snapshot(store, pin).manifest)
        if tamper == "schema":
            manifest["decisions"] += 1
        else:
            manifest["binding"]["sources"][0]["pin"] = "c" * 64
        (store / "snapshots" / f"{pin}.json").write_text(json.dumps(manifest))
        message = "snapshot_contract"
    with pytest.raises(ValueError, match=f"representation_inspection_({message})"):
        inspect_snapshot(store, pin, expected_schema=schema)


def test_module_cli_reads_persisted_pin_and_preserves_large_cutoff_unicode(tmp_path):
    schema = _schema(feature="π prior", unit="events/秒")
    huge_cutoff = 10**36 + 17
    store, pin = _persist(
        tmp_path, "cli", [_row(1, value=1)], schema=schema, cutoff=huge_cutoff,
    )
    before = {
        path.relative_to(store).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in store.rglob("*") if path.is_file()
    }
    job = json.dumps({
        "store": str(store), "snapshot_pin": pin, "expected_schema": schema, "row_chunk": 1,
    }, ensure_ascii=False, separators=(",", ":"))
    done = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_inspection", "--job", job],
        check=False, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["cutoff_ns"] == huge_cutoff
    assert report["feature_columns"][0]["name"] == "π prior"
    assert report["schema_contract"]["features"][0]["unit"] == "events/秒"
    after = {
        path.relative_to(store).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in store.rglob("*") if path.is_file()
    }
    assert before == after
