"""Conservatively map sealed v3 temporal extents to the interval diagnostic.

Only native-coordinate half-open extents with the exact registered SLOT_DOMAIN
are comparable. UTC availability and decision clocks are preserved as lineage;
they are never converted into coordinate endpoints.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from . import coordinate_samples, purged_temporal_split, schema as experience_schema

_MAX_VALUE = 1_000_000_000_000
_MAX_ROWS = 256
_MAX_SEGMENTS = 256
_SHA256 = re.compile(r"[0-9a-f]{64}\Z", re.ASCII)


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _domain_registry(evidence: dict) -> tuple[bool, str | None]:
    binding = evidence.get("binding")
    contract = binding.get("contract") if type(binding) is dict else None
    if (type(contract) is not dict or contract.get("schema") != "brain-experience-v3"
            or contract.get("sample_contract") != coordinate_samples.SAMPLE_CONTRACT):
        return False, "unsupported_schema_or_sample_contract"
    try:
        experience_schema.validate(contract)
        descriptor = contract.get("coordinate_domain")
        pin = contract.get("coordinate_domain_pin")
        coordinate_samples.validate_domain(descriptor, pin)
        registry = coordinate_samples.domain_registry(contract)
    except (TypeError, ValueError, KeyError):
        return False, "invalid_coordinate_domain_registry"
    expected_pin = _digest(coordinate_samples.SLOT_DOMAIN)
    if descriptor != coordinate_samples.SLOT_DOMAIN or pin != expected_pin or registry.get(pin) != descriptor:
        return False, "unsupported_coordinate_domain"
    return True, pin


def map_segments(evidence: dict, split_by_row: dict[str, str]) -> dict:
    """Return deterministic exact segments, row mapping status and pair conflicts.

    This helper accepts already hash-bound evidence. Its output makes no claim
    that caller-supplied hashes authenticate storage; strict reading belongs to
    ``snapshot_evidence.read`` in the public adapter.
    """
    rows = evidence["rows"]
    if len(rows) > _MAX_ROWS:
        raise ValueError("temporal_snapshot_mapping_snapshot_bound")
    supported, domain_pin = _domain_registry(evidence)
    row_by_id = {row["id"]: row for row in rows if type(row) is dict and type(row.get("id")) is str}
    row_index_by_id = {row["id"]: index for index, row in enumerate(rows)
                       if type(row) is dict and type(row.get("id")) is str}
    states: dict[str, dict] = {}
    segments: list[dict] = []
    segment_owner: dict[str, tuple[str, str]] = {}

    def emit(row_id: str, kind: str, index: int, path: str, extent: dict,
             *, artifact_sha: str | None = None, completion_evidence: list | None = None,
             target_name: str | None = None) -> None:
        start, end = extent.get("start_coordinate"), extent.get("end_coordinate_exclusive")
        if type(start) is not int or type(end) is not int or not 0 <= start <= _MAX_VALUE or not 0 <= end <= _MAX_VALUE:
            states[row_id]["unknown_reasons"].append("extent_out_of_supported_bounds")
            return
        if start >= end:
            states[row_id]["unknown_reasons"].append("invalid_half_open_extent")
            return
        if len(segments) >= _MAX_SEGMENTS:
            raise ValueError("temporal_snapshot_mapping_expanded_segment_bound")
        identifier = f"seg{len(segments):04d}"
        item = {"segment_id": identifier, "row_id": row_id, "kind": kind,
                "index": index, "domain_pin": domain_pin, "start_coordinate": start,
                "end_coordinate_exclusive": end, "source_path": path}
        if artifact_sha is not None:
            item["artifact_sha"] = artifact_sha
        if completion_evidence is not None:
            item["completion_evidence"] = completion_evidence
        if target_name is not None:
            item["target_name"] = target_name
        segments.append(item)
        segment_owner[identifier] = (row_id, split_by_row.get(row_id, ""))
        states[row_id]["segment_ids"].append(identifier)

    for row_id in sorted(row_by_id):
        row = row_by_id[row_id]
        reasons: list[str] = []
        if not supported:
            reasons.append(domain_pin or "unsupported_coordinate_domain")
        states[row_id] = {"status": "unknown", "unknown_reasons": reasons,
                          "segment_ids": [], "clock_facts": {}, "targets": []}
        if not supported:
            continue
        states[row_id]["clock_facts"] = {
            key: row.get(key) for key in (
                "decision_ns", "input_available_ns", "target_available_ns", "availability_mode"
            ) if key in row
        }
        dependencies = row.get("input_dependencies")
        if type(dependencies) is list:
            states[row_id]["clock_facts"]["dependency_available_ns"] = [
                {"index": index, "available_ns": dep.get("available_ns") if type(dep) is dict else None}
                for index, dep in enumerate(dependencies)
            ]
        if type(dependencies) is not list or not dependencies:
            reasons.append("missing_or_invalid_input_dependencies")
            dependencies = []
        for index, dep in enumerate(dependencies):
            path = f"rows[{row_index_by_id[row_id]}].input_dependencies[{index}]"
            origin = row.get("origin")
            if (type(dep) is not dict
                    or set(dep) != {"artifact_sha", "domain_pin", "start_coordinate", "end_coordinate_exclusive", "available_ns"}
                    or dep.get("domain_pin") != domain_pin
                    or type(dep.get("artifact_sha")) is not str
                    or _SHA256.fullmatch(dep["artifact_sha"]) is None
                    or type(dep.get("available_ns")) is not int
                    or type(origin) is not dict or origin.get("domain_pin") != domain_pin
                    or type(origin.get("coordinate")) is not int
                    or type(dep.get("end_coordinate_exclusive")) is int
                    and dep["end_coordinate_exclusive"] > origin["coordinate"] + 1):
                reasons.append("unsupported_or_malformed_input_dependency")
                continue
            emit(row_id, "input_dependency", index, path, dep, artifact_sha=dep["artifact_sha"])

        windows, statuses = row.get("target_windows"), row.get("target_status")
        targets = evidence.get("binding", {}).get("contract", {}).get("targets", [])
        if type(windows) is not list or type(statuses) is not list or len(windows) != len(statuses) or len(windows) != len(targets):
            reasons.append("missing_or_inconsistent_target_windows")
            windows, statuses = [], []
        for index, (target, window, status) in enumerate(zip(targets, windows, statuses)):
            target_name = target.get("name") if type(target) is dict else None
            target_fact = {"index": index, "name": target_name, "status": status}
            if type(row.get("target_available_ns")) is list and index < len(row["target_available_ns"]):
                target_fact["available_ns"] = row["target_available_ns"][index]
            if type(row.get("target_details")) is list and index < len(row["target_details"]):
                target_fact["details"] = row["target_details"][index]
            if type(window) is dict:
                target_fact.update({key: window.get(key) for key in (
                    "domain_pin", "completion_status", "completion_evidence", "support_reasons",
                    "maturity_coordinate_exclusive")})
            states[row_id]["targets"].append(target_fact)
            if status != "exact":
                reasons.append(f"target_status_{status if type(status) is str else 'unknown'}")
                continue
            window_start = window.get("start_coordinate") if type(window) is dict else None
            window_end = window.get("end_coordinate_exclusive") if type(window) is dict else None
            maturity = window.get("maturity_coordinate_exclusive") if type(window) is dict else None
            origin = row.get("origin")
            origin_coordinate = origin.get("coordinate") if type(origin) is dict else None
            evidence_pins = window.get("completion_evidence") if type(window) is dict else None
            support_reasons = window.get("support_reasons") if type(window) is dict else None
            if (type(window) is not dict or window.get("domain_pin") != domain_pin
                    or set(window) != {"domain_pin", "start_coordinate", "end_coordinate_exclusive", "maturity_coordinate_exclusive", "completion_status", "completion_evidence", "support_reasons"}
                    or window.get("completion_status") != "complete"
                    or type(window_start) is not int or type(window_end) is not int
                    or type(maturity) is not int or type(origin_coordinate) is not int
                    or window_start <= origin_coordinate or maturity < window_end
                    or type(evidence_pins) is not list or not evidence_pins
                    or type(support_reasons) is not list
                    or any(type(reason) is not str for reason in support_reasons)
                    or any(type(pin) is not str or _SHA256.fullmatch(pin) is None for pin in evidence_pins)):
                reasons.append("target_window_not_exact_complete_or_provenanced")
                continue
            if maturity < 0 or maturity > _MAX_VALUE:
                reasons.append("extent_out_of_supported_bounds")
                continue
            emit(row_id, "target_window", index,
                 f"rows[{row_index_by_id[row_id]}].target_windows[{index}]", window,
                 completion_evidence=window["completion_evidence"], target_name=target_name)

        if not dependencies or not targets or len(states[row_id]["segment_ids"]) != len(dependencies) + len(targets):
            if not reasons:
                reasons.append("incomplete_temporal_mapping")
        states[row_id]["unknown_reasons"] = sorted(set(reasons))
        states[row_id]["status"] = "complete" if not reasons else "partial"

    if len(segments) > _MAX_SEGMENTS:
        raise ValueError("temporal_snapshot_mapping_expanded_segment_bound")

    return {"segments": sorted(segments, key=lambda x: (x["row_id"], x["kind"], x["index"])),
            "states": states, "segment_owner": segment_owner}


def conflicts(mapped: dict, split_by_row: dict[str, str], embargo: int) -> list[dict]:
    """Return every segment pair conflict, retaining stable reverse provenance."""
    rows = []
    owners = {}
    for segment in mapped["segments"]:
        split = split_by_row.get(segment["row_id"])
        if split not in {"train", "test"}:
            continue
        rows.append({"id": segment["segment_id"], "role": split,
                     "start": segment["start_coordinate"], "end": segment["end_coordinate_exclusive"]})
        owners[segment["segment_id"]] = segment
    diagnostic = purged_temporal_split.analyze({"rows": rows, "embargo": embargo})
    by_id = {item["id"]: item for item in diagnostic["reasons"]}
    out = []
    for train_id in sorted(by_id):
        for match in by_id[train_id]["matches"]:
            train, test = owners[train_id], owners[match["test_id"]]
            out.append({"train_row_id": train["row_id"], "test_row_id": test["row_id"],
                        "reason": match["reason"],
                        "train_segment": train["segment_id"], "test_segment": test["segment_id"]})
    return sorted(out, key=lambda item: (item["train_row_id"], item["test_row_id"],
                                        item["reason"], item["train_segment"], item["test_segment"]))
