"""Independent adversarial checks for the sealed temporal candidate API."""

from __future__ import annotations

import hashlib
import json

import pytest

from memecoin_experience import coordinate_samples
from memecoin_experience.temporal_snapshot_binding import analyze, analyze_artifacts
from temporal_snapshot_challenge_fixture import build_challenge


def _rehash(evidence):
    body = {key: value for key, value in evidence.items() if key != "content_sha256"}
    evidence["content_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode()).hexdigest()


def test_hand_enumerated_conflicts_keep_segment_provenance_and_population(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    report = analyze_artifacts(request)
    persisted_ids = request["review"]["snapshot"]["row_ids"]
    train_index, test_index = persisted_ids.index("train-A"), persisted_ids.index("test-B")

    # Hand-derived from persisted coordinates: train [0,2)×[8,9) intersects
    # test-B [1,3)×[8,10) in exactly two segment pairs. Test-gap [4,5) is
    # inside the invented [0,9) hull, but intersects neither train segment.
    # [8,9) only touches test-C [9,10); [20,22) only touches B's [22,24);
    # C's [15,18) target is disjoint from A's [20,22).
    assert len(report["conflicts"]) == 2
    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in report["conflicts"]} == {("train-A", "test-B", "overlap")}
    segments = {item["segment_id"]: item for item in report["mapping"]["segments"]}
    provenance_pairs = {
        (segments[item["train_segment"]]["source_path"],
         segments[item["test_segment"]]["source_path"],
         segments[item["train_segment"]]["start_coordinate"],
         segments[item["train_segment"]]["end_coordinate_exclusive"],
         segments[item["test_segment"]]["start_coordinate"],
         segments[item["test_segment"]]["end_coordinate_exclusive"])
        for item in report["conflicts"]
    }
    assert provenance_pairs == {
        (f"rows[{train_index}].input_dependencies[0]", f"rows[{test_index}].input_dependencies[0]", 0, 2, 1, 3),
        (f"rows[{train_index}].input_dependencies[1]", f"rows[{test_index}].input_dependencies[1]", 8, 9, 8, 10),
    }

    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in report["partial_conflicts"]} == {("train-A", "pending-D", "overlap")}
    account = report["row_accounting"]
    assert account["eligible"] == ["test-B", "test-C", "test-gap", "train-A"]
    assert account["conflicting"] == ["train-A"]
    assert account["unknown"] == ["pending-D", "validation-E"]
    assert account["unassigned"] == ["unassigned-F"]
    assert account["excluded"] == ["excluded-G"]
    counts = account["counts"]
    assert counts["eligible"] + counts["unknown"] + counts["unassigned"] + counts["excluded"] == counts["snapshot_rows"] == 8
    assert counts["conflicting"] == 1 <= counts["eligible"]
    assert report["mapping"]["rows"]["validation-E"]["unknown_reasons"] == ["unsupported_role"]
    assert report["mapping"]["rows"]["pending-D"]["unknown_reasons"] == ["target_status_pending"]
    assert report["verification"] == {"snapshot_membership": "strict_reader_verified",
                                       "assignments": "declared", "embargo": "declared"}


def test_domain_and_utc_clock_facts_never_replace_native_coordinates(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    baseline = analyze_artifacts(request)
    evidence = baseline["snapshot_evidence"]
    row = next(row for row in evidence["rows"] if row["id"] == "train-A")
    assert row["decision_ns"] == 9_009
    assert row["input_available_ns"] == 9_109
    mapped = baseline["mapping"]["rows"]["train-A"]
    assert mapped["clock_facts"]["decision_ns"] == 9_009
    assert mapped["clock_facts"]["input_available_ns"] == 9_109
    assert all("_ns" not in key for segment in baseline["mapping"]["segments"]
               for key in ("start_coordinate", "end_coordinate_exclusive"))

    # Changing only persisted availability-clock metadata (and its evidence
    # digest) must not shift native SLOT_DOMAIN conflict results.
    supplied = json.loads(json.dumps(evidence))
    next(row for row in supplied["rows"] if row["id"] == "train-A")["decision_ns"] = 999_999
    _rehash(supplied)
    altered = analyze({"snapshot_evidence": supplied, "review": request["review"], "embargo": 0})
    assert altered["conflicts"] == baseline["conflicts"]
    assert altered["mapping"]["rows"]["train-A"]["clock_facts"]["decision_ns"] == 999_999

    other = {"version": "typed-coordinate-domain-v1", "name": "unrelated-clock",
             "network": "synthetic", "kind": "native", "unit": "tick"}
    pin = coordinate_samples.digest(other)
    contract = supplied["binding"]["contract"]
    contract["coordinate_domain"] = other
    contract["coordinate_domain_pin"] = pin
    contract["coordinate_domains"] = [{"descriptor": other, "pin": pin}]
    _rehash(supplied)
    unsupported = analyze({"snapshot_evidence": supplied, "review": request["review"], "embargo": 0})
    assert unsupported["conflicts"] == []
    assert unsupported["row_accounting"]["eligible"] == []
    assert set(unsupported["row_accounting"]["unknown"]) == {
        "pending-D", "test-B", "test-C", "test-gap", "train-A", "validation-E"}
    assert unsupported["row_accounting"]["unassigned"] == ["unassigned-F"]
    assert unsupported["row_accounting"]["excluded"] == ["excluded-G"]
    assert unsupported["mapping"]["rows"]["train-A"]["unknown_reasons"] == ["unsupported_coordinate_domain"]


@pytest.mark.parametrize("legacy_schema", ["brain-experience-v1", "brain-experience-v2"])
def test_legacy_interval_artifacts_remain_unknown(tmp_path, legacy_schema):
    _snapshot, review, request = build_challenge(tmp_path)
    evidence = analyze_artifacts(request)["snapshot_evidence"]
    evidence["binding"]["contract"]["schema"] = legacy_schema
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    assert report["conflicts"] == []
    assert report["row_accounting"]["eligible"] == []
    assert report["row_accounting"]["unknown"] == [
        "pending-D", "test-B", "test-C", "test-gap", "train-A", "validation-E"]
    assert report["row_accounting"]["unassigned"] == ["unassigned-F"]
    assert report["row_accounting"]["excluded"] == ["excluded-G"]
    assert all("unsupported_schema_or_sample_contract" in row["unknown_reasons"]
               for row in report["mapping"]["rows"].values())


def test_strict_reader_rejects_sealed_object_tamper_and_wrong_role(tmp_path):
    snapshot, _review, request = build_challenge(tmp_path)
    store_files = sorted(snapshot.store.rglob("rows.jsonl"))
    assert store_files
    target = store_files[0]
    original = target.read_bytes()
    try:
        target.write_bytes(original + b"tamper")
        with pytest.raises((ValueError, OSError)):
            analyze_artifacts(request)
    finally:
        target.write_bytes(original)
    wrong_role = json.loads(json.dumps(request))
    wrong_role["snapshot_ref"]["role"] = "validation"
    with pytest.raises((ValueError, OSError)):
        analyze_artifacts(wrong_role)


def test_out_of_range_extent_is_unknown_without_truncation(tmp_path):
    _snapshot, review, request = build_challenge(tmp_path)
    evidence = analyze_artifacts(request)["snapshot_evidence"]
    row = next(row for row in evidence["rows"] if row["id"] == "train-A")
    row["target_windows"][0]["start_coordinate"] = 1_000_000_000_000
    row["target_windows"][0]["end_coordinate_exclusive"] = 1_000_000_000_001
    row["target_windows"][0]["maturity_coordinate_exclusive"] = 1_000_000_000_001
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    assert "train-A" in report["row_accounting"]["unknown"]
    assert "extent_out_of_supported_bounds" in report["mapping"]["rows"]["train-A"]["unknown_reasons"]
    assert all(segment["end_coordinate_exclusive"] <= 1_000_000_000_000
               for segment in report["mapping"]["segments"])


@pytest.mark.parametrize("status", ["masked", "lower_bound", "unknown"])
def test_masked_lower_bound_and_unknown_targets_never_become_complete(tmp_path, status):
    _snapshot, review, request = build_challenge(tmp_path)
    evidence = analyze_artifacts(request)["snapshot_evidence"]
    row = next(row for row in evidence["rows"] if row["id"] == "test-B")
    row["target_status"] = [status]
    row["targets"] = [None]
    row["target_available_ns"] = [None]
    row["target_details"] = [{"declared_state": status}]
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    assert "test-B" in report["row_accounting"]["unknown"]
    assert report["mapping"]["rows"]["test-B"]["unknown_reasons"] == [f"target_status_{status}"]
    assert report["mapping"]["rows"]["test-B"]["targets"][0]["details"] == {"declared_state": status}


def test_mixed_dependency_domain_preserves_partial_evidence_without_eligibility(tmp_path):
    _snapshot, review, request = build_challenge(tmp_path)
    evidence = analyze_artifacts(request)["snapshot_evidence"]
    row = next(row for row in evidence["rows"] if row["id"] == "train-A")
    row["input_dependencies"][0]["domain_pin"] = "f" * 64
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    assert "train-A" in report["row_accounting"]["unknown"]
    assert "train-A" not in report["row_accounting"]["eligible"]
    assert not any(item["train_row_id"] == "train-A" for item in report["conflicts"])
    # The second independently pinned dependency still gives partial evidence;
    # it cannot upgrade the malformed row into a complete audit.
    assert any(item["train_row_id"] == "train-A" and item["test_row_id"] == "test-B"
               for item in report["partial_conflicts"])


def test_review_identity_mismatch_and_snapshot_denominator_tamper_fail_closed(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    wrong_pin = json.loads(json.dumps(request))
    wrong_pin["review"]["snapshot"]["snapshot_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        analyze_artifacts(wrong_pin)

    supplied = analyze_artifacts(request)["snapshot_evidence"]
    supplied["snapshot"]["row_ids"].pop()
    _rehash(supplied)
    with pytest.raises(ValueError):
        analyze({"snapshot_evidence": supplied, "review": request["review"], "embargo": 0})


def test_embargo_uses_post_test_exclusive_boundary(tmp_path):
    # At embargo 1 the train dependency [3,4) is excluded by [1,3)'s
    # post-test interval; [3,4) should conflict. [4,5) is exactly the open
    # upper boundary and clear.
    from temporal_snapshot_challenge_fixture import _row
    from memecoin_experience import coordinate_samples
    from memecoin_experience.storage import Snapshot, build

    root = tmp_path / "embargo"
    root.mkdir()
    rows = [_row("test", 2, [(1, 2)], (8, 9)),
            _row("train-near", 3, [(2, 3)], (10, 11)),
            _row("train-boundary", 4, [(3, 4)], (12, 13))]
    built = build(root / "store", rows,
                  sources=[{"kind": "synthetic", "pin": hashlib.sha256(b"embargo").hexdigest()}],
                  cutoff=100_000, schema=coordinate_samples.schema(
                      context=1, features=[{"name": "x", "unit": "slots", "modality": "process"}],
                      targets=[{"name": "y", "unit": "events", "kind": "observed_process_count@1slots"}],
                      availability="historical_replay"))
    snapshot = Snapshot(root / "store", built["snapshot"])
    ids = sorted(row["id"] for i in range(len(snapshot.parts)) for row in snapshot.partition(i)[1])
    review = {"snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin, "row_ids": ids},
              "decisions": [{"row_id": rid, "group_id": rid, "disposition": "included"} for rid in ids],
              "assignments": [{"group_id": "test", "split": "test"},
                              {"group_id": "train-near", "split": "train"},
                              {"group_id": "train-boundary", "split": "train"}],
              "split_plan": {"plan_id": "embargo", "plan_sha256": "b" * 64,
                             "declared_splits": ["train", "test"]},
              "strata": [], "row_strata": []}
    result = analyze_artifacts({"snapshot_ref": {"store": str(snapshot.store), "pin": snapshot.pin,
                                                "role": "train", "sources": []},
                               "review": review, "embargo": 1})
    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in result["conflicts"]} == {("train-near", "test", "embargo")}
