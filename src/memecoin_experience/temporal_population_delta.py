"""Compare retained and entering/leaving rows in two sealed temporal snapshots.

Exact row identifiers declare correspondence. This product preserves both
strict native reports and reports observed evidence changes without inferring
chronology, safety, resolution, causality, or unsupported numeric outcomes.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any

from . import temporal_revision_delta as _revision
from . import temporal_snapshot_binding

_PREFIX = "temporal_population_delta_"
_MAX_NAME = 128
_STATES = ("eligible", "excluded", "unassigned", "unknown")


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _fail(code: str) -> None:
    raise ValueError(_PREFIX + code)


def _request(payload: Any) -> list[dict]:
    if type(payload) is not dict or set(payload) != {"revisions"}:
        _fail("request_keys")
    revisions = payload["revisions"]
    if type(revisions) is not list or len(revisions) != 2:
        _fail("revisions")
    result, names = [], []
    for revision in revisions:
        if type(revision) is not dict or set(revision) != {"name", "snapshot_ref", "review", "embargo"}:
            _fail("declaration")
        name, ref, review, embargo = (revision[k] for k in ("name", "snapshot_ref", "review", "embargo"))
        if type(name) is not str or not name.strip() or len(name) > _MAX_NAME:
            _fail("name")
        if type(ref) is not dict or type(review) is not dict:
            _fail("reference_or_review")
        if type(embargo) is not int or not 0 <= embargo <= 1_000_000_000_000:
            _fail("embargo")
        names.append(name)
        result.append({"name": name, "snapshot_ref": ref, "review": review, "embargo": embargo})
    if names[0] == names[1]:
        _fail("duplicate_name")
    return result


def _validated(report: Any) -> tuple[list[str], dict[str, str], dict, dict, dict]:
    try:
        return _revision._check_report(report)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        _fail("native_report_" + str(exc).removeprefix("temporal_revision_delta_"))


def _coordinate_identity(evidence: dict) -> dict:
    binding = evidence.get("binding")
    if type(binding) is not dict or type(binding.get("contract")) is not dict:
        _fail("coordinate_contract")
    return {"snapshot_role": binding.get("snapshot_role"), "contract": deepcopy(binding["contract"]),
            "coordinate_domains": deepcopy(binding.get("coordinate_domains"))}


def _retained_choices(report: dict, retained: set[str]) -> dict:
    try:
        declarations = report["binding"]["review_declarations"]
        if type(declarations) is not dict or "snapshot" not in declarations:
            _fail("review_declarations")
        choices = {k: deepcopy(v) for k, v in declarations.items() if k != "snapshot"}
        decisions = choices.get("decisions")
        assignments = choices.get("assignments")
        strata = choices.get("strata")
        row_strata = choices.get("row_strata")
        if any(type(v) is not list for v in (decisions, assignments, strata, row_strata)):
            _fail("review_declarations")
        retained_decisions = [d for d in decisions if type(d) is dict and d.get("row_id") in retained]
        groups = {d.get("group_id") for d in retained_decisions if type(d.get("group_id")) is str}
        # Group membership can affect retained disposition (for example, a
        # group's exclusion propagates to its members). Keep every declaration
        # attached to a retained row's group in the equality check.
        retained_decisions = [d for d in decisions if type(d) is dict and d.get("group_id") in groups]
        retained_assignments = [a for a in assignments if type(a) is dict and a.get("group_id") in groups]
        retained_row_strata = [r for r in row_strata if type(r) is dict and r.get("row_id") in retained]
        stratum_ids = {r.get("stratum_id") for r in retained_row_strata if type(r.get("stratum_id")) is str}
        retained_strata = [s for s in strata if type(s) is dict and s.get("id") in stratum_ids]
        choices.update(decisions=retained_decisions, assignments=retained_assignments,
                       row_strata=retained_row_strata, strata=retained_strata)
        return choices
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(_PREFIX + "review_declarations") from exc


def _partitions(report: dict, row_ids: list[str]) -> dict:
    accounting = report["row_accounting"]
    result = {state: list(accounting[state]) for state in _STATES}
    result["conflicting"] = list(accounting["conflicting"])
    if set(row_id for state in _STATES for row_id in result[state]) != set(row_ids):
        _fail("partition_conservation")
    if len([row_id for state in _STATES for row_id in result[state]]) != len(row_ids):
        _fail("partition_overlap")
    return result


def _witnesses(report: dict, segments: dict) -> dict[str, dict]:
    try:
        _, segment_witnesses = _revision._conflicts(report, segments)
        result = {}
        for witness in segment_witnesses.values():
            def endpoint(segment: dict) -> dict:
                return {key: segment[key] for key in
                        ("row_id", "kind", "index", "start_coordinate", "end_coordinate_exclusive")}

            identity = {
                "evidence_status": witness["evidence_status"],
                "train_row_id": witness["train_row_id"],
                "test_row_id": witness["test_row_id"],
                "reason": witness["reason"],
                "train_segment": endpoint(witness["train_segment"]),
                "test_segment": endpoint(witness["test_segment"]),
            }
            key = _canonical(identity).decode("utf-8")
            if key in result:
                _fail("duplicate_witness_identity")
            result[key] = witness
        return result
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        _fail("witness_provenance_" + str(exc).removeprefix("temporal_revision_delta_"))


def _delta(before: dict[str, dict], after: dict[str, dict]) -> dict:
    return {"added": [after[k] for k in sorted(after.keys() - before.keys())],
            "removed": [before[k] for k in sorted(before.keys() - after.keys())],
            "persisted": [before[k] for k in sorted(before.keys() & after.keys())]}


def _witness_view(witnesses: dict[str, dict], retained: set[str]) -> dict:
    kept, turnover = [], []
    for key in sorted(witnesses):
        item = witnesses[key]
        endpoints = {item["train_row_id"], item["test_row_id"]}
        (kept if endpoints <= retained else turnover).append(item)
    return {"all_retained_endpoints": kept, "touching_entering_or_leaving": turnover}


def _metadata(before: dict, after: dict, row_ids: list[str]) -> dict:
    return _revision._metadata_changes(before, after, row_ids)


def analyze_artifacts(payload: dict) -> dict:
    """Compare two independently authenticated snapshots in caller order."""
    revisions = _request(payload)
    # Keep native reader failures intact. Only comparison-specific validation
    # below is rewritten to this module's stable ValueError prefix.
    reports = [temporal_snapshot_binding.analyze_artifacts({
        "snapshot_ref": r["snapshot_ref"], "review": r["review"], "embargo": r["embargo"]
    }) for r in revisions]
    validated = [_validated(report) for report in reports]
    ids0, states0, rows0, segments0, evidence0 = validated[0]
    ids1, states1, rows1, segments1, evidence1 = validated[1]
    set0, set1 = set(ids0), set(ids1)
    retained, entering, leaving = set0 & set1, set1 - set0, set0 - set1
    coordinate0, coordinate1 = _coordinate_identity(evidence0), _coordinate_identity(evidence1)
    if _canonical(coordinate0) != _canonical(coordinate1):
        _fail("coordinate_identity_mismatch")
    if revisions[0]["embargo"] != revisions[1]["embargo"]:
        _fail("embargo_mismatch")
    choices0, choices1 = (_retained_choices(reports[i], retained) for i in range(2))
    if _canonical(choices0) != _canonical(choices1):
        _fail("retained_review_choices_mismatch")

    before_partitions, after_partitions = _partitions(reports[0], ids0), _partitions(reports[1], ids1)
    before_witnesses = _witnesses(reports[0], segments0)
    after_witnesses = _witnesses(reports[1], segments1)
    witness_delta = _delta(before_witnesses, after_witnesses)
    witness_sides = {"before": _witness_view(before_witnesses, retained),
                     "after": _witness_view(after_witnesses, retained)}

    mapping0, mapping1 = reports[0]["mapping"]["rows"], reports[1]["mapping"]["rows"]
    retained_rows = []
    for row_id in sorted(retained):
        retained_rows.append({"row_id": row_id,
                              "before": {"partition": states0[row_id], "state": deepcopy(mapping0[row_id])},
                              "after": {"partition": states1[row_id], "state": deepcopy(mapping1[row_id])}})
    entering_rows = [{"row_id": row_id, "after": {"partition": states1[row_id], "state": deepcopy(mapping1[row_id])}}
                     for row_id in sorted(entering)]
    leaving_rows = [{"row_id": row_id, "before": {"partition": states0[row_id], "state": deepcopy(mapping0[row_id])}}
                    for row_id in sorted(leaving)]

    before_ids, after_ids = sorted(set0), sorted(set1)
    union = sorted(set0 | set1)
    body = {
        "schema": "brain-snapshot-temporal-population-delta.v1",
        "verification": {"snapshot_membership": ["strict_reader_verified", "strict_reader_verified"],
                         "review_choices": "equal_normalized_retained_declarations",
                         "row_correspondence": "caller_declared_exact_identifier_intersection"},
        "revisions": [{"name": revisions[i]["name"], "report": reports[i]} for i in range(2)],
        "population": {"before": before_ids, "after": after_ids, "retained": sorted(retained),
                       "entering": sorted(entering), "leaving": sorted(leaving), "union": union,
                       "coordinate_identity": coordinate0,
                       "snapshot_pins": [evidence0["snapshot"]["snapshot_id"], evidence1["snapshot"]["snapshot_id"]]},
        "partitions": {"before": before_partitions, "after": after_partitions},
        "rows": {"retained": retained_rows, "entering": entering_rows, "leaving": leaving_rows},
        "retained_metadata_changes": _metadata(evidence0, evidence1, sorted(retained)),
        "witnesses": {"identity_fields": ["evidence_status", "train_row_id", "test_row_id", "reason",
                                           "train_segment.row_id/kind/index/start_coordinate/end_coordinate_exclusive",
                                           "test_segment.row_id/kind/index/start_coordinate/end_coordinate_exclusive"],
                      "changes": witness_delta, "by_revision": witness_sides},
        "denominators": {"before": len(before_ids), "after": len(after_ids), "retained": len(retained),
                         "entering": len(entering), "leaving": len(leaving), "union": len(union),
                         "before_partitions": {s: len(before_partitions[s]) for s in _STATES},
                         "after_partitions": {s: len(after_partitions[s]) for s in _STATES},
                         "before_conflicting_eligible_rows": len(before_partitions["conflicting"]),
                         "after_conflicting_eligible_rows": len(after_partitions["conflicting"]),
                         "before_complete_witnesses": sum(w["evidence_status"] == "complete" for w in before_witnesses.values()),
                         "after_complete_witnesses": sum(w["evidence_status"] == "complete" for w in after_witnesses.values()),
                         "before_partial_witnesses": sum(w["evidence_status"] == "partial" for w in before_witnesses.values()),
                         "after_partial_witnesses": sum(w["evidence_status"] == "partial" for w in after_witnesses.values())},
        "limitations": [
            "Names and exact row identifiers declare correspondence only; no chronology, ancestry, latest revision, or approximate matching is inferred.",
            "Each side preserves its complete strict native report, reader verification, pins, roster, and coordinate identity contract.",
            "Only retained rows must keep normalized review choices; entering and leaving rows may have revision-local choices.",
            "Metadata comparison covers persisted snapshot fields only; numeric observations and targets are unsupported when absent.",
            "Complete and partial witnesses are distinct exact identities with per-side provenance; disappearance or turnover is not conflict resolution, safety, improvement, or causality.",
            "Only exact registered half-open temporal extents are compared; clocks are lineage only and unsupported targets stay unsupported.",
        ],
    }
    if (len(retained) + len(entering) != len(after_ids) or len(retained) + len(leaving) != len(before_ids)
            or len(union) != len(retained) + len(entering) + len(leaving)):
        _fail("population_conservation")
    body["content_sha256"] = _digest(body)
    return body
