"""Standalone native evidence boundaries for temporal population turnover.

These fixtures intentionally stop at the accepted single-snapshot readers.
Assertions about a pair are recorded as exact inputs/outputs for a later
comparator; neither native analyzer is treated as enforcing a cross-side rule.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from memecoin_experience import coordinate_samples, snapshot_evidence, temporal_snapshot_binding
from memecoin_experience.storage import Snapshot, build, digest


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _schema(domain=None):
    domain = domain or coordinate_samples.SLOT_DOMAIN
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "synthetic_slot", "unit": "slot", "modality": "process"}],
        targets=[{"name": "synthetic_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
        coordinate_domain=domain,
    )


def _row(row_id: str, origin: int, *, domain=None, dependency_count=1):
    domain = domain or coordinate_samples.SLOT_DOMAIN
    pin = coordinate_samples.digest(domain)
    deps = []
    for index in range(dependency_count):
        end = origin
        deps.append({
            "artifact_sha": _sha(f"{row_id}:input:{index}"),
            "domain_pin": pin,
            "start_coordinate": end - 1,
            "end_coordinate_exclusive": end,
            "available_ns": 1000 + origin,
        })
    return {
        "id": row_id,
        "pool": "synthetic/temporal-population-boundary",
        "origin": {"domain_pin": pin, "coordinate": origin, "position": []},
        "decision_ns": 1000 + origin,
        "input_available_ns": 1000 + origin,
        "availability_mode": "historical_replay",
        "input_dependencies": deps,
        "values": [[float(origin)]],
        "targets": [1],
        "target_status": ["exact"],
        "target_windows": [{
            "domain_pin": pin,
            "start_coordinate": origin + 1,
            "end_coordinate_exclusive": origin + 2,
            "maturity_coordinate_exclusive": origin + 2,
            "completion_status": "complete",
            "completion_evidence": [_sha(f"{row_id}:target")],
            "support_reasons": [],
        }],
        "target_available_ns": [2000 + origin],
        "target_details": [{}],
        "provenance": [_sha(f"{row_id}:provenance")],
    }


def _side(directory: Path, name: str, row_ids, *, domain=None, review_edits=None,
          dependency_count=1, chunk=32, role="train"):
    domain = domain or coordinate_samples.SLOT_DOMAIN
    rows = [_row(row_id, 10 + index * 10, domain=domain, dependency_count=dependency_count)
            for index, row_id in enumerate(row_ids)]
    sealed = build(
        directory / f"{name}-store", rows,
        sources=[{"kind": "synthetic", "pin": _sha(f"{name}:source") }],
        cutoff=100_000, schema=_schema(domain), chunk=chunk,
    )
    snapshot = Snapshot(directory / f"{name}-store", sealed["snapshot"])
    actual_ids = sorted(row["id"] for index in range(len(snapshot.parts))
                        for row in snapshot.partition(index)[1])
    decisions = []
    assignments = []
    for row_id in actual_ids:
        edit = (review_edits or {}).get(row_id, {})
        group = edit.get("group_id", row_id)
        disposition = edit.get("disposition", "included")
        split = edit.get("split", "train" if row_id.endswith("A") else "test")
        decisions.append({"row_id": row_id, "group_id": group,
                          "disposition": disposition, "reason": edit.get("reason")})
        if edit.get("assignment", True):
            assignments.append({"group_id": group, "split": split})
    review = {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin,
                     "row_ids": actual_ids},
        "decisions": decisions,
        "assignments": assignments,
        "split_plan": {"plan_id": "population-boundary-v1",
                        "plan_sha256": _sha("population-boundary-v1"),
                        "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }
    reference = {"store": str(snapshot.store), "pin": snapshot.pin,
                 "role": role, "sources": []}
    return {"name": name, "snapshot": snapshot, "reference": reference,
            "review": review, "embargo": 0}


def _native(side):
    return temporal_snapshot_binding.analyze_artifacts({
        "snapshot_ref": side["reference"], "review": side["review"],
        "embargo": side["embargo"],
    })


def _hash_tree(root: Path):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def test_two_sides_are_independently_authenticated_and_preserve_native_reports(tmp_path):
    before = _side(tmp_path, "before", ["retained-A", "leaver-B"])
    after = _side(tmp_path, "after", ["entrant-C", "retained-A"])
    before_hashes = _hash_tree(before["snapshot"].store)
    after_hashes = _hash_tree(after["snapshot"].store)

    left, right = _native(before), _native(after)

    assert left["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert right["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left["snapshot_evidence"]["snapshot"]["snapshot_sha256"] == before["reference"]["pin"]
    assert right["snapshot_evidence"]["snapshot"]["snapshot_sha256"] == after["reference"]["pin"]
    assert left["snapshot_evidence"]["snapshot"]["row_ids"] == ["leaver-B", "retained-A"]
    assert right["snapshot_evidence"]["snapshot"]["row_ids"] == ["entrant-C", "retained-A"]
    assert left["mapping"]["rows"]["retained-A"]["status"] == "eligible"
    assert right["mapping"]["rows"]["retained-A"]["status"] == "eligible"
    assert _hash_tree(before["snapshot"].store) == before_hashes
    assert _hash_tree(after["snapshot"].store) == after_hashes


@pytest.mark.parametrize("bad_pin", ["0" * 64, "not-a-pin"])
def test_wrong_pin_and_snapshot_byte_tampering_fail_in_the_actual_reader(tmp_path, bad_pin):
    side = _side(tmp_path, "one", ["row-A"])
    reference = {**side["reference"], "pin": bad_pin}
    with pytest.raises((ValueError, FileNotFoundError)):
        snapshot_evidence.read(reference)

    side = _side(tmp_path / "tampered", "one", ["row-A"])
    part_pin = side["snapshot"].parts[0]["pin"]
    rows_path = side["snapshot"].store / "objects" / part_pin[:2] / part_pin / "rows.jsonl"
    rows_path.write_bytes(rows_path.read_bytes() + b"tampered\n")
    with pytest.raises((ValueError, OSError, json.JSONDecodeError)):
        _native(side)


@pytest.mark.parametrize("mutation", ["extra_ref_key", "wrong_role", "bad_sources", "review_pin",
                                       "bad_embargo", "extra_request_key"])
def test_strict_entrypoint_rejects_malformed_or_ambiguous_declarations(tmp_path, mutation):
    side = _side(tmp_path, "one", ["row-A", "row-B"])
    reference = copy.deepcopy(side["reference"])
    review = copy.deepcopy(side["review"])
    embargo = 0
    request_extra = False
    if mutation == "extra_ref_key":
        reference["unexpected"] = True
    elif mutation == "wrong_role":
        reference["role"] = "research_evaluation"
    elif mutation == "bad_sources":
        reference["sources"] = [{"kind": "observations", "store": str(tmp_path),
                                 "pin": "x", "role": "train"}]
    elif mutation == "review_pin":
        review["snapshot"]["snapshot_sha256"] = "f" * 64
    elif mutation == "bad_embargo":
        embargo = True
    else:
        request_extra = True
    request = {"snapshot_ref": reference, "review": review, "embargo": embargo}
    if request_extra:
        request["fallback_snapshot"] = {}
    with pytest.raises(ValueError):
        temporal_snapshot_binding.analyze_artifacts(request)


def test_ambiguous_duplicate_decision_is_accepted_as_unknown_not_guessed(tmp_path):
    side = _side(tmp_path, "one", ["row-A", "row-B"])
    side["review"]["decisions"].append(copy.deepcopy(side["review"]["decisions"][0]))
    report = _native(side)
    assert report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert set(report["binding"]["findings"]["incompatibilities"]) == {
        "duplicate_decision_row", "extra_assignment_group"
    }
    assert "row-A" in report["row_accounting"]["unknown"]
    assert "row-A" not in report["row_accounting"]["eligible"]


def test_cross_side_expectations_separate_retained_review_from_turnover_local_declarations(tmp_path):
    """The reports expose the exact facts a later two-side comparison must use."""
    before = _side(tmp_path, "before", ["retained-A", "leaver-B"], review_edits={
        "retained-A": {"group_id": "retained-group", "split": "train"},
        "leaver-B": {"group_id": "leaver-local", "split": "test"},
    })
    after = _side(tmp_path, "after", ["retained-A", "entrant-C"], review_edits={
        "retained-A": {"group_id": "retained-group", "split": "train"},
        "entrant-C": {"group_id": "entrant-local", "split": "test"},
    })
    left, right = _native(before), _native(after)
    assert left["verification"]["snapshot_membership"] == right["verification"]["snapshot_membership"] == "strict_reader_verified"

    def declaration(report, row_id):
        return next(item for item in report["binding"]["review_declarations"]["decisions"]
                    if item["row_id"] == row_id)

    assert declaration(left, "leaver-B")["group_id"] == "leaver-local"
    assert declaration(right, "entrant-C")["group_id"] == "entrant-local"
    assert declaration(left, "retained-A") == declaration(right, "retained-A")
    assert left["binding"]["review_declarations"]["assignments"] != right["binding"]["review_declarations"]["assignments"]

    # A valid change to a retained row's assignment or group is accepted by
    # each single-side reader and therefore must be rejected by the pair API.
    changed = _side(tmp_path / "changed", "after", ["retained-A", "entrant-C"], review_edits={
        "retained-A": {"group_id": "different-retained-group", "split": "test"},
        "entrant-C": {"group_id": "entrant-local", "split": "test"},
    })
    changed_report = _native(changed)
    assert changed_report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert declaration(changed_report, "retained-A")["group_id"] != declaration(left, "retained-A")["group_id"]
    assert changed_report["binding"]["review_declarations"]["assignments"] != right["binding"]["review_declarations"]["assignments"]

    # Embargo is a revision-local, well-formed integer. A pair comparator must
    # reject unequal values even though each individual call accepts its own.
    before_embargo_value, after_embargo_value = 3, 4
    before_embargo = _native({**before, "embargo": before_embargo_value})
    after_embargo = _native({**after, "embargo": after_embargo_value})
    assert before_embargo["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert after_embargo["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert before_embargo["verification"]["embargo"] == after_embargo["verification"]["embargo"] == "declared"
    assert before_embargo["verification"]["embargo"] == "declared"
    assert after_embargo["verification"]["embargo"] == "declared"
    assert before_embargo_value != after_embargo_value  # valid local inputs; pair rule is deferred.


def test_individually_valid_distinct_coordinate_identity_domains_need_pair_rejection(tmp_path):
    alternate = {"version": "typed-coordinate-domain-v1", "name": "synthetic_counter",
                 "network": "synthetic", "kind": "ordered_tick", "unit": "tick"}
    before = _side(tmp_path, "before", ["same-A"], domain=coordinate_samples.SLOT_DOMAIN)
    after = _side(tmp_path / "other", "after", ["same-A"], domain=alternate)
    left, right = _native(before), _native(after)
    assert left["verification"]["snapshot_membership"] == right["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert left["snapshot_evidence"]["snapshot"]["row_ids"] == right["snapshot_evidence"]["snapshot"]["row_ids"]
    assert left["snapshot_evidence"]["binding"]["contract"]["coordinate_domain"] != right["snapshot_evidence"]["binding"]["contract"]["coordinate_domain"]
    assert left["snapshot_evidence"]["binding"]["contract"]["coordinate_domain_pin"] != right["snapshot_evidence"]["binding"]["contract"]["coordinate_domain_pin"]


def test_native_limits_and_empty_snapshot_boundary_are_real_reader_cases(tmp_path):
    bounded = _side(tmp_path, "bounded", ["row-A", "row-B"], chunk=1)
    limited = {**bounded["reference"], "max_rows": 1}
    with pytest.raises(ValueError, match="snapshot_evidence_row_limit"):
        snapshot_evidence.read(limited)
    with pytest.raises(ValueError, match="snapshot_evidence_partition_limit"):
        snapshot_evidence.read({**bounded["reference"], "max_partitions": 1})

    # Two rows with 128 dependencies each produce 258 expanded segments
    # (including one target per row), beyond the temporal mapper's native cap.
    wide = _side(tmp_path / "wide", "wide", ["wide-A", "wide-B"], dependency_count=128)
    assert len(wide["snapshot"].parts) == 1
    with pytest.raises(ValueError, match="temporal_snapshot_mapping_expanded_segment_bound"):
        _native(wide)

    # Turn a producer-sealed synthetic store into a strict, digest-bound empty
    # manifest; the general producer intentionally rejects zero-row input.
    empty = _side(tmp_path / "empty", "empty", ["seed-A"], chunk=1)
    manifest_path = empty["snapshot"].store / "snapshots" / f"{empty['snapshot'].pin}.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(partitions=[], decisions=0, target_statuses={}, input_records=0)
    empty_pin = digest(manifest)
    (empty["snapshot"].store / "snapshots" / f"{empty_pin}.json").write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")), encoding="utf-8"
    )
    empty["reference"]["pin"] = empty_pin
    empty["review"] = {
        "snapshot": {"snapshot_id": empty_pin, "snapshot_sha256": empty_pin, "row_ids": []},
        "decisions": [], "assignments": [],
        "split_plan": {"plan_id": "population-boundary-v1",
                        "plan_sha256": _sha("population-boundary-v1"),
                        "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }
    report = _native(empty)
    assert report["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert report["snapshot_evidence"]["snapshot"]["row_ids"] == []
    assert report["mapping"]["segments"] == []
    assert report["row_accounting"]["counts"]["snapshot_rows"] == 0
