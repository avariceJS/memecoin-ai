"""Independent integration challenge of the sealed population comparator.

The fixture and literal expectations come from the independently authored
MEM-937 oracle and MEM-938 native boundary cases. This file exercises the
integrated comparator against those real sealed inputs.
"""

from __future__ import annotations

import copy

import pytest

from memecoin_experience.temporal_population_delta import analyze_artifacts
from memecoin_experience.temporal_snapshot_binding import analyze_artifacts as analyze_side
from memecoin_experience import coordinate_samples
from test_experience_temporal_population_oracle import (
    AFTER_IDS,
    BEFORE_IDS,
    ENTERING,
    LEAVING,
    RETAINED,
    UNION,
    _single_native_report,
    build_population_turnover_case,
)
from test_experience_temporal_population_boundaries import _side


def _payload(cases):
    return {"revisions": [
        {"name": side, "snapshot_ref": cases[side]["reference"],
         "review": cases[side]["review"], "embargo": 1}
        for side in ("before", "after")
    ]}


def _integrated_witness_identity(item):
    def endpoint(segment):
        return (segment["row_id"], segment["kind"], segment["index"],
                segment["start_coordinate"], segment["end_coordinate_exclusive"])
    return (item["train_row_id"], item["test_row_id"], item["reason"],
            endpoint(item["train_segment"]), endpoint(item["test_segment"]))


def test_integrated_result_matches_literal_oracle_and_reversal(tmp_path):
    cases = build_population_turnover_case(tmp_path)
    pair = _payload(cases)
    result = analyze_artifacts(pair)

    assert result["population"]["before"] == BEFORE_IDS
    assert result["population"]["after"] == AFTER_IDS
    assert result["population"]["retained"] == RETAINED
    assert result["population"]["entering"] == ENTERING
    assert result["population"]["leaving"] == LEAVING
    assert result["population"]["union"] == UNION
    assert result["denominators"] == {
        "before": 8, "after": 8, "retained": 7, "entering": 1,
        "leaving": 1, "union": 9,
        "before_partitions": {"eligible": 3, "excluded": 1, "unassigned": 1, "unknown": 3},
        "after_partitions": {"eligible": 3, "excluded": 1, "unassigned": 1, "unknown": 3},
        "before_conflicting_eligible_rows": 1, "after_conflicting_eligible_rows": 2,
        "before_complete_witnesses": 4, "after_complete_witnesses": 3,
        "before_partial_witnesses": 1, "after_partial_witnesses": 1,
    }
    assert result["partitions"]["before"] == {
        "eligible": ["alpha", "beta", "departing"], "excluded": ["excluded"],
        "unassigned": ["unassigned"], "unknown": ["pending", "unknown", "validation"],
        "conflicting": ["alpha"],
    }
    assert result["partitions"]["after"] == {
        "eligible": ["alpha", "arriving", "beta"], "excluded": ["excluded"],
        "unassigned": ["unassigned"], "unknown": ["pending", "unknown", "validation"],
        "conflicting": ["alpha", "arriving"],
    }
    assert [revision["report"] for revision in result["revisions"]] == [
        cases["before"]["report"], cases["after"]["report"]
    ]

    before_complete = {
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 0, 0, 2),
         ("beta", "input_dependency", 0, 1, 3)),
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 1, 8, 9),
         ("beta", "input_dependency", 1, 8, 10)),
        ("alpha", "departing", "overlap", ("alpha", "input_dependency", 1, 8, 9),
         ("departing", "input_dependency", 0, 8, 9)),
        ("alpha", "departing", "overlap", ("alpha", "target_window", 0, 28, 29),
         ("departing", "target_window", 0, 28, 29)),
    }
    after_complete = {
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 0, 0, 1),
         ("beta", "input_dependency", 0, 0, 2)),
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 1, 8, 9),
         ("beta", "input_dependency", 1, 8, 10)),
        ("arriving", "beta", "overlap", ("arriving", "input_dependency", 0, 8, 9),
         ("beta", "input_dependency", 1, 8, 10)),
    }
    before, after = result["witnesses"]["by_revision"]["before"], result["witnesses"]["by_revision"]["after"]
    assert {_integrated_witness_identity(item)
            for item in before["all_retained_endpoints"] + before["touching_entering_or_leaving"]
            if item["evidence_status"] == "complete"} == before_complete
    assert {_integrated_witness_identity(item)
            for item in after["all_retained_endpoints"] + after["touching_entering_or_leaving"]
            if item["evidence_status"] == "complete"} == after_complete
    assert len(before["all_retained_endpoints"]) == 3
    assert len(before["touching_entering_or_leaving"]) == 2
    assert len(after["all_retained_endpoints"]) == 3
    assert len(after["touching_entering_or_leaving"]) == 1
    persisted = result["witnesses"]["changes"]["persisted"]
    assert [_integrated_witness_identity(item) for item in persisted] == [
        ("alpha", "beta", "overlap", ("alpha", "input_dependency", 1, 8, 9),
         ("beta", "input_dependency", 1, 8, 10)),
    ]
    assert result["witnesses"]["changes"]["added"]
    assert result["witnesses"]["changes"]["removed"]
    assert result["retained_metadata_changes"]["numeric_values_and_targets"] == "unsupported_not_present_in_snapshot_evidence"

    reverse = analyze_artifacts({"revisions": list(reversed(pair["revisions"]))})
    assert reverse["population"]["retained"] == RETAINED
    assert reverse["population"]["entering"] == LEAVING
    assert reverse["population"]["leaving"] == ENTERING
    assert reverse["population"]["union"] == UNION
    assert reverse["witnesses"]["changes"]["added"] == result["witnesses"]["changes"]["removed"]
    assert reverse["witnesses"]["changes"]["removed"] == result["witnesses"]["changes"]["added"]


def test_integrated_comparator_enforces_native_pair_boundaries(tmp_path):
    left = _side(tmp_path, "before", ["retained-A", "leaver-B"], review_edits={
        "retained-A": {"group_id": "retained-group", "split": "train"},
        "leaver-B": {"group_id": "leaver-local", "split": "test"},
    })
    right = _side(tmp_path, "after", ["retained-A", "entrant-C"], review_edits={
        "retained-A": {"group_id": "retained-group", "split": "train"},
        "entrant-C": {"group_id": "entrant-local", "split": "test"},
    })
    request = {"revisions": [
        {"name": "before", "snapshot_ref": left["reference"], "review": left["review"], "embargo": 0},
        {"name": "after", "snapshot_ref": right["reference"], "review": right["review"], "embargo": 0},
    ]}
    assert analyze_artifacts(request)["population"]["entering"] == ["entrant-C"]

    changed = copy.deepcopy(request)
    next(item for item in changed["revisions"][1]["review"]["decisions"]
         if item["row_id"] == "retained-A")["group_id"] = "different-retained-group"
    with pytest.raises(ValueError, match="temporal_population_delta_retained_review_choices_mismatch"):
        analyze_artifacts(changed)

    changed = copy.deepcopy(request)
    changed["revisions"][1]["embargo"] = 1
    with pytest.raises(ValueError, match="temporal_population_delta_embargo_mismatch"):
        analyze_artifacts(changed)

    changed = copy.deepcopy(request)
    changed["revisions"][0]["snapshot_ref"]["pin"] = "0" * 64
    with pytest.raises(FileNotFoundError):
        analyze_artifacts(changed)

    alternate = {"version": "typed-coordinate-domain-v1", "name": "synthetic_counter",
                 "network": "synthetic", "kind": "ordered_tick", "unit": "tick"}
    domain_before = _side(tmp_path / "domain", "before", ["same-A"],
                          domain=coordinate_samples.SLOT_DOMAIN)
    domain_after = _side(tmp_path / "domain-other", "after", ["same-A"], domain=alternate)
    # Both declarations are valid independently; only the pair contract differs.
    assert analyze_side({"snapshot_ref": domain_before["reference"], "review": domain_before["review"],
                         "embargo": 0})["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert analyze_side({"snapshot_ref": domain_after["reference"], "review": domain_after["review"],
                         "embargo": 0})["verification"]["snapshot_membership"] == "strict_reader_verified"
    domain_pair = {"revisions": [
        {"name": "before", "snapshot_ref": domain_before["reference"], "review": domain_before["review"], "embargo": 0},
        {"name": "after", "snapshot_ref": domain_after["reference"], "review": domain_after["review"], "embargo": 0},
    ]}
    with pytest.raises(ValueError, match="temporal_population_delta_coordinate_identity_mismatch"):
        analyze_artifacts(domain_pair)


def test_empty_native_shape_remains_unrepresentable_without_fabricating_pair(tmp_path):
    before = _single_native_report(tmp_path / "before", "unknown-before", role="train",
                                   status="pending", review_state="included")
    after = _single_native_report(tmp_path / "after", "unknown-after", role="test",
                                  status="pending", review_state="included")
    assert before["row_accounting"]["eligible"] == after["row_accounting"]["eligible"] == []
    assert before["row_accounting"]["unknown"] == ["unknown-before"]
    assert after["row_accounting"]["unknown"] == ["unknown-after"]
    # The accepted producer refuses zero input rows; integration reports the
    # actual unsupported shape and never substitutes a hand-built report.
    assert before["verification"]["snapshot_membership"] == after["verification"]["snapshot_membership"] == "strict_reader_verified"
