"""Sealed synthetic snapshots exercise the public inspection and comparison APIs."""

import json
import math
import os
import shutil
import struct
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from memecoin_experience import observations, sparse
from memecoin_experience.representation_compatibility import analyze, describe_use
from memecoin_experience.representation_inspection import inspect_snapshot
from memecoin_experience.observation_adapters import from_continuous
from memecoin_experience.continuous import export
from memecoin_experience.storage import Snapshot, atomic_json, digest, object_path, seal_files
from memecoin_continuous.store import connect, ingest
from test_experience_candle_context_integration import _capture_piece, _capture_source, _sparse_plan


PROFILES = ("legacy-v1", "candle-morphology-v1", "candle-context-v1", "candle-volume-context-v1")


def _produce(tmp_path, profile):
    capture_root = tmp_path / "capture"
    capture_root.mkdir(parents=True, exist_ok=True)
    reference = _capture_source(capture_root, flat_prefix=3)
    obs_store = tmp_path / "observations"
    source_pin = from_continuous(reference, obs_store, role="train", profile=profile)
    source = observations.Source(obs_store, source_pin, role="train")
    plan = _sparse_plan()
    plan["context"] = 4
    snap_store = tmp_path / "snapshots"
    built = sparse.materialize(obs_store, source_pin, snap_store, plan=plan, profile=profile, chunk=7)
    expected_schema = sparse.schema(source, plan)
    return reference, obs_store, source_pin, snap_store, built["snapshot"], expected_schema


@pytest.mark.parametrize("profile", PROFILES)
def test_sealed_profile_inspection_reads_real_masks_and_authenticates_source(tmp_path, profile):
    reference, obs_store, source_pin, store, pin, expected = _produce(tmp_path, profile)
    before = deepcopy(expected)
    snapshot = Snapshot(store, pin, expected_schema=expected)
    report = inspect_snapshot(
        store, pin, expected_schema=expected, expected_profile=profile,
        source_store=obs_store, row_chunk=3,
    )
    assert expected == before
    assert report == inspect_snapshot(
        store, pin, expected_schema=expected, expected_profile=profile,
        source_store=obs_store, row_chunk=1,
    )
    replica = tmp_path / "replica"
    shutil.copytree(store, replica)
    assert report == inspect_snapshot(
        replica, pin, expected_schema=expected, expected_profile=profile,
        source_store=obs_store, row_chunk=11,
    )
    assert report["profile"]["status"] == "authenticated"
    assert report["profile"]["descriptor"]["name"] == profile
    assert report["lineage"]["source_truth"] == "declared_unverified"
    assert report["source_pins"] == [{"kind": "observations", "pin": source_pin}]
    assert report["availability"] == "historical_replay"
    assert report["role"] == "train"
    assert report["feature_columns"][0] == {
        "name": "value/close_usd", "denominator": 240, "observed": 234,
        "missing": 6, "zero": 0,
    }
    assert report["target_columns"][0]["denominator"] == 60
    assert report["target_columns"][0]["status_counts"] == {"censored": 1, "observed": 59}

    # Independently count values from persisted x.f64/y.f64; no mocked masks or arrays.
    fcounts = [dict(observed=0, missing=0, zero=0, positive_zero=0, negative_zero=0) for _ in expected["features"]]
    tcounts = [dict(observed=0, missing=0, zero=0, positive_zero=0, negative_zero=0) for _ in expected["targets"]]
    statuses = [dict() for _ in expected["targets"]]
    context, nf, nt = expected["context"], len(fcounts), len(tcounts)
    for i in range(len(snapshot.parts)):
        part, rows = snapshot.partition(i)
        x = struct.unpack(f"<{len(rows) * context * nf}d", (part / "x.f64").read_bytes())
        y = struct.unpack(f"<{len(rows) * nt}d", (part / "y.f64").read_bytes())
        for row_i, row in enumerate(rows):
            for col in range(nf):
                for frame in range(context):
                    value = x[(row_i * context + frame) * nf + col]
                    key = "missing" if math.isnan(value) else "observed"
                    fcounts[col][key] += 1
                    if key == "observed" and value == 0.0:
                        fcounts[col]["zero"] += 1
                        fcounts[col]["negative_zero" if math.copysign(1.0, value) < 0 else "positive_zero"] += 1
            for col, status in enumerate(row["target_status"]):
                value = y[row_i * nt + col]
                key = "missing" if math.isnan(value) else "observed"
                tcounts[col][key] += 1
                if key == "observed" and value == 0.0:
                    tcounts[col]["zero"] += 1
                    tcounts[col]["negative_zero" if math.copysign(1.0, value) < 0 else "positive_zero"] += 1
                statuses[col][status] = statuses[col].get(status, 0) + 1
    assert [c["observed"] + c["missing"] for c in fcounts] == [c["denominator"] for c in report["feature_columns"]]
    assert [(c["observed"], c["missing"], c["zero"]) for c in report["feature_columns"]] == [
        (c["observed"], c["missing"], c["zero"]) for c in fcounts
    ]
    assert [(c["observed"], c["missing"], c["zero"], c["status_counts"]) for c in report["target_columns"]] == [
        (c["observed"], c["missing"], c["zero"], dict(sorted(s.items())))
        for c, s in zip(tcounts, statuses)
    ]
    assert any(c["missing"] for c in report["feature_columns"])
    assert any(c["zero"] for c in report["target_columns"])
    assert report["feature_columns"][0]["missing"] > 0  # early rows have incomplete context
    assert "observed" in report["target_columns"][0]["status_counts"]
    assert "censored" in report["target_columns"][0]["status_counts"]
    assert all(c["zero"] == c["positive_zero"] + c["negative_zero"] for c in fcounts)
    assert all(c["zero"] == c["positive_zero"] + c["negative_zero"] for c in tcounts)

    wrong_profile = "candle-context-v1" if profile != "candle-context-v1" else "legacy-v1"
    wrong_source_store = tmp_path / "wrong-source"
    from_continuous(reference, wrong_source_store, role="train", profile=wrong_profile)
    with pytest.raises(ValueError, match="profile_authentication"):
        inspect_snapshot(store, pin, expected_schema=expected, expected_profile=profile, source_store=wrong_source_store)
    with pytest.raises(ValueError, match="profile_name_mismatch"):
        inspect_snapshot(store, pin, expected_schema=expected, expected_profile=wrong_profile, source_store=obs_store)
    with pytest.raises(ValueError, match="source_store_required"):
        inspect_snapshot(store, pin, expected_schema=expected, expected_profile=profile)
    altered = deepcopy(expected)
    altered["features"] = list(reversed(altered["features"]))
    with pytest.raises(ValueError, match="snapshot_contract"):
        inspect_snapshot(store, pin, expected_schema=altered)
    with pytest.raises(ValueError, match="snapshot_contract"):
        inspect_snapshot(store, "f" * 64, expected_schema=expected)


def _write_manifest_variant(store, pin, edit):
    manifest = deepcopy(Snapshot(store, pin).manifest)
    edit(manifest)
    changed_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{changed_pin}.json", manifest)
    return changed_pin


def test_profile_full_descriptor_role_and_cutoff_are_authenticated(tmp_path):
    _, source_store, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")

    def alter_profile(manifest):
        descriptor = manifest["binding"]["selection"]["observation_profile"]
        descriptor["features"][0]["unit"] += "/tampered"

    changed_pin = _write_manifest_variant(store, pin, alter_profile)
    with pytest.raises(ValueError, match="profile_binding_mismatch"):
        inspect_snapshot(
            store, changed_pin, expected_schema=schema, expected_profile="candle-context-v1",
            source_store=source_store,
        )

    changed_cutoff_pin = _write_manifest_variant(
        store, pin,
        lambda manifest: manifest["binding"].update(
            cutoff_ns=manifest["binding"]["cutoff_ns"] + 1
        ),
    )
    with pytest.raises(ValueError, match="profile_cutoff_mismatch"):
        inspect_snapshot(
            store, changed_cutoff_pin, expected_schema=schema,
            expected_profile="candle-context-v1", source_store=source_store,
        )

    reserved_pin = _write_manifest_variant(
        store, pin, lambda manifest: manifest["binding"].update(role="research_evaluation")
    )
    with pytest.raises(ValueError, match="reserved_role"):
        inspect_snapshot(store, reserved_pin, expected_schema=schema)

    invalid_clock_pin = _write_manifest_variant(
        store, pin, lambda manifest: manifest["binding"].update(cutoff_ns=-1)
    )
    with pytest.raises(ValueError, match="cutoff"):
        inspect_snapshot(store, invalid_clock_pin, expected_schema=schema)


def test_empty_snapshot_has_zero_support_denominators(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")

    def empty(manifest):
        manifest["partitions"] = []
        manifest["decisions"] = 0
        manifest["target_statuses"] = {}

    empty_pin = _write_manifest_variant(store, pin, empty)
    report = inspect_snapshot(store, empty_pin, expected_schema=schema)
    assert report["rows"] == 0
    assert all(column["denominator"] == 0 for column in report["feature_columns"])
    assert all(column["denominator"] == 0 for column in report["target_columns"])


def test_gapped_partial_history_separates_missing_future_pending_and_censored(tmp_path):
    capture, birth = _capture_piece(tmp_path / "capture", [0, 1, 3, 4], 310000 * 10**9)
    index = tmp_path / "continuous.sqlite"
    with connect(index) as db:
        ingest(db, capture, birth["pool"])
    source_plan = dict(
        role="train", cutoff_ns=320000 * 10**9, start_s=300000, end_s=318000,
        selection="sealed partial-history status regression",
        pools=[{key: birth[key] for key in ("pool", "base_mint", "quote_mint")}],
    )
    exported = export(index, tmp_path / "continuous", source_plan)
    reference = dict(kind="continuous", path=str(tmp_path / "continuous"), pin=exported["pin"])
    source_store = tmp_path / "observations"
    source_pin = from_continuous(reference, source_store, role="train", profile="candle-context-v1")
    plan = _sparse_plan()
    plan["context"] = 4
    plan["targets"].append({
        "name": "long_horizon_return", "kind": "endpoint_log_return",
        "horizon_ns": 17800 * 10**9, "feature": "close_usd",
    })
    plan["targets"].append({
        "name": "pending_horizon_return", "kind": "endpoint_log_return",
        "horizon_ns": 20000 * 10**9, "feature": "close_usd",
    })
    snapshot_store = tmp_path / "snapshots"
    built = sparse.materialize(
        source_store, source_pin, snapshot_store, plan=plan,
        profile="candle-context-v1", chunk=2,
    )
    schema = sparse.schema(observations.Source(source_store, source_pin, role="train"), plan)
    report = inspect_snapshot(
        snapshot_store, built["snapshot"], expected_schema=schema,
        expected_profile="candle-context-v1", source_store=source_store,
    )
    assert report["rows"] == 4
    assert report["feature_columns"][0] == {
        "name": "value/close_usd", "denominator": 16, "observed": 10,
        "missing": 6, "zero": 0,
    }
    assert report["target_columns"][0]["status_counts"] == {"missing_future": 2, "observed": 2}
    assert report["target_columns"][0]["denominator"] == 4
    assert report["target_columns"][1]["status_counts"] == {"censored": 4}
    assert report["target_columns"][1]["denominator"] == 4
    assert report["target_columns"][2]["status_counts"] == {"pending": 4}
    assert report["target_columns"][2]["denominator"] == 4


def test_malformed_source_reference_fails_in_inspector_and_public_cli(tmp_path):
    _, source_store, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    malformed_pin = _write_manifest_variant(
        store, pin,
        lambda manifest: manifest["binding"].update(sources=["not-a-source-object"]),
    )
    with pytest.raises(ValueError, match="representation_inspection_source_reference"):
        inspect_snapshot(
            store, malformed_pin, expected_schema=schema,
            expected_profile="candle-context-v1", source_store=source_store,
        )

    job = {
        "store": str(store), "snapshot_pin": malformed_pin,
        "expected_schema": schema, "expected_profile": "candle-context-v1",
        "source_store": str(source_store),
    }
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1] / "src"))
    ran = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_inspection", "--job", json.dumps(job)],
        capture_output=True, text=True, env=env, timeout=20,
    )
    assert ran.returncode == 2
    assert len(ran.stderr) < 2048
    assert "Traceback" not in ran.stderr
    assert json.loads(ran.stderr) == {"error": "representation_inspection_source_reference"}


def test_persisted_positive_and_negative_zero_count_as_observed(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    snapshot = Snapshot(store, pin)
    before = inspect_snapshot(store, pin, expected_schema=schema)
    part, _ = snapshot.partition(0)
    features = len(schema["features"])
    raw = bytearray((part / "x.f64").read_bytes())
    values = struct.unpack(f"<{len(raw) // 8}d", raw)
    positions = [
        index for index, value in enumerate(values)
        if index % features == 0 and math.isfinite(value) and value != 0.0
    ][:2]
    assert len(positions) == 2
    struct.pack_into("<d", raw, positions[0] * 8, -0.0)
    struct.pack_into("<d", raw, positions[1] * 8, 0.0)
    (part / "x.f64").write_bytes(raw)
    (part / "manifest.json").unlink()
    changed_part_pin = seal_files(part)
    replacement = object_path(store, changed_part_pin)
    replacement.parent.mkdir(parents=True, exist_ok=True)
    part.rename(replacement)
    manifest = deepcopy(snapshot.manifest)
    manifest["partitions"][0]["pin"] = changed_part_pin
    changed_snapshot_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{changed_snapshot_pin}.json", manifest)
    after = inspect_snapshot(store, changed_snapshot_pin, expected_schema=schema)
    new_part, _ = Snapshot(store, changed_snapshot_pin).partition(0)
    values_after = struct.unpack(f"<{len(raw) // 8}d", (new_part / "x.f64").read_bytes())
    assert [math.copysign(1.0, values_after[index]) for index in positions] == [-1.0, 1.0]
    assert after["feature_columns"][0]["observed"] == before["feature_columns"][0]["observed"]
    assert after["feature_columns"][0]["zero"] == before["feature_columns"][0]["zero"] + 2


def test_compatibility_uses_explicit_ordered_contract_and_keeps_declared_status(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    report = inspect_snapshot(store, pin, expected_schema=schema)
    use = {
        "schema": schema,
        "role": "train",
        "cutoff_ns": Snapshot(store, pin).manifest["binding"]["cutoff_ns"],
        "snapshot_pin": pin,
        "profile": Snapshot(store, pin).manifest["binding"]["selection"]["observation_profile"],
        "dependency_semantics": "historical replay; exact endpoint labels",
    }
    declared = describe_use(use)
    assert declared["feature_count"] == len(report["feature_columns"])
    assert declared["verification_status"] == "declared_only"
    same = analyze({"left": use, "right": deepcopy(use)})
    assert same["compatible"] is True
    reordered = deepcopy(use)
    reordered["schema"]["features"] = list(reversed(reordered["schema"]["features"]))
    diff = analyze({"left": use, "right": reordered})
    assert "feature_order_mismatch" in diff["reasons"]
    cutoff_change = deepcopy(use)
    cutoff_change["cutoff_ns"] += 1
    cutoff_change["dependency_semantics"] = "different declared dependency rule"
    diff = analyze({"left": use, "right": cutoff_change})
    assert diff["reasons"] == ["cutoff_mismatch", "dependency_semantics_mismatch"]


@pytest.mark.parametrize("defect", ["target_mask", "feature_infinity"])
def test_resealed_malformed_partition_fails_for_semantic_defect(tmp_path, defect):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    snapshot = Snapshot(store, pin)
    part_index = 0
    part, rows = snapshot.partition(part_index)
    if defect == "target_mask":
        nt = len(schema["targets"])
        candidate = next((
            (index, *snapshot.partition(index))
            for index in range(len(snapshot.parts))
            if any(row["target_status"][0] != "observed" for row in snapshot.partition(index)[1])
        ), None)
        assert candidate is not None
        part_index, part, rows = candidate
        y = bytearray((part / "y.f64").read_bytes())
        row_index = next(i for i, row in enumerate(rows) if row["target_status"][0] != "observed")
        struct.pack_into("<d", y, row_index * nt * 8, 0.0)
        (part / "y.f64").write_bytes(y)
        expected_reason = "target_mask_mismatch"
    else:
        x = bytearray((part / "x.f64").read_bytes())
        struct.pack_into("<d", x, 0, float("inf"))
        (part / "x.f64").write_bytes(x)
        expected_reason = "feature_infinity"
    (part / "manifest.json").unlink()
    replacement_part_pin = seal_files(part)
    replacement = object_path(store, replacement_part_pin)
    replacement.parent.mkdir(parents=True, exist_ok=True)
    part.rename(replacement)
    manifest = deepcopy(snapshot.manifest)
    manifest["partitions"][part_index]["pin"] = replacement_part_pin
    replacement_snapshot_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{replacement_snapshot_pin}.json", manifest)
    with pytest.raises(ValueError, match=f"representation_inspection_{expected_reason}"):
        inspect_snapshot(store, replacement_snapshot_pin, expected_schema=schema)


def test_resealed_non_object_partition_row_is_bounded_in_api_and_public_cli(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    snapshot = Snapshot(store, pin)
    part_index = 0
    part, _ = snapshot.partition(part_index)
    rows_path = part / "rows.jsonl"
    records = rows_path.read_text().splitlines()
    assert records
    records[0] = "[]"
    rows_path.write_text("\n".join(records) + "\n")

    (part / "manifest.json").unlink()
    replacement_part_pin = seal_files(part)
    replacement = object_path(store, replacement_part_pin)
    replacement.parent.mkdir(parents=True, exist_ok=True)
    part.rename(replacement)
    manifest = deepcopy(snapshot.manifest)
    manifest["partitions"][part_index]["pin"] = replacement_part_pin
    replacement_snapshot_pin = digest(manifest)
    atomic_json(store / "snapshots" / f"{replacement_snapshot_pin}.json", manifest)

    with pytest.raises(ValueError, match="representation_inspection_partition_contract"):
        inspect_snapshot(store, replacement_snapshot_pin, expected_schema=schema)

    job = {
        "store": str(store), "snapshot_pin": replacement_snapshot_pin,
        "expected_schema": schema,
    }
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1] / "src"))
    ran = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_inspection", "--job", json.dumps(job)],
        capture_output=True, text=True, env=env, timeout=20,
    )
    assert ran.returncode == 2
    assert len(ran.stderr) < 2048
    assert "Traceback" not in ran.stderr
    assert json.loads(ran.stderr) == {"error": "representation_inspection_partition_contract"}


def test_public_module_clis_are_explicit_bounded_and_do_not_import_models(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path / "sealed", "legacy-v1")
    snapshot = Snapshot(store, pin)
    use = {
        "schema": schema, "role": "train", "cutoff_ns": snapshot.manifest["binding"]["cutoff_ns"],
        "snapshot_pin": pin, "profile": None, "dependency_semantics": "historical replay",
    }
    jobs = {
        "memecoin_experience.representation_inspection": {
            "store": str(store), "snapshot_pin": pin, "expected_schema": schema,
        },
        "memecoin_experience.representation_compatibility": {"left": use, "right": deepcopy(use)},
    }
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1] / "src"))
    for module, job in jobs.items():
        path = tmp_path / (module.rsplit(".", 1)[-1] + ".json")
        path.write_text(json.dumps(job))
        job_arg = json.dumps(job) if module.endswith("representation_inspection") else str(path)
        ran = subprocess.run(
            [sys.executable, "-m", module, "--job", job_arg],
            capture_output=True, text=True, env=env, timeout=20,
        )
        assert ran.returncode == 0, ran.stderr
        assert json.loads(ran.stdout)["schema"].endswith("-v1")
        bad_arg = "{" if module.endswith("representation_inspection") else str(tmp_path / "absent.json")
        bad = subprocess.run(
            [sys.executable, "-m", module, "--job", bad_arg],
            capture_output=True, text=True, env=env, timeout=20,
        )
        assert bad.returncode != 0
        assert len(bad.stderr) < 2048
        assert "Traceback" not in bad.stderr

    guard = subprocess.run([
        sys.executable, "-c",
        "import sys; import memecoin_experience.representation_inspection, memecoin_experience.representation_compatibility; "
        "blocked=('memecoin_experience.models','memecoin_experience.learning','memecoin_experience.pipeline',"
        "'memecoin_experience.predict','torch'); "
        "assert not any(x == blocked_name or x.startswith(blocked_name + '.') for x in sys.modules for blocked_name in blocked)",
    ], capture_output=True, text=True, env=env, timeout=20)
    assert guard.returncode == 0, guard.stderr


def test_compatibility_cli_bounds_malformed_profile_errors(tmp_path):
    _, _, _, store, pin, schema = _produce(tmp_path, "candle-context-v1")
    snapshot = Snapshot(store, pin)
    use = {
        "schema": schema,
        "role": "train",
        "cutoff_ns": snapshot.manifest["binding"]["cutoff_ns"],
        "snapshot_pin": pin,
        "profile": deepcopy(snapshot.manifest["binding"]["selection"]["observation_profile"]),
        "dependency_semantics": "historical replay",
    }
    use["profile"]["availability"] = []
    path = tmp_path / "malformed-profile.json"
    path.write_text(json.dumps({"left": use, "right": deepcopy(use)}))
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).parents[1] / "src"))
    ran = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_compatibility", "--job", str(path)],
        capture_output=True, text=True, env=env, timeout=20,
    )
    assert ran.returncode == 2
    assert len(ran.stderr) < 2048
    assert "Traceback" not in ran.stderr
    assert json.loads(ran.stderr)["error"] == "representation_profile"
