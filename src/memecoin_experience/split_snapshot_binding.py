"""Bind declared split-review decisions to explicit snapshot membership facts.

This module is deliberately pure: evidence passed to :func:`analyze` is
caller-supplied JSON.  Only ``split_review.analyze_artifacts`` can attach facts
obtained by the strict snapshot reader.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from typing import Any


_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)
_SUPPORTED_SPLITS = frozenset(("train", "validation", "test"))


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _fail(code: str) -> None:
    raise ValueError(f"split_snapshot_binding_{code}")


def _normalize_review(review: dict) -> dict:
    """Copy and sort unordered review declarations without collapsing repeats."""
    if type(review) is not dict:
        _fail("review_snapshot")
    try:
        _canonical(review)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("split_snapshot_binding_review_json_value") from exc
    normalized = deepcopy(review)
    # Child declarations must be canonical before their parent collection is
    # ordered. Otherwise two equivalent nested permutations can order strata
    # differently and leak that input order into the result hash.
    strata = normalized.get("strata")
    if type(strata) is list:
        for stratum in strata:
            if type(stratum) is dict and type(stratum.get("supported_splits")) is list:
                stratum["supported_splits"].sort(key=_canonical)
    for key in ("decisions", "assignments", "strata", "row_strata"):
        if type(normalized.get(key)) is list:
            normalized[key].sort(key=_canonical)
    snapshot = normalized.get("snapshot")
    if type(snapshot) is dict and type(snapshot.get("row_ids")) is list:
        snapshot["row_ids"].sort(key=_canonical)
    plan = normalized.get("split_plan")
    if type(plan) is dict and type(plan.get("declared_splits")) is list:
        plan["declared_splits"].sort(key=_canonical)
    return normalized


def _validate_evidence(evidence: Any) -> tuple[dict, dict, list[str]]:
    if type(evidence) is not dict or evidence.get("schema") != "brain-snapshot-evidence.v1":
        _fail("evidence_schema")
    content_hash = evidence.get("content_sha256")
    if type(content_hash) is not str or _SHA256.fullmatch(content_hash) is None:
        _fail("evidence_content_sha256")
    body = {key: value for key, value in evidence.items() if key != "content_sha256"}
    if _digest(body) != content_hash:
        _fail("evidence_content_hash_mismatch")
    snapshot = evidence.get("snapshot")
    if type(snapshot) is not dict:
        _fail("evidence_snapshot")
    pin = snapshot.get("snapshot_id")
    snapshot_hash = snapshot.get("snapshot_sha256")
    row_ids = snapshot.get("row_ids")
    if (type(pin) is not str or not pin or type(snapshot_hash) is not str
            or _SHA256.fullmatch(snapshot_hash) is None or pin != snapshot_hash
            or type(row_ids) is not list
            or any(type(row_id) is not str or not row_id for row_id in row_ids)
            or len(set(row_ids)) != len(row_ids)
            or row_ids != sorted(row_ids)):
        _fail("evidence_membership")
    rows = evidence.get("rows")
    if type(rows) is not list:
        _fail("evidence_rows")
    row_records: dict[str, dict] = {}
    for row in rows:
        if type(row) is not dict or type(row.get("id")) is not str or not row["id"]:
            _fail("evidence_row_identity")
        if row["id"] in row_records:
            _fail("duplicate_evidence_row")
        row_records[row["id"]] = row
    if set(row_records) != set(row_ids):
        _fail("evidence_row_set_mismatch")
    denominators = evidence.get("denominators")
    if (type(denominators) is not dict or type(denominators.get("snapshot_rows")) is not int
            or denominators["snapshot_rows"] != len(row_ids)):
        _fail("evidence_denominator_mismatch")
    return snapshot, row_records, row_ids


def _review_identity(review: Any, snapshot: dict, row_ids: list[str]) -> tuple[dict, list[str]]:
    if type(review) is not dict or type(review.get("snapshot")) is not dict:
        _fail("review_snapshot")
    declared = review["snapshot"]
    if (declared.get("snapshot_id") != snapshot["snapshot_id"]
            or declared.get("snapshot_sha256") != snapshot["snapshot_sha256"]):
        _fail("snapshot_pin_mismatch")
    declared_rows = declared.get("row_ids")
    if (type(declared_rows) is not list or any(type(row_id) is not str for row_id in declared_rows)
            or len(set(declared_rows)) != len(declared_rows)
            or set(declared_rows) != set(row_ids)):
        _fail("snapshot_row_set_mismatch")
    required = {"decisions", "assignments", "split_plan", "strata", "row_strata"}
    if not required <= set(review) or any(type(review[key]) is not list for key in ("decisions", "assignments", "strata", "row_strata")):
        _fail("review_shape")
    plan = review["split_plan"]
    if (type(plan) is not dict or set(plan) != {"plan_id", "plan_sha256", "declared_splits"}
            or type(plan.get("plan_id")) is not str or not plan["plan_id"]
            or type(plan.get("plan_sha256")) is not str or _SHA256.fullmatch(plan["plan_sha256"]) is None):
        _fail("review_split_plan")
    declared_splits = plan["declared_splits"]
    if (type(declared_splits) is not list or not declared_splits
            or any(type(split) is not str or split not in _SUPPORTED_SPLITS for split in declared_splits)
            or not {"train", "test"} <= set(declared_splits)):
        _fail("review_split_plan")
    return declared, row_ids


def analyze(payload: dict) -> dict:
    """Return evidence-bound row accounting and, when possible, legacy review.

    Evidence supplied directly to this pure function is never represented as
    reader-verified, regardless of its hashes or any caller-added fields.
    """
    if type(payload) is not dict or set(payload) != {"snapshot_evidence", "review"}:
        _fail("request_keys")
    evidence = deepcopy(payload["snapshot_evidence"])
    snapshot, evidence_rows, row_ids = _validate_evidence(evidence)
    # Check the caller's review shape before any copy/sort/field access. This
    # keeps malformed public API inputs on the stable ValueError boundary.
    _review_identity(payload["review"], snapshot, row_ids)
    review = _normalize_review(payload["review"])
    _review_identity(review, snapshot, row_ids)
    id_set = set(row_ids)
    decisions = review["decisions"]
    assignments = review["assignments"]
    incompatibilities: list[str] = []
    declared_splits = review["split_plan"]["declared_splits"]
    if len(set(declared_splits)) != len(declared_splits):
        incompatibilities.append("duplicate_declared_split")
    for stratum in review["strata"]:
        supported = stratum.get("supported_splits") if type(stratum) is dict else None
        if type(supported) is list and len(set(s for s in supported if type(s) is str)) != len(supported):
            incompatibilities.append("duplicate_supported_split")
    stratum_ids = [stratum.get("id") for stratum in review["strata"]
                   if type(stratum) is dict and type(stratum.get("id")) is str]
    if len(set(stratum_ids)) != len(stratum_ids):
        incompatibilities.append("duplicate_stratum_id")
    decision_by_id: dict[str, dict] = {}
    ambiguous_decision_rows: set[str] = set()
    for decision in decisions:
        if (type(decision) is not dict or type(decision.get("row_id")) is not str
                or type(decision.get("group_id")) is not str or not decision["group_id"]):
            incompatibilities.append("invalid_decision_declaration")
            if (type(decision) is dict and type(decision.get("row_id")) is str
                    and decision["row_id"] in id_set):
                row_id = decision["row_id"]
                decision_by_id.pop(row_id, None)
                ambiguous_decision_rows.add(row_id)
            continue
        row_id = decision["row_id"]
        if row_id not in id_set:
            incompatibilities.append("extra_decision_row")
        elif row_id in ambiguous_decision_rows:
            incompatibilities.append("duplicate_decision_row")
        elif row_id in decision_by_id:
            incompatibilities.append("duplicate_decision_row")
            decision_by_id.pop(row_id, None)
            ambiguous_decision_rows.add(row_id)
        else:
            decision_by_id[row_id] = decision

    # Snapshot-native group metadata is useful evidence, but decisions remain
    # the declared inclusion source. Bind any available group identity exactly.
    for row_id, decision in decision_by_id.items():
        native_group = evidence_rows[row_id].get("group_id")
        if native_group is not None and decision["group_id"] != native_group:
            incompatibilities.append("decision_group_mismatch")

    group_members: dict[str, list[str]] = {}
    for row_id, decision in decision_by_id.items():
        group_members.setdefault(decision["group_id"], []).append(row_id)
    excluded_groups = {
        group for group, members in group_members.items()
        if any(decision_by_id[row_id].get("disposition") == "excluded" for row_id in members)
    }

    assignment_by_group: dict[str, dict] = {}
    invalid_assignment_groups: set[str] = set()
    for assignment in assignments:
        if (type(assignment) is not dict or set(assignment) != {"group_id", "split"}
                or type(assignment.get("group_id")) is not str or not assignment["group_id"]
                or type(assignment.get("split")) is not str or not assignment["split"]):
            incompatibilities.append("invalid_assignment_declaration")
            if type(assignment) is dict and type(assignment.get("group_id")) is str:
                group = assignment["group_id"]
                if group in group_members:
                    invalid_assignment_groups.add(group)
                    assignment_by_group.pop(group, None)
            continue
        group = assignment["group_id"]
        if group not in group_members:
            incompatibilities.append("extra_assignment_group")
            continue
        if group in invalid_assignment_groups:
            continue
        if (assignment["split"] not in _SUPPORTED_SPLITS or assignment["split"] not in declared_splits):
            incompatibilities.append("undeclared_assignment_split")
            invalid_assignment_groups.add(group)
            assignment_by_group.pop(group, None)
            continue
        if group in assignment_by_group:
            incompatibilities.append("duplicate_assignment_group")
            invalid_assignment_groups.add(group)
            assignment_by_group.pop(group, None)
        else:
            assignment_by_group[group] = assignment

    assigned: list[str] = []
    unassigned: list[str] = []
    excluded: list[str] = []
    unknown: list[str] = []
    for row_id in row_ids:
        decision = decision_by_id.get(row_id)
        if row_id in ambiguous_decision_rows or decision is None or decision.get("disposition") not in ("included", "excluded"):
            unknown.append(row_id)
            continue
        group = decision["group_id"]
        if group in excluded_groups or decision["disposition"] == "excluded":
            excluded.append(row_id)
        elif group in assignment_by_group:
            assigned.append(row_id)
        else:
            unassigned.append(row_id)

    complete_decisions = len(decision_by_id) == len(row_ids) and not any(
        reason in incompatibilities for reason in ("invalid_decision_declaration", "extra_decision_row", "duplicate_decision_row")
    ) and not unknown
    included_groups = set(group_members) - excluded_groups
    complete_assignments = set(assignment_by_group) == included_groups and not any(
        reason in incompatibilities for reason in ("invalid_assignment_declaration", "extra_assignment_group", "duplicate_assignment_group")
    )
    native_review: dict
    if incompatibilities:
        native_review = {"status": "unavailable", "reason": "incompatible_declarations"}
    elif not complete_decisions:
        native_review = {"status": "unavailable", "reason": "incomplete_decisions"}
    elif not complete_assignments:
        native_review = {"status": "unavailable", "reason": "incomplete_assignments"}
    else:
        from . import split_review
        try:
            native_review = {"status": "available", "result": split_review.analyze(review)}
        except (TypeError, ValueError, KeyError) as exc:
            native_review = {"status": "unavailable", "reason": str(exc) or "invalid_review_declarations"}

    body = {
        "schema": "brain-snapshot-split-review.v1",
        "snapshot_evidence": evidence,
        "binding_status": "supplied_evidence_bound" if not incompatibilities else "incompatible_declarations",
        "verification": {"snapshot_membership": "supplied", "decisions": "declared", "groups": "declared", "splits": "declared"},
        "row_accounting": {
            "assigned": assigned, "unassigned": unassigned, "excluded": excluded, "unknown": unknown,
            "counts": {"assigned": len(assigned), "unassigned": len(unassigned), "excluded": len(excluded), "unknown": len(unknown), "snapshot_rows": len(row_ids)},
        },
        "denominators": {"snapshot_rows": len(row_ids), "decision_rows_declared": len(decision_by_id), "missing_decision_rows": len(unknown), "assigned_rows": len(assigned), "unassigned_rows": len(unassigned), "excluded_rows": len(excluded), "unknown_rows": len(unknown), "incompatible_declarations": len(incompatibilities)},
        "lineage": {"snapshot_pin": snapshot["snapshot_id"], "evidence_content_sha256": evidence["content_sha256"], "review_snapshot": deepcopy(review["snapshot"])},
        "review_declarations": review,
        "review": native_review,
        "findings": {"incompatibilities": sorted(set(incompatibilities)), "partially_excluded_groups": sorted(group for group, members in group_members.items() if any(decision_by_id[r].get("disposition") == "excluded" for r in members) and any(decision_by_id[r].get("disposition") == "included" for r in members)), "unassigned_groups": sorted(included_groups - set(assignment_by_group))},
        "limitations": ["Grouping, inclusion, split-plan and stratum facts are declarations supplied by the review request.", "Supplied JSON hashes establish internal consistency only; they do not authenticate a storage read.", "Row accounting does not establish temporal validity, purge/leakage safety, admission or model qualification."],
    }
    body["content_sha256"] = _digest(body)
    return body


def main(argv: list[str] | None = None) -> int:
    """Domain-local JSON CLI; strict request parsing and no input overwrite."""
    import argparse
    import os
    import sys
    import tempfile
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Review split support against a pinned snapshot artifact.",
        epilog=(
            "Without --output, writes JSON to stdout. With --output, atomically replaces the destination. "
            "The output cannot replace --input or resolve inside the snapshot/source stores, including aliases."
        ),
    )
    parser.add_argument("--input", required=True, help="JSON request containing the snapshot reference and review declarations.")
    parser.add_argument("--output", help="Explicit JSON destination; atomically replaced after a successful review.")
    args = parser.parse_args(argv)

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_value):
        raise ValueError("nonfinite_json_number")

    request_path = Path(args.input).resolve()
    result_path = Path(args.output).resolve() if args.output else None
    if result_path is not None and result_path == request_path:
        parser.error("--output must not overwrite --input")

    def output_is_inside_store(path: Path, request: Any) -> bool:
        if type(request) is not dict or type(request.get("snapshot_ref")) is not dict:
            return False
        reference = request["snapshot_ref"]
        stores = [reference.get("store")]
        source_refs = reference.get("sources")
        if type(source_refs) is list:
            stores.extend(source.get("store") for source in source_refs if type(source) is dict)
        output = path.resolve()
        for store in stores:
            if not isinstance(store, (str, os.PathLike)):
                continue
            root = Path(store).resolve()
            try:
                output.relative_to(root)
            except ValueError:
                continue
            return True
        return False

    try:
        request = json.loads(request_path.read_text(encoding="utf-8"), object_pairs_hook=unique_object, parse_constant=reject_constant)
        if result_path is not None and output_is_inside_store(result_path, request):
            raise ValueError("split_snapshot_binding_output_inside_store")
        from .split_review import analyze_artifacts
        result = analyze_artifacts(request)
        rendered = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"
        if result_path is None:
            sys.stdout.write(rendered)
        else:
            descriptor, temporary = tempfile.mkstemp(prefix=f".{result_path.name}.", dir=result_path.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
                    stream.write(rendered)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, result_path)
            except BaseException:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass
                raise
        return 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        sys.stderr.write(f"split_snapshot_binding: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
