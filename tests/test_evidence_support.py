from copy import deepcopy

import unittest

from memecoin_runner.evidence_support import reconcile


_HASH = "a" * 64
_STATUSES = ("observed", "censored", "missing", "unknown")


def declaration(rows=(), *, complete=True, targets=None, counts=None):
    if targets is None:
        targets = sorted({row["target"] for row in rows})
    return {
        "axes": {
            "population": None,
            "window": None,
            "targets": [
                {"id": target, "definition_sha256": _HASH, "horizon_ns": 1}
                for target in targets
            ],
            "representation": None,
            "clock": None,
        },
        "roster_complete": complete,
        "rows": [dict(row) for row in rows],
        "declared_counts": deepcopy(counts),
    }


def row(identity, *, cohort="c", target="t", at=10, status="observed"):
    return {"decision_id": identity, "cohort": cohort, "target": target,
            "decision_ns": at, "status": status}


def scopes(result):
    return {(item["cohort"], item["target"]): item
            for item in result["by_cohort_target"]}


class EvidenceSupportTests(unittest.TestCase):
  def test_empty_and_disjoint_complete_rosters_preserve_exact_zeros(self):
    empty = reconcile(declaration(), declaration())
    assert empty["summary"]["supplied_union_count"] == 0
    assert empty["summary"]["common_observed_count"] == 0
    assert empty["by_cohort_target"] == []
    assert empty["summary"]["union_scope"].startswith("finite identities")

    disjoint = reconcile(declaration([row("a")]), declaration([row("b")]))
    assert disjoint["summary"]["supplied_union_count"] == 2
    assert disjoint["summary"]["left_only_count"] == 1
    assert disjoint["summary"]["right_only_count"] == 1
    item = scopes(disjoint)[("c", "t")]
    assert (item["union_denominator"], item["common_count"], item["unknown_count"]) == (2, 0, 0)
    assert item["common_status_pairs"]["observed|observed"] == 0


  def test_partial_rosters_keep_unknown_membership_without_fake_states(self):
    result = reconcile(
        declaration([row("common", status="censored"), row("left")], complete=False),
        declaration([row("common", status="missing"), row("right")], complete=False),
    )
    summary = result["summary"]
    assert (summary["common_count"], summary["unknown_count"]) == (1, 2)
    assert (summary["left_only_count"], summary["right_only_count"]) == (0, 0)
    assert summary["left"]["missing"] == 0
    assert summary["right"]["censored"] == 0
    assert scopes(result)[("c", "t")]["unknown_count"] == 2


  def test_permuting_rows_does_not_change_support_result(self):
    left_rows = [row("a"), row("b", status="censored")]
    right_rows = [row("b", status="missing"), row("a")]
    assert reconcile(declaration(left_rows), declaration(right_rows)) == reconcile(
        declaration(list(reversed(left_rows))), declaration(list(reversed(right_rows)))
    )


  def test_all_common_status_pairs_are_counted_and_observed_requires_both(self):
    left_rows, right_rows = [], []
    for i, ls in enumerate(_STATUSES):
        for j, rs in enumerate(_STATUSES):
            identity = f"{i}-{j}"
            left_rows.append(row(identity, status=ls))
            right_rows.append(row(identity, status=rs))
    result = reconcile(declaration(left_rows), declaration(right_rows))
    item = scopes(result)[("c", "t")]
    assert all(item["common_status_pairs"][f"{ls}|{rs}"] == 1
               for ls in _STATUSES for rs in _STATUSES)
    assert result["summary"]["common_observed_count"] == 1
    assert result["summary"]["common_count"] == 16


  def test_reused_decision_across_targets_is_two_distinct_identities(self):
    result = reconcile(
        declaration([row("same", target="a"), row("same", target="b")]),
        declaration([row("same", target="a"), row("same", target="b")]),
    )
    assert result["summary"]["supplied_union_count"] == 2
    assert result["summary"]["common_observed_count"] == 2
    assert set(scopes(result)) == {("c", "a"), ("c", "b")}


  def test_cohort_and_time_mismatches_are_explicit_and_not_common_observed(self):
    result = reconcile(
        declaration([row("cohort-mismatch", cohort="left-c"), row("time-mismatch")]),
        declaration([row("cohort-mismatch", cohort="right-c"), row("time-mismatch", at=11)]),
    )
    assert result["summary"]["common_count"] == 2
    assert result["summary"]["common_observed_count"] == 0
    assert result["identity_mismatches"] == [
        {"decision_id": "cohort-mismatch", "target": "t", "left_cohort": "left-c",
         "right_cohort": "right-c", "left_decision_ns": 10, "right_decision_ns": 10},
        {"decision_id": "time-mismatch", "target": "t", "left_cohort": "c",
         "right_cohort": "c", "left_decision_ns": 10, "right_decision_ns": 11},
    ]
    # The mismatch's membership is scoped to the left cohort, while side counts
    # retain their declared cohort.
    by_scope = scopes(result)
    assert by_scope[("left-c", "t")]["common_count"] == 1
    assert by_scope[("right-c", "t")]["common_count"] == 0
    assert by_scope[("right-c", "t")]["right"]["roster_denominator"] == 1


  def test_explicit_zero_scope_survives(self):
    zero = {"cohort": "empty", "target": "t", "total": 0,
            "observed": 0, "censored": 0, "missing": 0, "unknown": 0}
    result = reconcile(declaration(counts=[zero], targets=["t"]), declaration())
    item = scopes(result)[("empty", "t")]
    assert item["union_denominator"] == 0
    assert item["left"]["roster_denominator"] == 0
    assert item["common_status_pairs"]["unknown|unknown"] == 0


  def test_rejects_duplicate_and_malformed_relevant_fields(self):
    cases = [
        (lambda d: d["rows"].append(dict(d["rows"][0])), "duplicate_identity"),
        (lambda d: d["rows"][0].update(decision_ns=True), "row_decision_ns"),
        (lambda d: d["rows"][0].update(status="invented"), "row_status"),
        (lambda d: d.update(roster_complete=1), "roster_complete"),
        (lambda d: d["rows"][0].update(cohort=""), "row_cohort"),
    ]
    for mutation, reason in cases:
      with self.subTest(reason=reason):
        bad = declaration([row("x")])
        mutation(bad)
        with self.assertRaisesRegex(ValueError, f"evidence_support_left_{reason}"):
          reconcile(bad, declaration())


  def test_rejects_malformed_or_contradictory_declared_counts(self):
    wrong = {"cohort": "c", "target": "t", "total": 1,
             "observed": 0, "censored": 0, "missing": 0, "unknown": 1}
    with self.assertRaisesRegex(ValueError, "evidence_support_left_count_mismatch"):
        reconcile(declaration([row("x")], counts=[wrong]), declaration())


  def test_input_is_not_mutated(self):
    left, right = declaration([row("x")]), declaration([row("x", status="censored")])
    before = deepcopy((left, right))
    reconcile(left, right)
    assert (left, right) == before
