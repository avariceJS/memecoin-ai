"""Compare two declared strict temporal reviews of one sealed snapshot.

This is a diagnostic comparison. It preserves the native reports and makes no
claim that scenario changes establish cause, safety, or a preferred choice.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from . import temporal_snapshot_binding

_MAX_NAME = 128


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _request(payload: Any) -> tuple[dict, list[dict]]:
    if type(payload) is not dict or set(payload) != {"snapshot_ref", "scenarios"}:
        raise ValueError("temporal_scenario_delta_request_keys")
    ref, scenarios = payload["snapshot_ref"], payload["scenarios"]
    # The strict reader remains the authority for the full reference contract.
    if type(ref) is not dict or type(scenarios) is not list or len(scenarios) != 2:
        raise ValueError("temporal_scenario_delta_scenarios")
    normalized = []
    names = []
    for scenario in scenarios:
        if type(scenario) is not dict or set(scenario) != {"name", "review", "embargo"}:
            raise ValueError("temporal_scenario_delta_declaration")
        name, review, embargo = scenario["name"], scenario["review"], scenario["embargo"]
        if type(name) is not str or not name.strip() or len(name) > _MAX_NAME:
            raise ValueError("temporal_scenario_delta_name")
        if type(review) is not dict:
            raise ValueError("temporal_scenario_delta_review")
        if type(embargo) is not int or not 0 <= embargo <= 1_000_000_000_000:
            raise ValueError("temporal_scenario_delta_embargo")
        names.append(name)
        normalized.append({"name": name, "review": review, "embargo": embargo})
    if names[0] == names[1]:
        raise ValueError("temporal_scenario_delta_duplicate_name")
    return ref, normalized


def _check_report(report: Any) -> tuple[list[str], dict[str, str], dict[str, dict], dict[str, dict]]:
    """Validate native report partitions before using them as comparator input."""
    if (type(report) is not dict or report.get("schema") != "brain-snapshot-temporal-review.v1"
            or type(report.get("snapshot_evidence")) is not dict):
        raise ValueError("temporal_scenario_delta_native_report")
    evidence = report["snapshot_evidence"]
    snap = evidence.get("snapshot")
    ids = snap.get("row_ids") if type(snap) is dict else None
    if (type(ids) is not list or any(type(x) is not str or not x for x in ids)
            or ids != sorted(set(ids))):
        raise ValueError("temporal_scenario_delta_snapshot_roster")
    if report.get("verification", {}).get("snapshot_membership") != "strict_reader_verified":
        raise ValueError("temporal_scenario_delta_unverified_membership")
    account, mapping = report.get("row_accounting"), report.get("mapping")
    if type(account) is not dict or type(mapping) is not dict or type(mapping.get("rows")) is not dict:
        raise ValueError("temporal_scenario_delta_partition")
    states: dict[str, str] = {}
    for state in ("eligible", "excluded", "unassigned", "unknown"):
        members = account.get(state)
        if type(members) is not list or members != sorted(set(members)):
            raise ValueError("temporal_scenario_delta_partition_members")
        for row_id in members:
            if row_id not in ids or row_id in states:
                raise ValueError("temporal_scenario_delta_partition_overlap")
            states[row_id] = state
    counts = account.get("counts")
    if (set(states) != set(ids) or type(counts) is not dict
            or counts.get("snapshot_rows") != len(ids)
            or sum(counts.get(k, -1) for k in ("eligible", "excluded", "unassigned", "unknown")) != len(ids)
            or counts.get("conflicting", -1) < 0 or counts["conflicting"] > counts.get("eligible", -1)):
        raise ValueError("temporal_scenario_delta_partition_counts")
    conflicting = account.get("conflicting")
    if type(conflicting) is not list or conflicting != sorted(set(conflicting)) or not set(conflicting) <= set(account["eligible"]):
        raise ValueError("temporal_scenario_delta_conflicting_subset")
    if set(mapping["rows"]) != set(ids):
        raise ValueError("temporal_scenario_delta_mapping_roster")
    segments = report.get("mapping", {}).get("segments")
    if type(segments) is not list:
        raise ValueError("temporal_scenario_delta_segments")
    segments_by_id = {}
    for segment in segments:
        if type(segment) is not dict or type(segment.get("segment_id")) is not str or segment["segment_id"] in segments_by_id:
            raise ValueError("temporal_scenario_delta_segment_identity")
        segments_by_id[segment["segment_id"]] = segment
    return ids, states, mapping["rows"], segments_by_id


def _segment_identity(segment: dict) -> dict:
    # segment_id is a traversal artifact and intentionally excluded.
    keys = ("row_id", "kind", "index", "domain_pin", "start_coordinate",
            "end_coordinate_exclusive", "source_path", "artifact_sha",
            "completion_evidence", "target_name")
    return {key: segment[key] for key in keys if key in segment}


def _conflicts(report: dict, segments: dict[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    row_pairs: dict[str, dict] = {}
    segment_pairs: dict[str, dict] = {}
    complete = report.get("conflicts")
    partial = report.get("partial_conflicts")
    if type(complete) is not list or type(partial) is not list:
        raise ValueError("temporal_scenario_delta_conflict_lists")
    for status, records in (("complete", complete), ("partial", partial)):
        for conflict in records:
            if type(conflict) is not dict:
                raise ValueError("temporal_scenario_delta_conflict_record")
            try:
                train = segments[conflict["train_segment"]]
                test = segments[conflict["test_segment"]]
            except (KeyError, TypeError) as exc:
                raise ValueError("temporal_scenario_delta_conflict_provenance") from exc
            if train.get("row_id") != conflict.get("train_row_id") or test.get("row_id") != conflict.get("test_row_id"):
                raise ValueError("temporal_scenario_delta_conflict_row_mismatch")
            row = {"train_row_id": conflict["train_row_id"], "test_row_id": conflict["test_row_id"],
                   "reason": conflict.get("reason"), "evidence_status": status}
            row_key = _canonical(row).decode()
            row_pairs[row_key] = row
            pair = {**row, "train_segment": _segment_identity(train), "test_segment": _segment_identity(test)}
            segment_pairs[_canonical(pair).decode()] = pair
    return row_pairs, segment_pairs


def _declarations(report: dict, row_ids: list[str]) -> dict[str, dict]:
    declarations = report.get("binding", {}).get("review_declarations")
    if type(declarations) is not dict:
        raise ValueError("temporal_scenario_delta_review_declarations")
    assignments, decisions = declarations.get("assignments"), declarations.get("decisions")
    if type(assignments) is not list or type(decisions) is not list:
        raise ValueError("temporal_scenario_delta_review_declarations")
    groups: dict[str, list[dict]] = {}
    by_row: dict[str, list[dict]] = {}
    for item in assignments:
        if type(item) is dict and type(item.get("group_id")) is str:
            groups.setdefault(item["group_id"], []).append(item)
    for item in decisions:
        if type(item) is dict and type(item.get("row_id")) is str:
            by_row.setdefault(item["row_id"], []).append(item)
    result = {}
    for row_id in row_ids:
        row_decisions = by_row.get(row_id, [])
        decision = row_decisions[0] if len(row_decisions) == 1 else None
        group_id = decision.get("group_id") if decision else None
        row_groups = groups.get(group_id, []) if type(group_id) is str else []
        assignment = row_groups[0] if len(row_groups) == 1 else None
        result[row_id] = {
            "decision": deepcopy(decision),
            "assignment": deepcopy(assignment),
        }
    return result


def _changes(before: dict[str, dict], after: dict[str, dict]) -> dict:
    rows = []
    for row_id in sorted(before):
        old, new = before[row_id], after[row_id]
        if old != new:
            rows.append({"row_id": row_id, "before": old, "after": new})
    return {"changed_row_count": len(rows), "rows": rows}


def analyze_artifacts(payload: dict) -> dict:
    """Strictly analyze two named scenarios over one authenticated snapshot."""
    reference, scenarios = _request(payload)
    reports = [temporal_snapshot_binding.analyze_artifacts({
        "snapshot_ref": reference, "review": scenario["review"], "embargo": scenario["embargo"]
    }) for scenario in scenarios]
    validated = [_check_report(report) for report in reports]
    first_evidence, second_evidence = (report["snapshot_evidence"] for report in reports)
    # Exact authenticated evidence equality guards identity, coordinates, row
    # roster, partition pins and declared ancestry across both native reads.
    if _canonical(first_evidence) != _canonical(second_evidence):
        raise ValueError("temporal_scenario_delta_common_snapshot_mismatch")
    ids, state0, rows0, segments0 = validated[0]
    ids1, state1, rows1, segments1 = validated[1]
    if ids != ids1:
        raise ValueError("temporal_scenario_delta_roster_mismatch")

    pair0 = _conflicts(reports[0], segments0)
    pair1 = _conflicts(reports[1], segments1)
    def delta(left: dict[str, dict], right: dict[str, dict]) -> dict:
        return {"added": [right[key] for key in sorted(right.keys() - left.keys())],
                "removed": [left[key] for key in sorted(left.keys() - right.keys())],
                "unchanged": [left[key] for key in sorted(left.keys() & right.keys())]}

    decl0, decl1 = (_declarations(reports[i], ids) for i in range(2))
    declaration_changes = _changes(decl0, decl1)
    embargo_before, embargo_after = scenarios[0]["embargo"], scenarios[1]["embargo"]
    transitions = []
    matrix: dict[tuple[str, str], list[str]] = {}
    def row_conflict_metadata(report: dict, row_id: str) -> dict:
        out = {"complete": [], "partial": []}
        for key, label in (("conflicts", "complete"), ("partial_conflicts", "partial")):
            for conflict in report[key]:
                if row_id in (conflict["train_row_id"], conflict["test_row_id"]):
                    out[label].append({"train_row_id": conflict["train_row_id"],
                                       "test_row_id": conflict["test_row_id"],
                                       "reason": conflict["reason"]})
        for values in out.values():
            values.sort(key=lambda item: (item["train_row_id"], item["test_row_id"], item["reason"]))
        return out
    for row_id in ids:
        old_state, new_state = state0[row_id], state1[row_id]
        matrix.setdefault((old_state, new_state), []).append(row_id)
        transitions.append({
            "row_id": row_id,
            "before": {"partition": old_state, "mapping": deepcopy(rows0[row_id]),
                       "conflicts": row_conflict_metadata(reports[0], row_id),
                       "declaration": deepcopy(decl0[row_id])},
            "after": {"partition": new_state, "mapping": deepcopy(rows1[row_id]),
                      "conflicts": row_conflict_metadata(reports[1], row_id),
                      "declaration": deepcopy(decl1[row_id])},
        })
    transition_matrix = [{"from": a, "to": b, "row_count": len(members), "row_ids": members}
                         for a in ("eligible", "excluded", "unassigned", "unknown")
                         for b in ("eligible", "excluded", "unassigned", "unknown")
                         if (members := matrix.get((a, b)))]
    by_state = {state: {"before": sum(x == state for x in state0.values()),
                        "after": sum(x == state for x in state1.values())}
                for state in ("eligible", "excluded", "unassigned", "unknown")}
    segment_delta = delta(pair0[1], pair1[1])
    row_delta = delta(pair0[0], pair1[0])
    body = {
        "schema": "brain-snapshot-temporal-scenario-delta.v1",
        "verification": {"snapshot_membership": "strict_reader_verified",
                          "assignments": "declared", "inclusion": "declared", "embargo": "declared"},
        "common_snapshot": {"snapshot": deepcopy(first_evidence["snapshot"]),
                            "binding_contract": deepcopy(first_evidence["binding"].get("contract")),
                            "row_ids": ids, "snapshot_rows": len(ids),
                            "content_sha256": first_evidence["content_sha256"]},
        "scenarios": [{"name": scenarios[i]["name"], "review": deepcopy(scenarios[i]["review"]),
                       "embargo": scenarios[i]["embargo"], "report": reports[i]} for i in range(2)],
        "declaration_changes": {**declaration_changes,
                                "embargo": {"before": embargo_before, "after": embargo_after,
                                            "changed": embargo_before != embargo_after}},
        "conflict_changes": {"row_pairs": row_delta, "segment_pairs": segment_delta},
        "row_transitions": {"matrix": transition_matrix, "rows": transitions},
        "denominators": {"snapshot_rows": len(ids), "row_pair_conflicts_before": len(pair0[0]),
                         "row_pair_conflicts_after": len(pair1[0]),
                         "segment_pair_conflicts_before": len(pair0[1]),
                         "segment_pair_conflicts_after": len(pair1[1]),
                         "transition_matrix_rows": sum(item["row_count"] for item in transition_matrix),
                         "partition_rows": by_state},
        "limitations": [
            "Both reports are strict native reads of the same sealed snapshot; review assignments, inclusion and embargo are caller declarations.",
            "Changed declarations and observed conflict changes are reported separately; multiple changes do not identify a single cause.",
            "Conflict disappearance through exclusion, unassignment or unknown status is a change or loss of observation, not resolution or safety improvement.",
            "An unchanged eligible classification or missing conflict is only an observed declared-scenario difference.",
            "Unsupported coordinates and incomplete evidence retain their native unknown or partial meaning; no hulls, conversions, clipping or endpoints are inferred.",
            "This diagnostic does not rank scenarios or establish safety, certification, admission, or model qualification.",
        ],
    }
    if len(transitions) != len(ids) or body["denominators"]["transition_matrix_rows"] != len(ids):
        raise ValueError("temporal_scenario_delta_transition_count")
    body["content_sha256"] = _digest(body)
    return body
