"""Compare persisted temporal evidence across two pinned snapshot revisions.

Each revision is read independently by the native strict reader. The comparison
describes evidence changes and native diagnostics; it does not infer chronology,
causality, safety, or provider truth from caller supplied names or row labels.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from . import temporal_snapshot_binding

_MAX_NAME = 128
_STATES = ("eligible", "excluded", "unassigned", "unknown")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _request(payload: Any) -> list[dict]:
    if type(payload) is not dict or set(payload) != {"revisions"}:
        raise ValueError("temporal_revision_delta_request_keys")
    revisions = payload["revisions"]
    if type(revisions) is not list or len(revisions) != 2:
        raise ValueError("temporal_revision_delta_revisions")
    names = []
    normalized = []
    for revision in revisions:
        if type(revision) is not dict or set(revision) != {"name", "snapshot_ref", "review", "embargo"}:
            raise ValueError("temporal_revision_delta_declaration")
        name, reference, review, embargo = (revision[k] for k in ("name", "snapshot_ref", "review", "embargo"))
        if type(name) is not str or not name.strip() or len(name) > _MAX_NAME:
            raise ValueError("temporal_revision_delta_name")
        if type(reference) is not dict or type(review) is not dict:
            raise ValueError("temporal_revision_delta_reference_or_review")
        if type(embargo) is not int or not 0 <= embargo <= 1_000_000_000_000:
            raise ValueError("temporal_revision_delta_embargo")
        names.append(name)
        normalized.append({"name": name, "snapshot_ref": reference,
                           "review": review, "embargo": embargo})
    if names[0] == names[1]:
        raise ValueError("temporal_revision_delta_duplicate_name")
    return normalized


def _check_report(report: Any) -> tuple[list[str], dict[str, str], dict, dict, dict]:
    if (type(report) is not dict or report.get("schema") != "brain-snapshot-temporal-review.v1"
            or type(report.get("snapshot_evidence")) is not dict):
        raise ValueError("temporal_revision_delta_native_report")
    evidence = report["snapshot_evidence"]
    snap = evidence.get("snapshot")
    ids = snap.get("row_ids") if type(snap) is dict else None
    if (type(ids) is not list or any(type(row_id) is not str or not row_id for row_id in ids)
            or ids != sorted(set(ids))):
        raise ValueError("temporal_revision_delta_snapshot_roster")
    if report.get("verification", {}).get("snapshot_membership") != "strict_reader_verified":
        raise ValueError("temporal_revision_delta_unverified_membership")
    account, mapping = report.get("row_accounting"), report.get("mapping")
    if type(account) is not dict or type(mapping) is not dict or type(mapping.get("rows")) is not dict:
        raise ValueError("temporal_revision_delta_partition")
    states: dict[str, str] = {}
    for state in _STATES:
        members = account.get(state)
        if type(members) is not list or members != sorted(set(members)):
            raise ValueError("temporal_revision_delta_partition_members")
        for row_id in members:
            if row_id not in ids or row_id in states:
                raise ValueError("temporal_revision_delta_partition_overlap")
            states[row_id] = state
    counts = account.get("counts")
    if (set(states) != set(ids) or type(counts) is not dict
            or counts.get("snapshot_rows") != len(ids)
            or any(type(counts.get(state)) is not int or counts[state] != len(account[state]) for state in _STATES)
            or sum(counts[state] for state in _STATES) != len(ids)
            or type(counts.get("conflicting")) is not int
            or not 0 <= counts["conflicting"] <= counts["eligible"]):
        raise ValueError("temporal_revision_delta_partition_counts")
    conflict_rows, partial_rows = report.get("conflicts"), report.get("partial_conflicts")
    if (type(conflict_rows) is not list or type(partial_rows) is not list
            or counts.get("conflict_pairs") != len(conflict_rows)
            or counts.get("partial_conflict_pairs") != len(partial_rows)):
        raise ValueError("temporal_revision_delta_conflict_accounting")
    conflicting = account.get("conflicting")
    if (type(conflicting) is not list or conflicting != sorted(set(conflicting))
            or not set(conflicting) <= set(account["eligible"])):
        raise ValueError("temporal_revision_delta_conflicting_subset")
    if set(mapping["rows"]) != set(ids):
        raise ValueError("temporal_revision_delta_mapping_roster")
    segments = report.get("mapping", {}).get("segments")
    if type(segments) is not list:
        raise ValueError("temporal_revision_delta_segments")
    segments_by_id = {}
    for segment in segments:
        if (type(segment) is not dict or type(segment.get("segment_id")) is not str
                or segment["segment_id"] in segments_by_id):
            raise ValueError("temporal_revision_delta_segment_identity")
        segments_by_id[segment["segment_id"]] = segment
    return ids, states, mapping["rows"], segments_by_id, evidence


def _segment_identity(segment: dict) -> dict:
    # Segment IDs depend on traversal and are not stable identities across stores.
    keys = ("row_id", "kind", "index", "domain_pin", "start_coordinate",
            "end_coordinate_exclusive", "source_path", "artifact_sha",
            "completion_evidence", "target_name")
    return {key: segment[key] for key in keys if key in segment}


def _conflicts(report: dict, segments: dict[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    row_pairs: dict[str, dict] = {}
    segment_pairs: dict[str, dict] = {}
    for status, records in (("complete", report.get("conflicts")),
                            ("partial", report.get("partial_conflicts"))):
        if type(records) is not list:
            raise ValueError("temporal_revision_delta_conflict_lists")
        for conflict in records:
            if type(conflict) is not dict:
                raise ValueError("temporal_revision_delta_conflict_record")
            try:
                train = segments[conflict["train_segment"]]
                test = segments[conflict["test_segment"]]
                train_row, test_row = conflict["train_row_id"], conflict["test_row_id"]
                reason = conflict["reason"]
            except (KeyError, TypeError) as exc:
                raise ValueError("temporal_revision_delta_conflict_provenance") from exc
            if train.get("row_id") != train_row or test.get("row_id") != test_row:
                raise ValueError("temporal_revision_delta_conflict_row_mismatch")
            row = {"train_row_id": train_row, "test_row_id": test_row,
                   "reason": reason, "evidence_status": status}
            row_pairs[_canonical(row).decode()] = row
            pair = {**row, "train_segment": _segment_identity(train),
                    "test_segment": _segment_identity(test)}
            segment_pairs[_canonical(pair).decode()] = pair
    return row_pairs, segment_pairs


def _normalized_declarations(report: dict) -> dict:
    declarations = report.get("binding", {}).get("review_declarations")
    if type(declarations) is not dict or set(declarations) < {"snapshot", "decisions", "assignments"}:
        raise ValueError("temporal_revision_delta_review_declarations")
    # The pin and roster are revision-local authentication fields. All choices,
    # including split plan and strata, remain part of the cross-revision compare.
    return {key: deepcopy(value) for key, value in declarations.items() if key != "snapshot"}


def _coordinate_identity(evidence: dict) -> dict:
    binding = evidence.get("binding")
    if type(binding) is not dict or type(binding.get("contract")) is not dict:
        raise ValueError("temporal_revision_delta_coordinate_contract")
    return {"snapshot_role": binding.get("snapshot_role"),
            "contract": deepcopy(binding["contract"]),
            "coordinate_domains": deepcopy(binding.get("coordinate_domains"))}


def _metadata_changes(before: dict, after: dict, row_ids: list[str]) -> dict:
    rows_before = {row["id"]: row for row in before["rows"]}
    rows_after = {row["id"]: row for row in after["rows"]}
    entries, totals = [], {"changed": 0, "unchanged": 0, "unsupported": 0}
    for row_id in row_ids:
        old, new = rows_before[row_id], rows_after[row_id]
        fields = []
        for key in sorted(set(old) | set(new)):
            if key not in old or key not in new:
                status = "unsupported"
            else:
                status = "unchanged" if old[key] == new[key] else "changed"
            totals[status] += 1
            fields.append({"field": key, "status": status,
                           "before": deepcopy(old.get(key)), "after": deepcopy(new.get(key))})
        entries.append({"row_id": row_id, "fields": fields})
    return {"rows": entries, "field_counts": totals,
            "numeric_values_and_targets": "unsupported_not_present_in_snapshot_evidence"}


def analyze_artifacts(payload: dict) -> dict:
    """Strictly compare two explicitly named and pinned temporal revisions."""
    revisions = _request(payload)
    reports = [temporal_snapshot_binding.analyze_artifacts({
        "snapshot_ref": revision["snapshot_ref"], "review": revision["review"],
        "embargo": revision["embargo"]}) for revision in revisions]
    validated = [_check_report(report) for report in reports]
    ids0, states0, rows0, segments0, evidence0 = validated[0]
    ids1, states1, rows1, segments1, evidence1 = validated[1]
    if ids0 != ids1:
        raise ValueError("temporal_revision_delta_roster_mismatch")
    coordinate0, coordinate1 = _coordinate_identity(evidence0), _coordinate_identity(evidence1)
    if _canonical(coordinate0) != _canonical(coordinate1):
        raise ValueError("temporal_revision_delta_coordinate_identity_mismatch")
    choices0, choices1 = (_normalized_declarations(report) for report in reports)
    if _canonical(choices0) != _canonical(choices1) or revisions[0]["embargo"] != revisions[1]["embargo"]:
        raise ValueError("temporal_revision_delta_review_choices_mismatch")

    conflict0, conflict1 = (_conflicts(reports[i], validated[i][3]) for i in range(2))
    def delta(left: dict[str, dict], right: dict[str, dict]) -> dict:
        return {"added": [right[key] for key in sorted(right.keys() - left.keys())],
                "removed": [left[key] for key in sorted(left.keys() - right.keys())],
                "unchanged": [left[key] for key in sorted(left.keys() & right.keys())]}

    transitions, matrix = [], {}
    def row_conflicts(report: dict, row_id: str) -> dict:
        result = {"complete": [], "partial": []}
        for key, status in (("conflicts", "complete"), ("partial_conflicts", "partial")):
            for item in report[key]:
                if row_id in (item["train_row_id"], item["test_row_id"]):
                    result[status].append({"train_row_id": item["train_row_id"],
                                           "test_row_id": item["test_row_id"],
                                           "reason": item["reason"]})
            result[status].sort(key=lambda item: (item["train_row_id"], item["test_row_id"], item["reason"]))
        return result
    for row_id in ids0:
        old_state, new_state = states0[row_id], states1[row_id]
        matrix.setdefault((old_state, new_state), []).append(row_id)
        transitions.append({"row_id": row_id,
                            "before": {"partition": old_state, "mapping": deepcopy(rows0[row_id]),
                                       "conflicts": row_conflicts(reports[0], row_id)},
                            "after": {"partition": new_state, "mapping": deepcopy(rows1[row_id]),
                                      "conflicts": row_conflicts(reports[1], row_id)}})
    matrix_rows = [{"from": old, "to": new, "row_count": len(members), "row_ids": members}
                   for old in _STATES for new in _STATES if (members := matrix.get((old, new)))]
    partition_counts = {state: {"before": len(reports[0]["row_accounting"][state]),
                                "after": len(reports[1]["row_accounting"][state])} for state in _STATES}
    row_delta, segment_delta = delta(conflict0[0], conflict1[0]), delta(conflict0[1], conflict1[1])
    body = {
        "schema": "brain-snapshot-temporal-revision-delta.v1",
        "verification": {"snapshot_membership": ["strict_reader_verified", "strict_reader_verified"],
                         "review_choices": "equal_normalized_declarations", "row_correspondence": "caller_declared_exact_roster"},
        "revisions": [{"name": revisions[i]["name"], "report": reports[i]} for i in range(2)],
        "correspondence": {"row_ids": ids0, "snapshot_rows": len(ids0),
                           "coordinate_identity": coordinate0,
                           "snapshot_pins": [evidence0["snapshot"]["snapshot_id"], evidence1["snapshot"]["snapshot_id"]]},
        "metadata_changes": _metadata_changes(evidence0, evidence1, ids0),
        "conflict_changes": {"row_pairs": row_delta, "segment_pairs": segment_delta},
        "row_transitions": {"matrix": matrix_rows, "rows": transitions},
        "denominators": {"snapshot_rows": len(ids0),
                         "row_pair_conflicts_before": len(conflict0[0]), "row_pair_conflicts_after": len(conflict1[0]),
                         "segment_pair_conflicts_before": len(conflict0[1]), "segment_pair_conflicts_after": len(conflict1[1]),
                         "transition_matrix_rows": sum(item["row_count"] for item in matrix_rows),
                         "partition_rows": partition_counts,
                         "eligible_conflicting_before": len(reports[0]["row_accounting"]["conflicting"]),
                         "eligible_conflicting_after": len(reports[1]["row_accounting"]["conflicting"])},
        "limitations": [
            "Caller names and row labels declare correspondence only; they establish neither chronology nor provider truth.",
            "Each report independently authenticates its pinned snapshot and retains the native reader and source verification states.",
            "Only persisted metadata in snapshot_evidence is compared; numeric observations and targets absent there are unsupported, not unchanged.",
            "Exact segment changes use persisted row, coordinate, extent and provenance fields; no approximate matching, clock conversion, hulls or inferred endpoints are used.",
            "Disappearing evidence or loss of exact target comparability is an observed change, not resolution, safety improvement or causality.",
            "Native complete, partial, excluded, unassigned and unknown classifications remain distinct; diagnostics do not establish safety or qualification.",
        ],
    }
    if len(transitions) != len(ids0) or sum(row["row_count"] for row in matrix_rows) != len(ids0):
        raise ValueError("temporal_revision_delta_transition_conservation")
    for i, states in enumerate((states0, states1)):
        if sum(len(reports[i]["row_accounting"][key]) for key in _STATES) != len(ids0) or set(states) != set(ids0):
            raise ValueError("temporal_revision_delta_partition_conservation")
    body["content_sha256"] = _digest(body)
    return body
