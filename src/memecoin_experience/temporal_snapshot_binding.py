"""Bind declared split assignments to exact sealed temporal extents."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from . import snapshot_evidence, split_snapshot_binding, temporal_snapshot_mapping


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _request(payload: Any, evidence_key: str) -> tuple[dict, dict, int]:
    if type(payload) is not dict or set(payload) != {evidence_key, "review", "embargo"}:
        raise ValueError("temporal_snapshot_binding_request_keys")
    embargo = payload["embargo"]
    if type(embargo) is not int or not 0 <= embargo <= 1_000_000_000_000:
        raise ValueError("temporal_snapshot_binding_embargo")
    review = payload["review"]
    if type(review) is not dict:
        raise ValueError("temporal_snapshot_binding_review")
    return payload[evidence_key], review, embargo


def _build(evidence: dict, review: dict, embargo: int, membership: str) -> dict:
    if type(evidence) is not dict or type(evidence.get("rows")) is not list:
        raise ValueError("temporal_snapshot_binding_evidence")
    if len(evidence["rows"]) > temporal_snapshot_mapping._MAX_ROWS:
        raise ValueError("temporal_snapshot_binding_snapshot_bound")
    binding = split_snapshot_binding.analyze({"snapshot_evidence": evidence, "review": review})
    row_ids = evidence["snapshot"]["row_ids"]
    assignments = binding["review_declarations"]["assignments"]
    decisions = binding["review_declarations"]["decisions"]
    decision_rows: dict[str, list[dict]] = {}
    for item in decisions:
        if type(item) is dict and type(item.get("row_id")) is str:
            decision_rows.setdefault(item["row_id"], []).append(item)
    assignment_groups: dict[str, list[dict]] = {}
    for item in assignments:
        if type(item) is dict and type(item.get("group_id")) is str:
            assignment_groups.setdefault(item["group_id"], []).append(item)
    # Only the binding analyzer's unambiguous assigned population is eligible
    # to enter the interval diagnostic. Duplicate/invalid declarations can
    # remain visible in binding evidence but must not create guessed roles.
    assigned_ids = set(account_id for account_id in binding["row_accounting"]["assigned"])
    split_by_row = {}
    for row_id in assigned_ids:
        row_decisions = decision_rows.get(row_id, [])
        if len(row_decisions) != 1 or row_decisions[0].get("disposition") != "included":
            continue
        group_id = row_decisions[0].get("group_id")
        group_assignments = assignment_groups.get(group_id, [])
        if len(group_assignments) == 1:
            split_by_row[row_id] = group_assignments[0]["split"]

    mapped = temporal_snapshot_mapping.map_segments(evidence, split_by_row)
    all_conflicts = temporal_snapshot_mapping.conflicts(mapped, split_by_row, embargo)
    account = binding["row_accounting"]
    excluded = set(account["excluded"])
    unassigned = set(account["unassigned"])
    base_unknown = set(account["unknown"])
    eligible: set[str] = set()
    unknown_reasons: dict[str, list[str]] = {}
    for row_id in row_ids:
        if row_id in excluded or row_id in unassigned or row_id in base_unknown:
            continue
        split = split_by_row.get(row_id)
        if split not in {"train", "test"}:
            base_unknown.add(row_id)
            unknown_reasons[row_id] = ["unsupported_role" if split == "validation" else "missing_or_ambiguous_assignment"]
        elif mapped["states"].get(row_id, {}).get("status") != "complete":
            base_unknown.add(row_id)
            unknown_reasons[row_id] = mapped["states"].get(row_id, {}).get("unknown_reasons", ["incomplete_temporal_mapping"])
        else:
            eligible.add(row_id)

    conflicts = [item for item in all_conflicts
                 if item["train_row_id"] in eligible and item["test_row_id"] in eligible]
    partial_conflicts = [item for item in all_conflicts if item not in conflicts]
    conflicting = sorted({item["train_row_id"] for item in conflicts})
    unknown = sorted(base_unknown)
    row_state = {}
    for row_id in row_ids:
        state = deepcopy(mapped["states"].get(row_id, {"status": "unknown", "unknown_reasons": ["missing_row_metadata"], "segment_ids": [], "clock_facts": {}, "targets": []}))
        if row_id in excluded:
            state["status"] = "excluded"
        elif row_id in unassigned:
            state["status"] = "unassigned"
        elif row_id in eligible:
            state["status"] = "eligible"
            state["split"] = split_by_row[row_id]
        else:
            state["status"] = "unknown"
            state["unknown_reasons"] = sorted(set(state.get("unknown_reasons", []) + unknown_reasons.get(row_id, [])))
            if row_id in split_by_row:
                state["declared_split"] = split_by_row[row_id]
        row_state[row_id] = state

    categories = {"eligible": sorted(eligible), "conflicting": conflicting,
                  "unassigned": sorted(unassigned), "excluded": sorted(excluded), "unknown": unknown}
    counts = {key: len(value) for key, value in categories.items()}
    counts.update(snapshot_rows=len(row_ids), conflict_pairs=len(conflicts), partial_conflict_pairs=len(partial_conflicts))
    body = {
        "schema": "brain-snapshot-temporal-review.v1",
        "snapshot_evidence": deepcopy(evidence),
        "binding": binding,
        "verification": {"snapshot_membership": membership, "assignments": "declared", "embargo": "declared"},
        "mapping": {"segments": mapped["segments"], "rows": row_state},
        "conflicts": conflicts,
        "partial_conflicts": partial_conflicts,
        "row_accounting": {**categories, "counts": counts},
        "denominators": {"snapshot_rows": len(row_ids)},
        "limitations": [
            "Assignments, inclusion, grouping, split-plan and embargo are declarations supplied by the review request.",
            "Supplied hashes establish internal consistency only; strict storage authentication is available only through analyze_artifacts.",
            "Only exact registered SLOT_DOMAIN half-open extents are compared; UTC clocks and unsupported targets are never converted or inferred.",
            "Unknown rows are not reported clear; partial conflicts are evidence and do not make a row eligible.",
            "Temporal overlap and embargo diagnostics do not establish safety, admission, certification or model qualification.",
        ],
    }
    body["content_sha256"] = _digest(body)
    return body


def analyze(payload: dict) -> dict:
    """Analyze caller-supplied evidence without claiming a verified storage read."""
    evidence, review, embargo = _request(payload, "snapshot_evidence")
    return _build(deepcopy(evidence), review, embargo, "supplied")


def analyze_artifacts(payload: dict) -> dict:
    """Read/authenticate a sealed snapshot, then run the same declared review."""
    reference, review, embargo = _request(payload, "snapshot_ref")
    evidence = snapshot_evidence.read(reference)
    return _build(evidence, review, embargo, "strict_reader_verified")
