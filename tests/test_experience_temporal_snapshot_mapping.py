import hashlib
import json

import pytest

from memecoin_experience import coordinate_samples, snapshot_evidence
from memecoin_experience.storage import build
from memecoin_experience.temporal_snapshot_binding import analyze, analyze_artifacts


def _schema():
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "prior", "unit": "events", "modality": "process"}],
        targets=[{"name": "next", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )


def _row(name, coordinate, dependency, target, *, status="exact"):
    pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    return {
        "id": name,
        "pool": "synthetic/pool",
        "origin": {"domain_pin": pin, "coordinate": coordinate, "position": []},
        "decision_ns": None,
        "input_dependencies": [{
            "artifact_sha": hashlib.sha256((name + "/input").encode()).hexdigest(),
            "domain_pin": pin,
            "start_coordinate": dependency[0],
            "end_coordinate_exclusive": dependency[1],
            "available_ns": 1,
        }],
        "input_available_ns": 1,
        "values": [[1.0]],
        "targets": [1 if status == "exact" else None],
        "target_status": [status],
        "target_windows": [{
            "domain_pin": pin,
            "start_coordinate": target[0],
            "end_coordinate_exclusive": target[1],
            "maturity_coordinate_exclusive": target[1],
            "completion_status": "complete" if status == "exact" else "unknown" if status == "pending" else "incomplete",
            "completion_evidence": [hashlib.sha256((name + "/target").encode()).hexdigest()] if status == "exact" else [],
            "support_reasons": [] if status == "exact" else ["partial_support"],
        }],
        "target_available_ns": [1 if status == "exact" else None],
        "target_details": [{}],
        "provenance": [hashlib.sha256((name + "/source").encode()).hexdigest()],
    }


def _review(evidence, splits):
    ids = evidence["snapshot"]["row_ids"]
    return {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"], "row_ids": ids},
        "decisions": [{"row_id": row_id, "group_id": row_id, "disposition": "included"} for row_id in ids],
        "assignments": [{"group_id": row_id, "split": splits[row_id]} for row_id in ids],
        "split_plan": {"plan_id": "synthetic", "plan_sha256": "a" * 64,
                       "declared_splits": ["train", "test"]},
        "strata": [],
        "row_strata": [],
    }


def _sealed(tmp_path, rows):
    schema = _schema()
    built = build(tmp_path / "store", rows,
                  sources=[{"kind": "synthetic", "pin": "e" * 64}],
                  cutoff=100, schema=schema)
    ref = {"store": str(tmp_path / "store"), "pin": built["snapshot"],
           "role": "train", "sources": []}
    return ref, snapshot_evidence.read(ref)


def _rehash(evidence):
    body = {key: value for key, value in evidence.items() if key != "content_sha256"}
    evidence["content_sha256"] = hashlib.sha256(json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode()).hexdigest()


def test_strict_reader_maps_exact_segments_and_reports_pair_conflict(tmp_path):
    rows = [_row("train-A", 1, (0, 2), (2, 4)),
            _row("test-B", 4, (3, 5), (5, 6))]
    reference, evidence = _sealed(tmp_path, rows)
    review = _review(evidence, {"train-A": "train", "test-B": "test"})

    report = analyze_artifacts({"snapshot_ref": reference, "review": review, "embargo": 0})
    assert report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert report["verification"]["assignments"] == "declared"
    assert report["row_accounting"]["eligible"] == ["test-B", "train-A"]
    assert report["row_accounting"]["conflicting"] == ["train-A"]
    assert {item["reason"] for item in report["conflicts"]} == {"overlap"}
    assert len(report["mapping"]["segments"]) == 4
    assert report["content_sha256"] == analyze_artifacts(
        {"snapshot_ref": reference, "review": review, "embargo": 0})["content_sha256"]


def test_touching_extents_do_not_conflict_and_partial_target_stays_unknown(tmp_path):
    rows = [_row("train", 0, (0, 1), (1, 2)),
            _row("touching-test", 3, (2, 3), (4, 5)),
            _row("pending", 5, (4, 5), (6, 7), status="pending")]
    _, evidence = _sealed(tmp_path, rows)
    splits = {"train": "train", "touching-test": "test", "pending": "test"}
    report = analyze({"snapshot_evidence": evidence,
                      "review": _review(evidence, splits), "embargo": 0})
    assert report["verification"]["snapshot_membership"] == "supplied"
    assert report["conflicts"] == []
    assert report["row_accounting"]["eligible"] == ["touching-test", "train"]
    assert report["row_accounting"]["unknown"] == ["pending"]
    assert report["mapping"]["rows"]["pending"]["unknown_reasons"] == ["target_status_pending"]


def test_embargo_boundary_uses_exact_native_post_test_interval_rule(tmp_path):
    rows = [_row("test", 1, (0, 1), (2, 3)),
            _row("train-near", 3, (3, 4), (5, 6)),
            _row("train-boundary", 4, (4, 5), (6, 7))]
    _, evidence = _sealed(tmp_path, rows)
    report = analyze({"snapshot_evidence": evidence,
                      "review": _review(evidence, {
                          "test": "test", "train-near": "train", "train-boundary": "train",
                      }), "embargo": 1})
    assert {(item["train_row_id"], item["test_row_id"], item["reason"])
            for item in report["conflicts"]} == {("train-near", "test", "embargo")}


def test_malformed_or_out_of_range_extent_is_unknown_not_clipped(tmp_path):
    _, evidence = _sealed(tmp_path, [_row("row", 999_999_999_999,
                                         (999_999_999_999, 1_000_000_000_000),
                                         (1_000_000_000_000, 1_000_000_000_001))])
    _rehash(evidence)
    review = _review(evidence, {"row": "train"})
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    assert report["row_accounting"]["unknown"] == ["row"]
    assert "extent_out_of_supported_bounds" in report["mapping"]["rows"]["row"]["unknown_reasons"]


def test_multiple_dependencies_and_target_windows_keep_individual_provenance(tmp_path):
    _, evidence = _sealed(tmp_path, [_row("row", 4, (3, 5), (5, 6))])
    row = evidence["rows"][0]
    pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    second_artifact = hashlib.sha256(b"second-input").hexdigest()
    second_completion = hashlib.sha256(b"second-completion").hexdigest()
    row["input_dependencies"].append({
        "artifact_sha": second_artifact, "domain_pin": pin,
        "start_coordinate": 2, "end_coordinate_exclusive": 4, "available_ns": 1,
    })
    evidence["binding"]["contract"]["targets"].append(
        {"name": "later", "unit": "events", "kind": "observed_process_count@1slots"})
    row["target_status"].append("exact")
    row["target_available_ns"].append(1)
    row["target_details"].append({})
    row["target_windows"].append({
        "domain_pin": pin, "start_coordinate": 6, "end_coordinate_exclusive": 8,
        "maturity_coordinate_exclusive": 8, "completion_status": "complete",
        "completion_evidence": [second_completion], "support_reasons": [],
    })
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence,
                      "review": _review(evidence, {"row": "train"}), "embargo": 0})
    segments = report["mapping"]["segments"]
    assert [(item["kind"], item["index"]) for item in segments] == [
        ("input_dependency", 0), ("input_dependency", 1),
        ("target_window", 0), ("target_window", 1),
    ]
    assert segments[1]["artifact_sha"] == second_artifact
    assert segments[3]["completion_evidence"] == [second_completion]
    assert report["mapping"]["rows"]["row"]["clock_facts"]["dependency_available_ns"] == [
        {"index": 0, "available_ns": 1}, {"index": 1, "available_ns": 1},
    ]
    assert report["mapping"]["rows"]["row"]["targets"][1]["available_ns"] == 1
    assert report["row_accounting"]["eligible"] == ["row"]


def test_unregistered_coordinate_domain_is_unknown_without_conversion(tmp_path):
    _, evidence = _sealed(tmp_path, [_row("row", 1, (0, 1), (2, 3))])
    other = {"version": "typed-coordinate-domain-v1", "name": "other_clock",
             "network": "other", "kind": "native", "unit": "tick"}
    other_pin = coordinate_samples.digest(other)
    contract = evidence["binding"]["contract"]
    contract["coordinate_domain"] = other
    contract["coordinate_domain_pin"] = other_pin
    contract["coordinate_domains"] = [{"descriptor": other, "pin": other_pin}]
    _rehash(evidence)
    report = analyze({"snapshot_evidence": evidence,
                      "review": _review(evidence, {"row": "train"}), "embargo": 0})
    assert report["mapping"]["segments"] == []
    assert report["row_accounting"]["unknown"] == ["row"]
    assert report["mapping"]["rows"]["row"]["unknown_reasons"] == ["unsupported_coordinate_domain"]


def test_empty_snapshot_and_partial_declarations_conserve_population(tmp_path):
    _, empty = _sealed(tmp_path / "empty", [_row("seed", 0, (0, 1), (1, 2))])
    empty["rows"] = []
    empty["snapshot"]["row_ids"] = []
    empty["denominators"]["snapshot_rows"] = 0
    _rehash(empty)
    empty_report = analyze({"snapshot_evidence": empty,
                            "review": _review(empty, {}), "embargo": 0})
    assert empty_report["row_accounting"]["eligible"] == []
    assert empty_report["denominators"]["snapshot_rows"] == 0

    _, evidence = _sealed(tmp_path / "partial", [
        _row("eligible", 0, (0, 1), (1, 2)),
        _row("unassigned", 2, (1, 3), (3, 4)),
        _row("excluded", 4, (3, 5), (5, 6)),
    ])
    review = _review(evidence, {"eligible": "train", "unassigned": "test", "excluded": "test"})
    review["assignments"] = [item for item in review["assignments"] if item["group_id"] != "unassigned"]
    next(item for item in review["decisions"] if item["row_id"] == "excluded")["disposition"] = "excluded"
    report = analyze({"snapshot_evidence": evidence, "review": review, "embargo": 0})
    account = report["row_accounting"]
    assert account["eligible"] == ["eligible"]
    assert account["unassigned"] == ["unassigned"]
    assert account["excluded"] == ["excluded"]
    assert account["counts"]["eligible"] + account["counts"]["unassigned"] + account["counts"]["excluded"] + account["counts"]["unknown"] == 3


def test_invalid_denominator_and_expanded_segment_limit_fail_closed(tmp_path):
    _, evidence = _sealed(tmp_path, [_row("row", 1, (0, 1), (2, 3))])
    review = _review(evidence, {"row": "train"})
    oversized = json.loads(json.dumps(evidence))
    for index in range(255):
        row = json.loads(json.dumps(oversized["rows"][0]))
        row["id"] = f"extra-{index:03d}"
        row["input_dependencies"][0]["artifact_sha"] = hashlib.sha256(row["id"].encode()).hexdigest()
        row["target_windows"][0]["completion_evidence"] = [hashlib.sha256(row["id"].encode()).hexdigest()]
        oversized["rows"].append(row)
        oversized["snapshot"]["row_ids"].append(row["id"])
    oversized["snapshot"]["row_ids"].sort()
    oversized["denominators"]["snapshot_rows"] = len(oversized["rows"])
    _rehash(oversized)
    oversized_review = _review(oversized, {row_id: "train" for row_id in oversized["snapshot"]["row_ids"]})
    with pytest.raises(ValueError, match="snapshot_bound|expanded_segment_bound"):
        analyze({"snapshot_evidence": oversized, "review": oversized_review, "embargo": 0})
