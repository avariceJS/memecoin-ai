"""Adversarial strict paired-report rejection checks over sealed synthetic inputs.

These checks challenge the native artifact boundary directly. Expected rejection
conditions are based on the strict reader's immutable pin, roster, and declared
request contract, rather than values synthesized by the paired comparator.
"""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from memecoin_experience.temporal_scenario_delta import analyze_artifacts
from temporal_snapshot_challenge_fixture import build_challenge
from test_experience_temporal_scenario_oracle import _row as _oracle_row, _sealed as _seal_oracle_rows


def _payload(request, before=None, after=None):
    review = request["review"]
    return {"snapshot_ref": request["snapshot_ref"], "scenarios": [
        {"name": "declared-before", "review": before or copy.deepcopy(review), "embargo": 0},
        {"name": "declared-after", "review": after or copy.deepcopy(review), "embargo": 0},
    ]}


def _store_hashes(store):
    store = Path(store)
    return {
        str(path.relative_to(store)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(store.rglob("*")) if path.is_file()
    }


def _rejected_without_store_write(request, payload):
    before = _store_hashes(request["snapshot_ref"]["store"])
    with pytest.raises((ValueError, OSError, json.JSONDecodeError)):
        analyze_artifacts(payload)
    assert _store_hashes(request["snapshot_ref"]["store"]) == before


def _tamper(payload, mutate):
    result = copy.deepcopy(payload)
    mutate(result)
    return result


def test_valid_strict_reports_preserve_unsupported_and_incompatible_states_without_inference(tmp_path):
    snapshot, _review, request = build_challenge(tmp_path)
    before = _store_hashes(snapshot.store)
    report = analyze_artifacts(_payload(request))
    assert report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert _store_hashes(snapshot.store) == before

    rows = {item["row_id"]: item for item in report["row_transitions"]["rows"]}
    assert rows["pending-D"]["before"]["partition"] == "unknown"
    assert "target_status_pending" in rows["pending-D"]["before"]["mapping"]["unknown_reasons"]
    assert rows["validation-E"]["before"]["partition"] == "unknown"
    assert "unsupported_role" in rows["validation-E"]["before"]["mapping"]["unknown_reasons"]
    assert rows["unassigned-F"]["before"]["partition"] == "unassigned"
    assert rows["excluded-G"]["before"]["partition"] == "excluded"

    # test-gap [4,5) lies inside the tempting [0,9) dependency hull, but no
    # persisted train/test segments intersect or touch it.
    pairs = report["scenarios"][0]["report"]["conflicts"]
    assert not any("test-gap" in (item["train_row_id"], item["test_row_id"]) for item in pairs)
    assert "test-gap" in rows
    assert report["scenarios"][0]["report"]["verification"]["snapshot_membership"] == "strict_reader_verified"


@pytest.mark.parametrize("tamper", ["object", "manifest", "pin", "denominator"])
def test_object_manifest_and_snapshot_pin_tampering_fail_closed_without_writes(tmp_path, tamper):
    snapshot, _review, request = build_challenge(tmp_path)
    store = snapshot.store
    if tamper == "object":
        part_pin = snapshot.parts[0]["pin"]
        partition_path = store / "objects" / part_pin[:2] / part_pin / "rows.jsonl"
        with partition_path.open("ab") as stream:
            stream.write(b"tampered\n")
    elif tamper in {"manifest", "denominator"}:
        manifest_path = store / "snapshots" / f"{snapshot.pin}.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["decisions"] += 1
        if tamper == "manifest":
            manifest_path.write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
        else:
            # Re-pin the contradictory manifest so rejection must come from
            # native partition/decision conservation, not only its old hash.
            from memecoin_experience.storage import digest

            new_pin = digest(manifest)
            manifest_path.unlink()
            (store / "snapshots" / f"{new_pin}.json").write_text(
                json.dumps(manifest, sort_keys=True, separators=(",", ":"))
            )
            request["snapshot_ref"]["pin"] = new_pin
    else:
        request["snapshot_ref"]["pin"] = "0" * 64

    _rejected_without_store_write(request, _payload(request))


@pytest.mark.parametrize("mutation", ["snapshot_id", "snapshot_hash", "missing_member", "extra_member"])
def test_review_snapshot_identity_and_exact_roster_mismatches_fail_closed(tmp_path, mutation):
    _snapshot, _review, request = build_challenge(tmp_path)
    bad = copy.deepcopy(request["review"])
    if mutation == "snapshot_id":
        bad["snapshot"]["snapshot_id"] = "f" * 64
    elif mutation == "snapshot_hash":
        bad["snapshot"]["snapshot_sha256"] = "f" * 64
    elif mutation == "missing_member":
        bad["snapshot"]["row_ids"].pop()
    else:
        bad["snapshot"]["row_ids"].append("not-in-the-sealed-snapshot")
        bad["snapshot"]["row_ids"].sort()
    _rejected_without_store_write(request, _payload(request, before=bad))


@pytest.mark.parametrize("mutation", ["missing_decision", "duplicate_decision", "missing_assignment", "duplicate_assignment"])
def test_incomplete_or_ambiguous_review_keeps_native_unknown_meaning(tmp_path, mutation):
    _snapshot, _review, request = build_challenge(tmp_path)
    bad = copy.deepcopy(request["review"])
    if mutation == "missing_decision":
        bad["decisions"].pop()
    elif mutation == "duplicate_decision":
        bad["decisions"].append(copy.deepcopy(bad["decisions"][0]))
    elif mutation == "missing_assignment":
        bad["assignments"].pop()
    else:
        bad["assignments"].append(copy.deepcopy(bad["assignments"][0]))
    before = _store_hashes(request["snapshot_ref"]["store"])
    report = analyze_artifacts(_payload(request, after=bad))
    after_report = report["scenarios"][1]["report"]
    assert _store_hashes(request["snapshot_ref"]["store"]) == before
    assert after_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert after_report["row_accounting"]["counts"]["snapshot_rows"] == 8
    if mutation.endswith("decision") or mutation.endswith("assignment"):
        assert after_report["row_accounting"]["counts"]["unknown"] >= 1
        assert len(after_report["mapping"]["rows"]) == 8


def test_caller_supplied_report_or_content_hash_cannot_substitute_for_strict_reader(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    forged = {
        "snapshot_evidence": {"content_sha256": "a" * 64},
        "report": {"content_sha256": "b" * 64},
        "scenarios": _payload(request)["scenarios"],
    }
    _rejected_without_store_write(request, forged)

    with_extra = _payload(request)
    with_extra["report_sha256"] = "c" * 64
    _rejected_without_store_write(request, with_extra)


@pytest.mark.parametrize("mutation", [
    "empty_name", "whitespace_name", "long_name", "duplicate_name", "wrong_count",
    "extra_scenario_key", "missing_review", "negative_embargo", "bool_embargo", "large_embargo",
])
def test_malformed_names_counts_declarations_and_embargo_bounds_fail_closed(tmp_path, mutation):
    _snapshot, _review, request = build_challenge(tmp_path)
    payload = _payload(request)
    if mutation == "empty_name":
        payload["scenarios"][0]["name"] = ""
    elif mutation == "whitespace_name":
        payload["scenarios"][0]["name"] = "  \t"
    elif mutation == "long_name":
        payload["scenarios"][0]["name"] = "n" * 129
    elif mutation == "duplicate_name":
        payload["scenarios"][1]["name"] = payload["scenarios"][0]["name"]
    elif mutation == "wrong_count":
        payload["scenarios"].append(copy.deepcopy(payload["scenarios"][0]))
    elif mutation == "extra_scenario_key":
        payload["scenarios"][1]["unreviewed"] = True
    elif mutation == "missing_review":
        del payload["scenarios"][0]["review"]
    elif mutation == "negative_embargo":
        payload["scenarios"][0]["embargo"] = -1
    elif mutation == "bool_embargo":
        payload["scenarios"][0]["embargo"] = True
    else:
        payload["scenarios"][0]["embargo"] = 1_000_000_000_001
    _rejected_without_store_write(request, payload)


def test_snapshot_row_limit_and_expanded_segment_limit_are_native_rejections(tmp_path):
    snapshot, _review, request = build_challenge(tmp_path / "row-limit")
    limited = copy.deepcopy(request)
    limited["snapshot_ref"]["max_rows"] = 7
    before = _store_hashes(snapshot.store)
    with pytest.raises(ValueError, match="snapshot_evidence_row_limit"):
        analyze_artifacts(_payload(limited))
    assert _store_hashes(snapshot.store) == before

    # Use the oracle's actual sealed v3 builder: 129 valid rows produce 258
    # native segments, exceeding temporal_snapshot_mapping's published 256 cap.
    rows = [
        _oracle_row(f"row-{index:03d}", [{"extent": (index * 4, index * 4 + 1)}],
                    [(index * 4 + 2, index * 4 + 3)])
        for index in range(129)
    ]
    reference, evidence = _seal_oracle_rows(tmp_path / "segment-limit", rows)
    ids = evidence["snapshot"]["row_ids"]
    review = {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"], "row_ids": ids},
        "decisions": [{"row_id": row_id, "group_id": row_id, "disposition": "included"} for row_id in ids],
        "assignments": [{"group_id": row_id, "split": "train" if i % 2 == 0 else "test"}
                        for i, row_id in enumerate(ids)],
        "split_plan": {"plan_id": "bounded", "plan_sha256": "d" * 64,
                       "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }
    generated = _payload({"snapshot_ref": reference, "review": review})
    before = _store_hashes(reference["store"])
    with pytest.raises(ValueError, match="temporal_snapshot_mapping_expanded_segment_bound"):
        analyze_artifacts(generated)
    assert _store_hashes(reference["store"]) == before


def test_second_scenario_rejection_does_not_write_to_input_store(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    payload = _payload(request)
    payload["scenarios"][1]["review"]["snapshot"]["snapshot_id"] = "f" * 64
    _rejected_without_store_write(request, payload)


def _single_row_review(evidence, row_id):
    return {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"],
                     "row_ids": evidence["snapshot"]["row_ids"]},
        "decisions": [{"row_id": row_id, "group_id": row_id, "disposition": "included"}],
        "assignments": [{"group_id": row_id, "split": "train"}],
        "split_plan": {"plan_id": "coordinate-boundary", "plan_sha256": "e" * 64,
                       "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }


def test_mixed_and_globally_unsupported_coordinate_domains_remain_unknown(tmp_path):
    from memecoin_experience import coordinate_samples

    foreign = {"version": "typed-coordinate-domain-v1", "name": "foreign-tick",
               "network": "synthetic", "kind": "synthetic_tick", "unit": "tick"}
    foreign_pin = coordinate_samples.digest(foreign)
    mixed = _oracle_row("mixed", [{"extent": (0, 2), "domain_pin": foreign_pin}], [(4, 5)])
    reference, evidence = _seal_oracle_rows(
        tmp_path / "mixed", [mixed], coordinate_domains=[coordinate_samples.SLOT_DOMAIN, foreign]
    )
    review = _single_row_review(evidence, "mixed")
    report = analyze_artifacts(_payload({"snapshot_ref": reference, "review": review}))
    mapping = report["scenarios"][0]["report"]["mapping"]["rows"]["mixed"]
    assert mapping["status"] == "unknown"
    assert "unsupported_or_malformed_input_dependency" in mapping["unknown_reasons"]
    assert all(segment["domain_pin"] == coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
               for segment in report["scenarios"][0]["report"]["mapping"]["segments"])

    unsupported = {"version": "typed-coordinate-domain-v1", "name": "other-clock",
                   "network": "synthetic", "kind": "other_clock", "unit": "ticks"}
    row = _oracle_row("unsupported", [{"extent": (10, 12)}], [(14, 15)])
    other_ref, other_evidence = _seal_oracle_rows(
        tmp_path / "unsupported", [row], coordinate_domain=unsupported
    )
    other_review = _single_row_review(other_evidence, "unsupported")
    other = analyze_artifacts(_payload({"snapshot_ref": other_ref, "review": other_review}))
    other_mapping = other["scenarios"][0]["report"]["mapping"]["rows"]["unsupported"]
    assert other_mapping["status"] == "unknown"
    assert "unsupported_coordinate_domain" in other_mapping["unknown_reasons"]
    assert other["scenarios"][0]["report"]["mapping"]["segments"] == []


def test_impossible_incomplete_target_status_is_rejected_by_native_fixture_producer(tmp_path):
    from memecoin_experience.coordinate_samples import SLOT_DOMAIN

    impossible = _oracle_row("impossible", [{"extent": (0, 2)}], [(4, 5)], statuses=["incomplete"])
    with pytest.raises(ValueError):
        _seal_oracle_rows(tmp_path / "impossible", [impossible], coordinate_domain=SLOT_DOMAIN)


def test_valid_incomplete_target_statuses_and_missing_decision_stay_unknown(tmp_path):
    rows = [
        _oracle_row("lower", [{"extent": (0, 2)}], [(4, 5)], statuses=["lower_bound"]),
        _oracle_row("masked", [{"extent": (10, 12)}], [(14, 15)], statuses=["masked"]),
        _oracle_row("pending", [{"extent": (20, 22)}], [(24, 25)], statuses=["pending"]),
        _oracle_row("missing-decision", [{"extent": (30, 32)}], [(34, 35)]),
        _oracle_row("validation", [{"extent": (40, 42)}], [(44, 45)]),
    ]
    reference, evidence = _seal_oracle_rows(tmp_path, rows)
    ids = evidence["snapshot"]["row_ids"]
    review = {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"], "row_ids": ids},
        "decisions": [{"row_id": row_id, "group_id": row_id, "disposition": "included"}
                      for row_id in ids if row_id != "missing-decision"],
        "assignments": [{"group_id": row_id,
                         "split": "validation" if row_id == "validation" else "test"}
                        for row_id in ids],
        "split_plan": {"plan_id": "status-boundary", "plan_sha256": "f" * 64,
                       "declared_splits": ["train", "test", "validation"]},
        "strata": [], "row_strata": [],
    }
    report = analyze_artifacts(_payload({"snapshot_ref": reference, "review": review}))
    native = report["scenarios"][0]["report"]
    mapping = native["mapping"]["rows"]
    assert native["row_accounting"]["counts"]["snapshot_rows"] == 5
    assert native["row_accounting"]["counts"]["unknown"] == 5
    assert mapping["lower"]["unknown_reasons"] == ["target_status_lower_bound"]
    assert mapping["masked"]["unknown_reasons"] == ["target_status_masked"]
    assert mapping["pending"]["unknown_reasons"] == ["target_status_pending"]
    assert mapping["missing-decision"]["status"] == "unknown"
    assert "unsupported_role" in mapping["validation"]["unknown_reasons"]
    for row_id in ("lower", "masked", "pending"):
        assert not any(segment["row_id"] == row_id and segment["kind"] == "target_window"
                       for segment in native["mapping"]["segments"])
