"""Adversarial checks across native sealed producers, reader, and split API."""

import hashlib
import json

import pytest

from memecoin_experience.snapshot_evidence import read
from memecoin_experience.split_review import analyze_artifacts
from memecoin_experience.split_snapshot_binding import analyze as analyze_supplied
from experience_sealed_fixtures import references, relocated, review_for, sealed_artifacts, tree_sha256


def _pin(store, pin):
    return store / "objects" / pin[:2] / pin


def test_native_producers_reader_api_repeat_and_relocation_preserve_logical_identity(tmp_path):
    source, snapshot, produced, checked = sealed_artifacts(tmp_path / "native")
    assert produced and checked
    ref = references(source, snapshot)
    before = tree_sha256(source.store), tree_sha256(snapshot.store)
    evidence_a = read(ref)
    result_a = analyze_artifacts(dict(snapshot_ref=ref, review=review_for(snapshot)))
    result_b = analyze_artifacts(dict(snapshot_ref=ref, review=review_for(snapshot)))
    assert evidence_a == read(ref)
    assert result_a == result_b
    assert result_a["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert result_a["review"]["status"] == "available"
    moved_source, moved_snapshot = relocated(source, snapshot, tmp_path / "moved")
    moved = analyze_artifacts(dict(snapshot_ref=references(moved_source, moved_snapshot), review=review_for(moved_snapshot)))
    assert moved["content_sha256"] == result_a["content_sha256"]
    assert (tree_sha256(source.store), tree_sha256(snapshot.store)) == before


def test_supplied_hashes_never_claim_strict_read_verification(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    evidence = read(references(source, snapshot))
    supplied = analyze_supplied(dict(snapshot_evidence=evidence, review=review_for(snapshot)))
    assert supplied["verification"]["snapshot_membership"] == "supplied"
    evidence["verification"] = {"snapshot_membership": "verified"}
    body = {k: v for k, v in evidence.items() if k != "content_sha256"}
    evidence["content_sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    result = analyze_supplied(dict(snapshot_evidence=evidence, review=review_for(snapshot)))
    assert result["verification"]["snapshot_membership"] == "supplied"


@pytest.mark.parametrize("change,reason", [
    ("pin", "snapshot_pin_mismatch"), ("row", "snapshot_row_set_mismatch"),
    ("duplicate", "snapshot_row_set_mismatch"),
])
def test_wrong_pin_and_row_identity_are_rejected(tmp_path, change, reason):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    review = review_for(snapshot)
    if change == "pin":
        review["snapshot"]["snapshot_id"] = "f" * 64
    elif change == "row":
        review["snapshot"]["row_ids"][0] = "forged-row"
    else:
        review["snapshot"]["row_ids"].append(review["snapshot"]["row_ids"][0])
    with pytest.raises(ValueError, match=reason):
        analyze_artifacts(dict(snapshot_ref=references(source, snapshot), review=review))


def test_missing_decisions_and_assignments_keep_truthful_denominators(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    review = review_for(snapshot)
    review["decisions"].pop()
    review["assignments"] = review["assignments"][:-1]
    result = analyze_artifacts(dict(snapshot_ref=references(source, snapshot), review=review))
    counts = result["row_accounting"]["counts"]
    assert sum(counts[key] for key in ("assigned", "unassigned", "excluded", "unknown")) == counts["snapshot_rows"]
    assert counts["unknown"] == 1
    assert counts["unassigned"] == 0
    assert result["review"]["reason"] == "incomplete_decisions"
    assert result["review_declarations"]["decisions"] == review["decisions"]


def test_included_group_without_assignment_is_counted_unassigned(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    review = review_for(snapshot)
    review["assignments"] = review["assignments"][:-1]
    result = analyze_artifacts(dict(snapshot_ref=references(source, snapshot), review=review))
    counts = result["row_accounting"]["counts"]
    assert counts["unassigned"] == 1
    assert counts["unknown"] == 0
    assert result["review"]["reason"] == "incomplete_assignments"


def test_source_and_snapshot_object_tamper_falsify_artifact_api(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    request = dict(snapshot_ref=references(source, snapshot), review=review_for(snapshot))
    for root, pin, name in ((snapshot.store, snapshot.parts[0]["pin"], "rows.jsonl"),
                            (source.store, source.parts[0]["pin"], "facts.jsonl")):
        target = _pin(root, pin) / name
        original = target.read_bytes()
        target.write_bytes(original + b" ")
        with pytest.raises(ValueError):
            analyze_artifacts(request)
        target.write_bytes(original)
    manifest = snapshot.store / "snapshots" / f"{snapshot.pin}.json"
    original = manifest.read_bytes()
    tampered = json.loads(original)
    tampered["input_records"] += 1
    manifest.write_text(json.dumps(tampered))
    with pytest.raises(ValueError):
        analyze_artifacts(request)
    manifest.write_bytes(original)


def test_source_manifest_tamper_and_wrong_source_pin_are_rejected(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    request = dict(snapshot_ref=references(source, snapshot), review=review_for(snapshot))
    source_manifest = source.store / "observation-sources" / f"{source.pin}.json"
    original = source_manifest.read_bytes()
    changed = json.loads(original)
    changed["records"] += 1
    source_manifest.write_text(json.dumps(changed))
    with pytest.raises(ValueError):
        analyze_artifacts(request)
    source_manifest.write_bytes(original)

    bad_ref = references(source, snapshot)
    bad_ref["sources"][0]["pin"] = "f" * 64
    with pytest.raises(ValueError):
        analyze_artifacts(dict(snapshot_ref=bad_ref, review=review_for(snapshot)))


def test_missing_source_ancestry_stays_unresolved(tmp_path):
    source, snapshot, *_ = sealed_artifacts(tmp_path)
    result = read(dict(store=snapshot.store, pin=snapshot.pin, role="train", sources=[]))
    assert result["sources"][0]["status"] == "unresolved_missing_reference"


def test_empty_snapshot_is_valid_and_empty_population_remains_explicit(tmp_path):
    from test_experience_historical_snapshot_reader import artifact
    from memecoin_experience.storage import Snapshot, digest
    store, pin = artifact(tmp_path / "empty")
    path = store / "snapshots" / f"{pin}.json"
    manifest = json.loads(path.read_text())
    manifest.update(partitions=[], decisions=0, target_statuses={}, input_records=0)
    empty_pin = digest(manifest)
    (store / "snapshots" / f"{empty_pin}.json").write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
    snapshot = Snapshot(store, empty_pin)
    evidence = read(dict(store=store, pin=empty_pin, role="train", sources=[]))
    from test_experience_split_review_population import PLAN
    review = dict(snapshot=dict(snapshot_id=empty_pin, snapshot_sha256=empty_pin, row_ids=[]), decisions=[], assignments=[],
                  split_plan=PLAN, strata=[], row_strata=[])
    result = analyze_supplied(dict(snapshot_evidence=evidence, review=review))
    assert result["row_accounting"]["counts"] == dict(assigned=0, unassigned=0, excluded=0, unknown=0, snapshot_rows=0)
