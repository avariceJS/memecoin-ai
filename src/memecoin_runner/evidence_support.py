"""Pure, finite-union support accounting for two evidence declarations.

This module deliberately validates its own input boundary and has no dependency
on the packet parser.  It accounts only for supplied roster identities; it
cannot infer the size or membership of an underlying population.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from typing import Any


_STATUSES = ("observed", "censored", "missing", "unknown")
_DECLARATION_KEYS = {"axes", "roster_complete", "rows", "declared_counts"}
_ROW_KEYS = {"decision_id", "cohort", "target", "decision_ns", "status"}
_COUNT_KEYS = {"cohort", "target", "total", "observed", "censored", "missing", "unknown"}


def _fail(reason: str) -> None:
    raise ValueError(f"evidence_support_{reason}")


def _strict_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _validate_declaration(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != _DECLARATION_KEYS:
        _fail(f"{label}_declaration_shape")
    if type(value["roster_complete"]) is not bool:
        _fail(f"{label}_roster_complete")
    if not isinstance(value["rows"], list):
        _fail(f"{label}_rows")

    axes = value["axes"]
    if not isinstance(axes, dict):
        _fail(f"{label}_axes")
    targets = axes.get("targets")
    target_ids: set[str] | None = None
    if targets is not None:
        if not isinstance(targets, list):
            _fail(f"{label}_targets")
        target_ids = set()
        previous: str | None = None
        for target in targets:
            if not isinstance(target, dict) or set(target) != {"id", "definition_sha256", "horizon_ns"}:
                _fail(f"{label}_target_shape")
            target_id = target["id"]
            digest = target["definition_sha256"]
            if not _nonempty_string(target_id) or target_id in target_ids:
                _fail(f"{label}_target_id")
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                _fail(f"{label}_target_digest")
            if not _strict_int(target["horizon_ns"]):
                _fail(f"{label}_target_horizon")
            if previous is not None and target_id < previous:
                _fail(f"{label}_target_order")
            target_ids.add(target_id)
            previous = target_id

    window = axes.get("window")
    if window is not None:
        if (not isinstance(window, dict) or set(window) != {"start_ns", "end_ns"}
                or not _strict_int(window["start_ns"]) or not _strict_int(window["end_ns"])
                or window["start_ns"] >= window["end_ns"]):
            _fail(f"{label}_window")

    rows_by_identity: dict[tuple[str, str], dict[str, Any]] = {}
    recomputed: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for row in value["rows"]:
        if not isinstance(row, dict) or set(row) != _ROW_KEYS:
            _fail(f"{label}_row_shape")
        for field in ("decision_id", "cohort", "target"):
            if not _nonempty_string(row[field]):
                _fail(f"{label}_row_{field}")
        if not _strict_int(row["decision_ns"]):
            _fail(f"{label}_row_decision_ns")
        if row["status"] not in _STATUSES or not isinstance(row["status"], str):
            _fail(f"{label}_row_status")
        if target_ids is not None and row["target"] not in target_ids:
            _fail(f"{label}_row_target_undeclared")
        if window is not None and not window["start_ns"] <= row["decision_ns"] < window["end_ns"]:
            _fail(f"{label}_row_outside_window")
        identity = (row["decision_id"], row["target"])
        if identity in rows_by_identity:
            _fail(f"{label}_duplicate_identity")
        rows_by_identity[identity] = dict(row)
        recomputed[(row["cohort"], row["target"])][row["status"]] += 1

    counts = value["declared_counts"]
    if counts is not None:
        if not isinstance(counts, list):
            _fail(f"{label}_declared_counts")
        seen_scopes: set[tuple[str, str]] = set()
        for item in counts:
            if not isinstance(item, dict) or set(item) != _COUNT_KEYS:
                _fail(f"{label}_count_shape")
            if not _nonempty_string(item["cohort"]) or not _nonempty_string(item["target"]):
                _fail(f"{label}_count_scope")
            scope = (item["cohort"], item["target"])
            if scope in seen_scopes:
                _fail(f"{label}_duplicate_count_scope")
            seen_scopes.add(scope)
            if target_ids is not None and item["target"] not in target_ids:
                _fail(f"{label}_count_target_undeclared")
            if any(not _strict_int(item[state]) for state in ("total", *_STATUSES)):
                _fail(f"{label}_count_value")
            if item["total"] != sum(item[state] for state in _STATUSES):
                _fail(f"{label}_count_total")
            actual = recomputed.get(scope, Counter())
            if any(item[state] != actual[state] for state in _STATUSES) or item["total"] != sum(actual.values()):
                _fail(f"{label}_count_mismatch")
        # Every nonempty observed scope must be represented when aggregates are supplied.
        if not set(recomputed).issubset(seen_scopes):
            _fail(f"{label}_count_scope_omitted")

    return {
        "roster_complete": value["roster_complete"],
        "rows": rows_by_identity,
        "declared_counts": deepcopy(counts),
    }


def reconcile(left_declaration: Any, right_declaration: Any) -> dict[str, Any]:
    """Reconcile two declarations over exactly the identities supplied.

    Common identities with cohort/time disagreements remain common membership,
    but are surfaced as mismatches and cannot contribute to observed common
    support.  Their membership scope uses the left cohort; side state counts
    always use the cohort each side actually declared.
    """
    left = _validate_declaration(left_declaration, "left")
    right = _validate_declaration(right_declaration, "right")
    lrows, rrows = left["rows"], right["rows"]
    identities = set(lrows) | set(rrows)
    common = set(lrows) & set(rrows)
    left_only = set(lrows) - set(rrows)
    right_only = set(rrows) - set(lrows)

    unknown_left = not right["roster_complete"]
    unknown_right = not left["roster_complete"]
    membership: dict[tuple[str, str], str] = {}
    for identity in identities:
        if identity in common:
            membership[identity] = "common"
        elif identity in left_only:
            membership[identity] = "unknown" if unknown_left else "left_only"
        else:
            membership[identity] = "unknown" if unknown_right else "right_only"

    side_totals = {}
    for label, data in (("left", left), ("right", right)):
        states = Counter(row["status"] for row in data["rows"].values())
        side_totals[label] = {"roster_denominator": len(data["rows"]), **{s: states[s] for s in _STATUSES}}

    # Explicit all-zero scopes in a validated declaration remain visible.
    scopes: set[tuple[str, str]] = set()
    for side in (left, right):
        scopes.update((row["cohort"], row["target"]) for row in side["rows"].values())
        if side["declared_counts"] is not None:
            scopes.update((item["cohort"], item["target"]) for item in side["declared_counts"])

    union_by_scope: Counter[tuple[str, str]] = Counter()
    membership_by_scope: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    pair_by_scope: dict[tuple[str, str], Counter[tuple[str, str]]] = defaultdict(Counter)
    for identity in identities:
        lrow, rrow = lrows.get(identity), rrows.get(identity)
        status = membership[identity]
        if lrow is not None and rrow is not None:
            scope = (lrow["cohort"], identity[1])
            pair_by_scope[scope][(lrow["status"], rrow["status"])] += 1
        elif lrow is not None:
            scope = (lrow["cohort"], identity[1])
        else:
            scope = (rrow["cohort"], identity[1])
        union_by_scope[scope] += 1
        membership_by_scope[scope][status] += 1

    side_scope_counts: dict[str, Counter[tuple[str, str]]] = {"left": Counter(), "right": Counter()}
    side_scope_state: dict[str, dict[tuple[str, str], Counter[str]]] = {
        "left": defaultdict(Counter), "right": defaultdict(Counter)
    }
    for label, data in (("left", left), ("right", right)):
        for row in data["rows"].values():
            scope = (row["cohort"], row["target"])
            side_scope_counts[label][scope] += 1
            side_scope_state[label][scope][row["status"]] += 1

    entries = []
    for cohort, target in sorted(scopes | set(union_by_scope)):
        scope = (cohort, target)
        pair_counts = {
            f"{ls}|{rs}": pair_by_scope[scope][(ls, rs)]
            for ls in _STATUSES for rs in _STATUSES
        }
        entry: dict[str, Any] = {
            "cohort": cohort,
            "target": target,
            "union_denominator": union_by_scope[scope],
            "common_count": membership_by_scope[scope]["common"],
            "left_only_count": membership_by_scope[scope]["left_only"],
            "right_only_count": membership_by_scope[scope]["right_only"],
            "unknown_count": membership_by_scope[scope]["unknown"],
            "left": {"roster_denominator": side_scope_counts["left"][scope],
                     **{s: side_scope_state["left"][scope][s] for s in _STATUSES}},
            "right": {"roster_denominator": side_scope_counts["right"][scope],
                      **{s: side_scope_state["right"][scope][s] for s in _STATUSES}},
            "common_status_pairs": pair_counts,
        }
        entries.append(entry)

    mismatches = []
    common_observed_count = 0
    for identity in sorted(common):
        lrow, rrow = lrows[identity], rrows[identity]
        mismatch = lrow["cohort"] != rrow["cohort"] or lrow["decision_ns"] != rrow["decision_ns"]
        if mismatch:
            mismatches.append({
                "decision_id": identity[0], "target": identity[1],
                "left_cohort": lrow["cohort"], "right_cohort": rrow["cohort"],
                "left_decision_ns": lrow["decision_ns"], "right_decision_ns": rrow["decision_ns"],
            })
        elif lrow["status"] == "observed" and rrow["status"] == "observed":
            common_observed_count += 1

    overall_membership = Counter(membership.values())
    summary = {
        "supplied_union_count": len(identities),
        "common_count": len(common),
        "left_only_count": overall_membership["left_only"],
        "right_only_count": overall_membership["right_only"],
        "unknown_count": overall_membership["unknown"],
        "common_observed_count": common_observed_count,
        "left": side_totals["left"],
        "right": side_totals["right"],
        "union_scope": "finite identities supplied by either declaration; not the full underlying population",
        "unknown_membership_prerequisites": {
            "left_only_membership_unknown": unknown_left,
            "right_only_membership_unknown": unknown_right,
        },
    }
    rules = [
        "The union contains only identities supplied by either roster; it is not a denominator for the unknown full population.",
        "An absent identity is left_only or right_only only when the opposite roster is declared complete; otherwise its membership is unknown.",
        "An observed, censored, missing, or unknown row state is explicit evidence on that side; absence never fabricates a row state.",
        "Common membership is scoped to the left cohort. Per-side state counts remain scoped to each side's own cohort.",
        "Common identities with cohort or decision_ns disagreement remain common members, are listed with both exact values, and are excluded from common_observed_count.",
        "The common status-pair matrix counts every common identity, including identity mismatches; it is descriptive and does not establish comparable support.",
        "All counts are exact finite counts; no ratios, loss calculations, or scientific conclusions are produced.",
    ]
    return {
        "summary": summary,
        "by_cohort_target": entries,
        "identity_mismatches": mismatches,
        "rules": rules,
    }
