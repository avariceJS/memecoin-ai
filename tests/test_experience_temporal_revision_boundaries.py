"""Strict native-reader boundary fixtures for two sealed temporal revisions.

These tests deliberately exercise only the existing snapshot and temporal
readers. Cross-revision expectations are recorded separately for the new
consumer; no baseline comparator behavior is assumed here.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from memecoin_experience import coordinate_samples, snapshot_evidence, temporal_snapshot_binding
from memecoin_experience.storage import Snapshot, build


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _review(pin: str, row_ids: list[str]) -> dict:
    return {
        "snapshot": {"snapshot_id": pin, "snapshot_sha256": pin, "row_ids": sorted(row_ids)},
        "decisions": [
            {"row_id": row_id, "group_id": row_id, "disposition": "included", "reason": None}
            for row_id in sorted(row_ids)
        ],
        "assignments": [
            {"group_id": row_id, "split": "train" if row_id.endswith("A") else "test"}
            for row_id in sorted(row_ids)
        ],
        "split_plan": {
            "plan_id": "revision-boundary-fixed-plan-v1",
            "plan_sha256": _hash("revision-boundary-fixed-plan-v1"),
            "declared_splits": ["train", "test"],
        },
        "strata": [],
        "row_strata": [],
    }


def _make_pair(directory, *, offset=0, domain=None, after_row_ids=None):
    """Build two real sealed snapshots with corresponding but separately pinned IDs."""
    domain = domain or coordinate_samples.SLOT_DOMAIN
    schema = coordinate_samples.schema(
        context=1,
        features=[{"name": "revision_feature", "unit": "slots", "modality": "process"}],
        targets=[{"name": "revision_target", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
        coordinate_domain=domain,
    )
    domain_pin = coordinate_samples.digest(domain)

    def row(row_id, coordinate):
        return {
            "id": row_id,
            "pool": "synthetic/revision-boundary",
            "origin": {"domain_pin": domain_pin, "coordinate": coordinate, "position": []},
            "decision_ns": 100 + coordinate,
            "input_dependencies": [{
                "artifact_sha": _hash(f"{row_id}:input:{coordinate}"),
                "domain_pin": domain_pin,
                "start_coordinate": coordinate - 2,
                "end_coordinate_exclusive": coordinate,
                "available_ns": 100 + coordinate,
            }],
            "input_available_ns": 100 + coordinate,
            "values": [[float(coordinate)]],
            "targets": [1],
            "target_status": ["exact"],
            "target_windows": [{
                "domain_pin": domain_pin,
                "start_coordinate": coordinate + 1,
                "end_coordinate_exclusive": coordinate + 3,
                "maturity_coordinate_exclusive": coordinate + 3,
                "completion_status": "complete",
                "completion_evidence": [_hash(f"{row_id}:target:{coordinate}")],
                "support_reasons": [],
            }],
            "target_available_ns": [200 + coordinate],
            "target_details": [{}],
            "provenance": [_hash(f"{row_id}:source:{coordinate}")],
        }

    result = []
    for revision, shift in (("before", 0), ("after", offset)):
        store = directory / f"{revision}-store"
        row_ids = ["row-A", "row-B"] if revision == "before" or after_row_ids is None else after_row_ids
        rows = [row(row_id, (10 if row_id.endswith("A") else 14) + shift) for row_id in row_ids]
        sealed = build(
            store,
            rows,
            sources=[{"kind": "synthetic", "pin": _hash(f"source:{revision}:{shift}")}],
            cutoff=1_000,
            schema=schema,
            chunk=2,
        )
        snapshot = Snapshot(store, sealed["snapshot"])
        ids = sorted(item["id"] for index in range(len(snapshot.parts)) for item in snapshot.partition(index)[1])
        result.append({
            "snapshot": snapshot,
            "reference": {"store": str(store), "pin": snapshot.pin, "role": "train", "sources": []},
            "review": _review(snapshot.pin, ids),
        })
    return result


def _strict_report(item):
    return temporal_snapshot_binding.analyze_artifacts({
        "snapshot_ref": item["reference"], "review": item["review"], "embargo": 0,
    })


def _hashes(store):
    store = Path(store)
    return {
        path.relative_to(store).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(store.rglob("*")) if path.is_file()
    }


def test_each_independent_revision_is_strictly_readable_but_same_labels_do_not_prove_identity(tmp_path):
    before, after = _make_pair(tmp_path, offset=20)
    before_store = _hashes(before["reference"]["store"])
    after_store = _hashes(after["reference"]["store"])

    left = _strict_report(before)
    right = _strict_report(after)

    assert left["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert right["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left["snapshot_evidence"]["snapshot"]["row_ids"] == ["row-A", "row-B"]
    assert right["snapshot_evidence"]["snapshot"]["row_ids"] == ["row-A", "row-B"]
    assert left["snapshot_evidence"]["snapshot"]["snapshot_sha256"] != right["snapshot_evidence"]["snapshot"]["snapshot_sha256"]
    assert left["snapshot_evidence"]["rows"] != right["snapshot_evidence"]["rows"]
    assert _hashes(before["reference"]["store"]) == before_store
    assert _hashes(after["reference"]["store"]) == after_store


@pytest.mark.parametrize("tamper", ["object", "manifest", "pin"])
def test_native_snapshot_authentication_rejects_tampering_without_mutating_store(tmp_path, tamper):
    item = _make_pair(tmp_path)[0]
    store = item["snapshot"].store
    if tamper == "object":
        pin = item["snapshot"].parts[0]["pin"]
        with (store / "objects" / pin[:2] / pin / "rows.jsonl").open("ab") as stream:
            stream.write(b"tamper\n")
    elif tamper == "manifest":
        manifest = store / "snapshots" / f"{item['snapshot'].pin}.json"
        payload = json.loads(manifest.read_text(encoding="utf-8"))
        payload["decisions"] += 1
        manifest.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    else:
        item["reference"]["pin"] = "0" * 64

    changed = _hashes(store)
    with pytest.raises((ValueError, OSError, json.JSONDecodeError)):
        _strict_report(item)
    assert _hashes(store) == changed


@pytest.mark.parametrize("mutation", ["review_pin", "review_roster", "bad_plan", "bad_embargo"])
def test_native_temporal_reader_rejects_malformed_or_misbound_revision_declarations(tmp_path, mutation):
    item = _make_pair(tmp_path)[0]
    request = {"snapshot_ref": item["reference"], "review": copy.deepcopy(item["review"]), "embargo": 0}
    if mutation == "review_pin":
        request["review"]["snapshot"]["snapshot_sha256"] = "f" * 64
    elif mutation == "review_roster":
        request["review"]["snapshot"]["row_ids"].pop()
    elif mutation == "bad_plan":
        request["review"]["split_plan"]["plan_sha256"] = "not-a-pin"
    else:
        request["embargo"] = True

    store_before = _hashes(item["reference"]["store"])
    with pytest.raises(ValueError):
        temporal_snapshot_binding.analyze_artifacts(request)
    assert _hashes(item["reference"]["store"]) == store_before


def test_native_reader_limit_is_enforced_and_store_remains_read_only(tmp_path):
    item = _make_pair(tmp_path)[0]
    reference = {**item["reference"], "max_rows": 1}
    store_before = _hashes(reference["store"])
    with pytest.raises(ValueError, match="snapshot_evidence_row_limit"):
        snapshot_evidence.read(reference)
    assert _hashes(reference["store"]) == store_before


def test_equal_labels_with_different_valid_coordinate_domains_are_individually_readable(tmp_path):
    alternate = {
        "version": "typed-coordinate-domain-v1",
        "name": "synthetic_test_counter",
        "network": "synthetic",
        "kind": "ordered_test_counter",
        "unit": "tick",
    }
    left, right = _make_pair(tmp_path, offset=0), None
    right = _make_pair(tmp_path / "other", offset=0, domain=alternate)
    left_report, right_report = _strict_report(left[0]), _strict_report(right[0])

    assert left_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert right_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left_report["snapshot_evidence"]["snapshot"]["row_ids"] == right_report["snapshot_evidence"]["snapshot"]["row_ids"]
    assert left_report["snapshot_evidence"]["binding"]["coordinate_domains"] != right_report["snapshot_evidence"]["binding"]["coordinate_domains"]
    # The native single-snapshot reader authenticates both. Whether these
    # coordinate systems are cross-revision comparable is a comparator check.


def test_independently_valid_but_unequal_rosters_are_a_cross_revision_rejection_case(tmp_path):
    before, after = _make_pair(tmp_path, after_row_ids=["row-A", "row-C"])
    left, right = _strict_report(before), _strict_report(after)

    assert left["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert right["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left["snapshot_evidence"]["snapshot"]["row_ids"] == ["row-A", "row-B"]
    assert right["snapshot_evidence"]["snapshot"]["row_ids"] == ["row-A", "row-C"]
    # Each reader accepts its own exact pin and roster; the paired API must
    # reject unequal cross-revision rosters under the published contract.


def test_independently_valid_changed_review_choices_are_not_comparable(tmp_path):
    before, after = _make_pair(tmp_path)
    after["review"]["assignments"][0]["split"] = "test"

    left, right = _strict_report(before), _strict_report(after)

    assert left["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert right["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left["binding"]["review_declarations"] != right["binding"]["review_declarations"]
    # Existing readers accept each declared review independently. The new
    # paired API must reject changed normalized choices across revisions.
