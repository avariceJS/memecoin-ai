"""Hand-derived turnover oracle using only authenticated native snapshot reports.

No temporal population comparator or pending producer is imported here. The
literal expected sets and witness endpoints are recorded on MEM-937's native
oracle specification before these assertions were written; comparison with
the future comparator is deferred to integration.
"""

from __future__ import annotations

import hashlib

from memecoin_experience import coordinate_samples, snapshot_evidence
from memecoin_experience.storage import build
from memecoin_experience.temporal_snapshot_binding import analyze_artifacts


BEFORE_IDS = ["alpha", "beta", "departing", "excluded", "pending", "unassigned", "unknown", "validation"]
AFTER_IDS = ["alpha", "arriving", "beta", "excluded", "pending", "unassigned", "unknown", "validation"]
RETAINED = ["alpha", "beta", "excluded", "pending", "unassigned", "unknown", "validation"]
ENTERING = ["arriving"]
LEAVING = ["departing"]
UNION = ["alpha", "arriving", "beta", "departing", "excluded", "pending", "unassigned", "unknown", "validation"]


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _row(row_id: str, dependencies: list[tuple[int, int]], *, status: str = "exact") -> dict:
    pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    origin = max((end - 1 for _start, end in dependencies), default=0)
    supported = status == "exact"
    return {
        "id": row_id,
        "pool": "synthetic/MEM-937-population-oracle",
        "origin": {"domain_pin": pin, "coordinate": origin, "position": []},
        "decision_ns": 100 + origin,
        "input_available_ns": 200 + origin,
        "availability_mode": "historical_replay",
        "input_dependencies": [
            {"artifact_sha": _sha(f"{row_id}/input/{index}"), "domain_pin": pin,
             "start_coordinate": start, "end_coordinate_exclusive": end,
             "available_ns": 200 + origin}
            for index, (start, end) in enumerate(dependencies)
        ],
        # The strict reader intentionally does not export these numeric fields.
        "values": [[123.0]],
        "targets": [7 if supported else None],
        "target_status": [status],
        "target_windows": [{
            "domain_pin": pin,
            "start_coordinate": origin + 20,
            "end_coordinate_exclusive": origin + 21,
            "maturity_coordinate_exclusive": origin + 21,
            "completion_status": "complete" if supported else "unknown",
            "completion_evidence": [_sha(f"{row_id}/target")] if supported else [],
            "support_reasons": [] if supported else ["synthetic_pending_support"],
        }],
        "target_available_ns": [300 + origin if supported else None],
        "target_details": [{}],
        "provenance": [_sha(f"{row_id}/source")],
    }


def _case_rows(side: str) -> list[dict]:
    alpha_extent = (0, 2) if side == "before" else (0, 1)
    beta_extent = (1, 3) if side == "before" else (0, 2)
    rows = [
        _row("alpha", [alpha_extent, (8, 9)]),
        _row("beta", [beta_extent, (8, 10)]),
        _row("departing", [(8, 9)]) if side == "before" else None,
        _row("arriving", [(8, 9)]) if side == "after" else None,
        _row("excluded", [(50, 51)]),
        _row("pending", [(0, 1)], status="pending"),
        _row("unassigned", [(90, 91)]),
        _row("unknown", [(110, 111)]),
        _row("validation", [(130, 131)]),
    ]
    return sorted((row for row in rows if row is not None),
                  key=lambda row: (row["pool"], row["origin"]["coordinate"],
                                  tuple(row["origin"]["position"]), row["id"]))


def _review(evidence: dict, side: str) -> dict:
    row_ids = evidence["snapshot"]["row_ids"]
    split_by_row = {"alpha": "train", "beta": "test", "excluded": "test",
                    "pending": "test", "validation": "validation"}
    split_by_row["departing"] = "test" if side == "before" else "train"
    split_by_row["arriving"] = "train" if side == "after" else "test"
    return {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"],
                     "row_ids": row_ids},
        "decisions": [
            {"row_id": row_id, "group_id": row_id,
             "disposition": "excluded" if row_id == "excluded" else "included"}
            for row_id in row_ids if row_id != "unknown"
        ],
        "assignments": [{"group_id": row_id, "split": split}
                        for row_id, split in sorted(split_by_row.items())],
        "split_plan": {"plan_id": "MEM-937-local-review", "plan_sha256": _sha("MEM-937-local-review"),
                       "declared_splits": ["train", "test", "validation"]},
        "strata": [], "row_strata": [],
    }


def build_population_turnover_case(directory):
    """Build authentic before/after stores and their native reader requests."""
    schema = coordinate_samples.schema(
        context=1,
        features=[{"name": "prior", "unit": "events", "modality": "process"}],
        targets=[{"name": "target", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )
    cases = {}
    for side in ("before", "after"):
        rows = _case_rows(side)
        store = directory / f"{side}-store"
        built = build(store, rows, sources=[{"kind": "synthetic", "pin": _sha("MEM-937 oracle source")}],
                      cutoff=1_000, schema=schema)
        reference = {"store": str(store), "pin": built["snapshot"], "role": "train", "sources": []}
        evidence = snapshot_evidence.read(reference)
        review = _review(evidence, side)
        request = {"snapshot_ref": reference, "review": review, "embargo": 1}
        cases[side] = {"reference": reference, "evidence": evidence, "review": review,
                       "request": request, "report": analyze_artifacts(request)}
    return cases


def _state(report: dict, row_id: str) -> str:
    for category in ("eligible", "excluded", "unassigned", "unknown"):
        if row_id in report["row_accounting"][category]:
            return category
    raise AssertionError(f"native report omitted row {row_id}")


def _witness_identity(report: dict, witness: dict) -> tuple:
    segments = {item["segment_id"]: item for item in report["mapping"]["segments"]}

    def endpoint(segment_id):
        item = segments[segment_id]
        return (item["row_id"], item["kind"], item["index"],
                item["start_coordinate"], item["end_coordinate_exclusive"])

    return (witness["train_row_id"], witness["test_row_id"], witness["reason"],
            endpoint(witness["train_segment"]), endpoint(witness["test_segment"]))


def _single_native_report(directory, row_id: str, *, role: str, status: str = "exact", review_state: str = "included"):
    """Authenticate a one-row store for empty and disjoint-support controls."""
    schema = coordinate_samples.schema(
        context=1,
        features=[{"name": "prior", "unit": "events", "modality": "process"}],
        targets=[{"name": "target", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )
    store = directory / "store"
    built = build(store, [_row(row_id, [(200, 201)], status=status)],
                  sources=[{"kind": "synthetic", "pin": _sha(f"control/{row_id}")}],
                  cutoff=1_000, schema=schema)
    reference = {"store": str(store), "pin": built["snapshot"], "role": "train", "sources": []}
    evidence = snapshot_evidence.read(reference)
    decisions = [] if review_state == "missing" else [
        {"row_id": row_id, "group_id": row_id, "disposition": review_state}
    ]
    assignments = [] if review_state == "missing" or review_state == "excluded" else [
        {"group_id": row_id, "split": role}
    ]
    review = {
        "snapshot": {"snapshot_id": evidence["snapshot"]["snapshot_id"],
                     "snapshot_sha256": evidence["snapshot"]["snapshot_sha256"],
                     "row_ids": evidence["snapshot"]["row_ids"]},
        "decisions": decisions, "assignments": assignments,
        "split_plan": {"plan_id": "MEM-937-control", "plan_sha256": _sha("MEM-937-control"),
                       "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }
    return analyze_artifacts({"snapshot_ref": reference, "review": review, "embargo": 0})


def test_native_side_reports_match_hand_derived_turnover_partitions_and_witnesses(tmp_path):
    cases = build_population_turnover_case(tmp_path)
    before, after = cases["before"]["report"], cases["after"]["report"]

    # The reader authenticated two distinct sealed artifacts; it exports
    # metadata but neither numeric values nor targets.
    for side in ("before", "after"):
        case = cases[side]
        assert case["evidence"] == snapshot_evidence.read(case["reference"])
        assert case["report"]["verification"]["snapshot_membership"] == "strict_reader_verified"
        assert "values" not in case["evidence"]["rows"][0]
        assert "targets" not in case["evidence"]["rows"][0]
    assert before["snapshot_evidence"]["snapshot"]["snapshot_sha256"] != after["snapshot_evidence"]["snapshot"]["snapshot_sha256"]
    assert before["snapshot_evidence"]["snapshot"]["row_ids"] == BEFORE_IDS
    assert after["snapshot_evidence"]["snapshot"]["row_ids"] == AFTER_IDS

    # Literal hand arithmetic, independent of any future comparator.
    assert RETAINED == ["alpha", "beta", "excluded", "pending", "unassigned", "unknown", "validation"]
    assert ENTERING == ["arriving"] and LEAVING == ["departing"]
    assert BEFORE_IDS == sorted(RETAINED + LEAVING)
    assert AFTER_IDS == sorted(RETAINED + ENTERING)
    assert UNION == sorted(RETAINED + ENTERING + LEAVING)
    assert (len(RETAINED), len(ENTERING), len(LEAVING), len(BEFORE_IDS), len(AFTER_IDS), len(UNION)) == (7, 1, 1, 8, 8, 9)

    expected_before = {"alpha": "eligible", "beta": "eligible", "departing": "eligible",
                       "excluded": "excluded", "pending": "unknown", "unassigned": "unassigned",
                       "unknown": "unknown", "validation": "unknown"}
    expected_after = {"alpha": "eligible", "beta": "eligible", "arriving": "eligible",
                      "excluded": "excluded", "pending": "unknown", "unassigned": "unassigned",
                      "unknown": "unknown", "validation": "unknown"}
    assert {row: _state(before, row) for row in BEFORE_IDS} == expected_before
    assert {row: _state(after, row) for row in AFTER_IDS} == expected_after
    assert before["row_accounting"]["eligible"] == ["alpha", "beta", "departing"]
    assert after["row_accounting"]["eligible"] == ["alpha", "arriving", "beta"]
    assert before["row_accounting"]["conflicting"] == ["alpha"]
    assert after["row_accounting"]["conflicting"] == ["alpha", "arriving"]
    for report, conflicting_count, pair_count in ((before, 1, 4), (after, 2, 3)):
        counts = report["row_accounting"]["counts"]
        assert counts == {"eligible": 3, "conflicting": conflicting_count, "unassigned": 1,
                          "excluded": 1, "unknown": 3, "snapshot_rows": 8,
                          "conflict_pairs": pair_count, "partial_conflict_pairs": 1}
        assert counts["eligible"] + counts["excluded"] + counts["unassigned"] + counts["unknown"] == counts["snapshot_rows"]

    expected_complete_before = {
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 0, 0, 2), ("beta", "input_dependency", 0, 1, 3)),
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 1, 8, 9), ("beta", "input_dependency", 1, 8, 10)),
        ("alpha", "departing", "overlap", ("alpha", "input_dependency", 1, 8, 9), ("departing", "input_dependency", 0, 8, 9)),
        ("alpha", "departing", "overlap", ("alpha", "target_window", 0, 28, 29), ("departing", "target_window", 0, 28, 29)),
    }
    expected_complete_after = {
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 0, 0, 1), ("beta", "input_dependency", 0, 0, 2)),
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 1, 8, 9), ("beta", "input_dependency", 1, 8, 10)),
        ("arriving", "beta", "overlap", ("arriving", "input_dependency", 0, 8, 9), ("beta", "input_dependency", 1, 8, 10)),
    }
    complete_before = {_witness_identity(before, item) for item in before["conflicts"]}
    complete_after = {_witness_identity(after, item) for item in after["conflicts"]}
    assert complete_before == expected_complete_before
    assert complete_after == expected_complete_after
    assert {item for item in complete_before if item[0:2] == ("alpha", "beta")} & {
        item for item in complete_after if item[0:2] == ("alpha", "beta")
    } == {next(item for item in expected_complete_before
               if item[0:2] == ("alpha", "beta") and item[3][2] == 1)}
    assert not any(item[0] == "departing" or item[1] == "departing" for item in complete_after)
    assert not any(item[0] == "arriving" or item[1] == "arriving" for item in complete_before)

    expected_partial_before = {("alpha", "pending", "overlap",
                                ("alpha", "input_dependency", 0, 0, 2),
                                ("pending", "input_dependency", 0, 0, 1))}
    expected_partial_after = {("alpha", "pending", "overlap",
                               ("alpha", "input_dependency", 0, 0, 1),
                               ("pending", "input_dependency", 0, 0, 1))}
    assert {_witness_identity(before, item) for item in before["partial_conflicts"]} == expected_partial_before
    assert {_witness_identity(after, item) for item in after["partial_conflicts"]} == expected_partial_after

    # The native row evidence confirms the persisted dependency changes;
    # numeric observations and targets are unavailable from this reader.
    old_rows = {row["id"]: row for row in before["snapshot_evidence"]["rows"]}
    new_rows = {row["id"]: row for row in after["snapshot_evidence"]["rows"]}
    assert (old_rows["alpha"]["input_dependencies"][0]["start_coordinate"], old_rows["alpha"]["input_dependencies"][0]["end_coordinate_exclusive"]) == (0, 2)
    assert (new_rows["alpha"]["input_dependencies"][0]["start_coordinate"], new_rows["alpha"]["input_dependencies"][0]["end_coordinate_exclusive"]) == (0, 1)
    assert (old_rows["beta"]["input_dependencies"][0]["start_coordinate"], old_rows["beta"]["input_dependencies"][0]["end_coordinate_exclusive"]) == (1, 3)
    assert (new_rows["beta"]["input_dependencies"][0]["start_coordinate"], new_rows["beta"]["input_dependencies"][0]["end_coordinate_exclusive"]) == (0, 2)
    assert old_rows["pending"]["target_status"] == new_rows["pending"]["target_status"] == ["pending"]
    assert old_rows["pending"]["target_windows"][0]["completion_evidence"] == []
    assert new_rows["pending"]["target_windows"][0]["completion_evidence"] == []

    # Retained review declarations are fixed; endpoint choices remain local.
    old_review, new_review = cases["before"]["review"], cases["after"]["review"]
    old_decisions = {item["row_id"]: item for item in old_review["decisions"]}
    new_decisions = {item["row_id"]: item for item in new_review["decisions"]}
    for row_id in RETAINED:
        assert old_decisions.get(row_id) == new_decisions.get(row_id)
    assert "departing" in old_decisions and "departing" not in new_decisions
    assert "arriving" not in old_decisions and "arriving" in new_decisions


def test_disjoint_supported_rosters_and_reversal_use_native_reader_reports(tmp_path):
    before = _single_native_report(tmp_path / "before", "left-only", role="train")
    after = _single_native_report(tmp_path / "after", "right-only", role="test")
    before_ids = before["snapshot_evidence"]["snapshot"]["row_ids"]
    after_ids = after["snapshot_evidence"]["snapshot"]["row_ids"]
    retained, entering, leaving = [], ["right-only"], ["left-only"]
    assert before["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert after["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert before["row_accounting"]["eligible"] == leaving
    assert after["row_accounting"]["eligible"] == entering
    assert before_ids == retained + leaving
    assert after_ids == retained + entering
    assert sorted(before_ids + after_ids) == ["left-only", "right-only"]
    reverse_entering, reverse_leaving = leaving, entering
    assert reverse_entering == ["left-only"] and reverse_leaving == ["right-only"]
    assert not (set(before_ids) & set(after_ids))


def test_empty_supported_rosters_are_unknown_not_invented_eligible_rows(tmp_path):
    before = _single_native_report(tmp_path / "empty-before", "unknown-before", role="train",
                                   status="pending", review_state="included")
    after = _single_native_report(tmp_path / "empty-after", "unknown-after", role="test",
                                  status="pending", review_state="included")
    eligible_before = before["row_accounting"]["eligible"]
    eligible_after = after["row_accounting"]["eligible"]
    assert eligible_before == eligible_after == []
    assert before["row_accounting"]["unknown"] == ["unknown-before"]
    assert after["row_accounting"]["unknown"] == ["unknown-after"]
    assert len(eligible_before) == len(eligible_after) == 0
    assert len(set(eligible_before) | set(eligible_after)) == 0
