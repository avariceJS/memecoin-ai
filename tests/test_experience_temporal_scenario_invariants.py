"""Hand-derived invariants for strict paired temporal scenario reports."""

from __future__ import annotations

import copy
import json

from memecoin_experience.temporal_scenario_delta import analyze_artifacts
from temporal_snapshot_challenge_fixture import build_challenge


def _payload(request, before=None, after=None):
    review = request["review"]
    return {"snapshot_ref": copy.deepcopy(request["snapshot_ref"]), "scenarios": [
        {"name": "left", "review": copy.deepcopy(before or review), "embargo": 0},
        {"name": "right", "review": copy.deepcopy(after or review), "embargo": 0},
    ]}


def _reverse_delta(delta):
    return {
        "added": {(x["train_row_id"], x["test_row_id"], x["reason"], x["evidence_status"])
                  for x in delta["removed"]},
        "removed": {(x["train_row_id"], x["test_row_id"], x["reason"], x["evidence_status"])
                    for x in delta["added"]},
        "unchanged": {(x["train_row_id"], x["test_row_id"], x["reason"], x["evidence_status"])
                      for x in delta["unchanged"]},
    }


def _pair_sets(delta):
    return {key: {(x["train_row_id"], x["test_row_id"], x["reason"], x["evidence_status"])
                  for x in delta[key]} for key in ("added", "removed", "unchanged")}


def _matrix(report):
    return {(item["from"], item["to"]): tuple(item["row_ids"])
            for item in report["row_transitions"]["matrix"]}


def _segment_identity(segment):
    # Persisted/native identity fields; generated segment_id is intentionally omitted.
    return json.dumps([segment.get(key) for key in (
        "row_id", "kind", "index", "domain_pin", "start_coordinate",
        "end_coordinate_exclusive", "source_path", "artifact_sha",
        "completion_evidence", "target_name")], sort_keys=True)


def test_self_comparison_has_exactly_unchanged_pairs_and_diagonal_population(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    report = analyze_artifacts(_payload(request))
    rows = report["common_snapshot"]["row_ids"]

    expected_pairs = {
        ("train-A", "test-B", "overlap", "complete"),
        ("train-A", "pending-D", "overlap", "partial"),
    }
    assert _pair_sets(report["conflict_changes"]["row_pairs"]) == {
        "added": set(), "removed": set(), "unchanged": expected_pairs,
    }
    assert _matrix(report) == {
        ("eligible", "eligible"): ("test-B", "test-C", "test-gap", "train-A"),
        ("excluded", "excluded"): ("excluded-G",),
        ("unassigned", "unassigned"): ("unassigned-F",),
        ("unknown", "unknown"): ("pending-D", "validation-E"),
    }
    assert {row["row_id"] for row in report["row_transitions"]["rows"]} == set(rows)
    assert report["denominators"]["transition_matrix_rows"] == len(rows) == 8
    assert report["denominators"]["partition_rows"] == {
        "eligible": {"before": 4, "after": 4}, "excluded": {"before": 1, "after": 1},
        "unassigned": {"before": 1, "after": 1}, "unknown": {"before": 2, "after": 2},
    }


def test_reversing_scenario_swaps_exact_pair_sets_and_transposes_matrix(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    changed = copy.deepcopy(request["review"])
    next(x for x in changed["decisions"] if x["row_id"] == "train-A")["disposition"] = "excluded"
    forward = analyze_artifacts(_payload(request, after=changed))
    reverse = analyze_artifacts(_payload(request, before=changed, after=request["review"]))

    for key in ("row_pairs", "segment_pairs"):
        assert _pair_sets(reverse["conflict_changes"][key]) == _reverse_delta(
            forward["conflict_changes"][key])
    assert {(end, start): ids for (start, end), ids in _matrix(forward).items()} == _matrix(reverse)
    assert _pair_sets(forward["conflict_changes"]["row_pairs"])["removed"] == {
        ("train-A", "test-B", "overlap", "complete"),
        ("train-A", "pending-D", "overlap", "partial"),
    }
    assert _pair_sets(forward["conflict_changes"]["row_pairs"])["added"] == set()


def test_declaration_array_permutations_keep_semantic_report_invariant(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    permuted = copy.deepcopy(request["review"])
    permuted["decisions"].reverse()
    permuted["assignments"].reverse()
    baseline = analyze_artifacts(_payload(request))
    reordered = analyze_artifacts(_payload(request, before=permuted, after=permuted))

    # Native binding preserves supplied declaration bytes, so compare semantic
    # fields whose order should not depend on those declaration lists.
    for key in ("common_snapshot", "declaration_changes", "conflict_changes",
                "row_transitions", "denominators", "limitations"):
        assert reordered[key] == baseline[key]
    assert [s["report"]["row_accounting"] for s in reordered["scenarios"]] == [
        s["report"]["row_accounting"] for s in baseline["scenarios"]]


def test_partitions_conserve_roster_conflicts_are_subset_and_segments_do_not_inflate_rows(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    report = analyze_artifacts(_payload(request))
    ids = set(report["common_snapshot"]["row_ids"])
    for scenario in report["scenarios"]:
        accounting = scenario["report"]["row_accounting"]
        parts = [set(accounting[key]) for key in ("eligible", "excluded", "unassigned", "unknown")]
        assert set.union(*parts) == ids
        assert sum(map(len, parts)) == len(ids)
        assert all(parts[i].isdisjoint(parts[j]) for i in range(4) for j in range(i + 1, 4))
        assert set(accounting["conflicting"]) <= set(accounting["eligible"])
        assert accounting["counts"]["conflicting"] <= accounting["counts"]["eligible"]

    # Train A has two complete segment overlaps with test B, but it contributes
    # one complete row pair. The partial A/D overlap adds one distinct row pair.
    d = report["denominators"]
    assert (d["segment_pair_conflicts_before"], d["row_pair_conflicts_before"]) == (3, 2)
    assert d["transition_matrix_rows"] == d["snapshot_rows"] == 8


def test_role_and_inclusion_changes_preserve_segment_identity_and_never_claim_resolution(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    changed = copy.deepcopy(request["review"])
    next(x for x in changed["assignments"] if x["group_id"] == "test-B")["split"] = "train"
    next(x for x in changed["decisions"] if x["row_id"] == "test-C")["disposition"] = "excluded"
    report = analyze_artifacts(_payload(request, after=changed))

    before_segments, after_segments = [s["report"]["mapping"]["segments"] for s in report["scenarios"]]
    # Same sealed snapshot means persisted segment provenance remains stable even
    # as declared role/inclusion changes alter which conflict observations qualify.
    assert {_segment_identity(s) for s in before_segments} == {_segment_identity(s) for s in after_segments}
    assert all("segment_id" not in pair["train_segment"] and "segment_id" not in pair["test_segment"]
               for side in ("added", "removed", "unchanged")
               for pair in report["conflict_changes"]["segment_pairs"][side])

    transitions = {x["row_id"]: x for x in report["row_transitions"]["rows"]}
    assert transitions["test-B"]["before"]["partition"] == "eligible"
    assert transitions["test-B"]["after"]["partition"] == "eligible"
    assert transitions["test-C"]["before"]["partition"] == "eligible"
    assert transitions["test-C"]["after"]["partition"] == "excluded"
    assert "not resolution" in " ".join(report["limitations"])
    assert "does not rank scenarios" in " ".join(report["limitations"])


def test_unknown_partial_excluded_and_unassigned_transitions_remain_censored(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path)
    changed = copy.deepcopy(request["review"])
    # Change A to a validation role; exclude B; remove C's assignment.
    next(x for x in changed["assignments"] if x["group_id"] == "train-A")["split"] = "validation"
    next(x for x in changed["decisions"] if x["row_id"] == "test-B")["disposition"] = "excluded"
    changed["assignments"] = [x for x in changed["assignments"] if x["group_id"] != "test-C"]
    report = analyze_artifacts(_payload(request, after=changed))
    transitions = {x["row_id"]: x for x in report["row_transitions"]["rows"]}
    expected = {
        "train-A": ("eligible", "unknown"), "test-B": ("eligible", "excluded"),
        "test-C": ("eligible", "unassigned"), "test-gap": ("eligible", "eligible"),
        "excluded-G": ("excluded", "excluded"), "unassigned-F": ("unassigned", "unassigned"),
        "pending-D": ("unknown", "unknown"), "validation-E": ("unknown", "unknown"),
    }
    assert {row: (transitions[row]["before"]["partition"], transitions[row]["after"]["partition"])
            for row in expected} == expected
    removed_complete = _pair_sets(report["conflict_changes"]["row_pairs"])["removed"]
    assert ("train-A", "test-B", "overlap", "complete") in removed_complete
    # The report retains resulting unknown/excluded populations and states that
    # disappearance through those states is observation loss, not improvement.
    assert report["denominators"]["transition_matrix_rows"] == 8
    assert "not resolution or safety improvement" in " ".join(report["limitations"])


def test_no_conflict_roster_is_conserved_degenerate_case(tmp_path):
    _snapshot, _review, request = build_challenge(tmp_path / "populated")
    all_train = copy.deepcopy(request["review"])
    for assignment in all_train["assignments"]:
        assignment["split"] = "train"
    no_conflict = analyze_artifacts(_payload(request, before=all_train, after=all_train))
    assert no_conflict["conflict_changes"]["row_pairs"] == {
        "added": [], "removed": [], "unchanged": [],
    }
    assert no_conflict["denominators"]["transition_matrix_rows"] == 8
    assert no_conflict["denominators"]["row_pair_conflicts_before"] == 0
