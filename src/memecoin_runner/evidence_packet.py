"""Strict validation for caller-supplied, byte-pinned evidence packets.

This module validates declarations and bindings only. A matching digest never
establishes provenance, truth, or scientific meaning.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any


_HASH = re.compile(r"[0-9a-f]{64}\Z")
_DECLARATION_KEYS = {"axes", "roster_complete", "rows", "declared_counts"}
_AXIS_KEYS = {"population", "window", "targets", "representation", "clock"}
_STATES = ("observed", "censored", "missing", "unknown")


def _error(reason: str) -> None:
    raise ValueError(f"evidence_packet_{reason}")


def _strict_int(value: Any) -> bool:
    return type(value) is int and value >= 0


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys or any(type(k) is not str for k in value):
        _error(f"{where}_keys")
    return value


def _string(value: Any, where: str) -> str:
    if type(value) is not str or not value:
        _error(f"{where}_string")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _error(f"{where}_string")
    return value


def _hash(value: Any, where: str) -> str:
    if type(value) is not str or _HASH.fullmatch(value) is None:
        _error(f"{where}_hash")
    return value


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _error("duplicate_key")
        result[key] = value
    return result


def _constant(_: str) -> Any:
    _error("nonfinite_json")


def _loads(text: str) -> Any:
    try:
        value = json.loads(text, object_pairs_hook=_pairs, parse_constant=_constant)
        _check_json(value)
        return value
    except ValueError as exc:
        if str(exc).startswith("evidence_packet_"):
            raise
        _error("invalid_json")
    except (TypeError, RecursionError):
        _error("invalid_json")


def _check_json(value: Any) -> None:
    """Reject Python-only values before canonical JSON serialization."""
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            _error("nonfinite_json")
        return
    if type(value) is list:
        for item in value:
            _check_json(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                _error("non_string_key")
            _check_json(item)
        return
    _error("non_json_value")


def canonical_json(value: Any) -> bytes:
    """Return deterministic UTF-8 JSON bytes for finite strict JSON values."""
    _check_json(value)
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        _error("invalid_json")


def _axis_definition(value: Any, name: str) -> Any:
    if value is None:
        return None
    if name == "population":
        obj = _object(value, {"id", "definition_sha256"}, "population")
        return {"id": _string(obj["id"], "population_id"),
                "definition_sha256": _hash(obj["definition_sha256"], "population_definition")}
    if name == "window":
        obj = _object(value, {"start_ns", "end_ns"}, "window")
        start, end = obj["start_ns"], obj["end_ns"]
        if not _strict_int(start) or not _strict_int(end) or start >= end:
            _error("window_bounds")
        return {"start_ns": start, "end_ns": end}
    if name == "targets":
        if type(value) is not list:
            _error("targets_list")
        targets = []
        seen = set()
        for item in value:
            obj = _object(item, {"id", "definition_sha256", "horizon_ns"}, "target")
            ident = _string(obj["id"], "target_id")
            horizon = obj["horizon_ns"]
            if ident in seen:
                _error("duplicate_target")
            if not _strict_int(horizon):
                _error("target_horizon")
            seen.add(ident)
            targets.append({"id": ident,
                            "definition_sha256": _hash(obj["definition_sha256"], "target_definition"),
                            "horizon_ns": horizon})
        return sorted(targets, key=lambda item: item["id"])
    if name == "representation":
        obj = _object(value, {"profile", "schema_sha256", "mask_semantics"}, "representation")
        return {"profile": _string(obj["profile"], "representation_profile"),
                "schema_sha256": _hash(obj["schema_sha256"], "representation_schema"),
                "mask_semantics": _string(obj["mask_semantics"], "mask_semantics")}
    obj = _object(value, {"unit", "basis", "availability"}, "clock")
    if obj["unit"] != "ns" or type(obj["unit"]) is not str:
        _error("clock_unit")
    return {"unit": "ns", "basis": _string(obj["basis"], "clock_basis"),
            "availability": _string(obj["availability"], "clock_availability")}


def validate_declaration(value: Any, *, cutoff_ns: int | None = None) -> dict[str, Any]:
    """Validate and detach a packet declaration, returning its normalized form."""
    if cutoff_ns is not None and not _strict_int(cutoff_ns):
        _error("cutoff_ns")
    obj = _object(value, _DECLARATION_KEYS, "declaration")
    axes_obj = _object(obj["axes"], _AXIS_KEYS, "axes")
    axes = {name: _axis_definition(axes_obj[name], name) for name in
            ("population", "window", "targets", "representation", "clock")}
    roster_complete = obj["roster_complete"]
    if type(roster_complete) is not bool:
        _error("roster_complete_bool")
    rows = []
    identities = set()
    targets = None if axes["targets"] is None else {item["id"] for item in axes["targets"]}
    window = axes["window"]
    for row in obj["rows"] if type(obj["rows"]) is list else _bad("rows_list"):
        row_obj = _object(row, {"decision_id", "cohort", "target", "decision_ns", "status"}, "row")
        decision_id = _string(row_obj["decision_id"], "decision_id")
        cohort = _string(row_obj["cohort"], "cohort")
        target = _string(row_obj["target"], "row_target")
        decision_ns = row_obj["decision_ns"]
        status = row_obj["status"]
        if not _strict_int(decision_ns):
            _error("decision_ns")
        if status not in _STATES or type(status) is not str:
            _error("row_status")
        if targets is not None and len(targets) == 0:
            _error("rows_without_targets")
        if targets is not None and target not in targets:
            _error("undeclared_target")
        if window is not None and not window["start_ns"] <= decision_ns < window["end_ns"]:
            _error("row_outside_window")
        if cutoff_ns is not None and decision_ns > cutoff_ns:
            _error("row_after_cutoff")
        identity = (decision_id, target)
        if identity in identities:
            _error("duplicate_identity")
        identities.add(identity)
        rows.append({"decision_id": decision_id, "cohort": cohort, "target": target,
                     "decision_ns": decision_ns, "status": status})
    rows.sort(key=lambda item: (item["decision_id"], item["target"]))

    actual: dict[tuple[str, str], dict[str, int]] = {}
    for row in rows:
        scope = (row["cohort"], row["target"])
        counts = actual.setdefault(scope, {"total": 0, **{state: 0 for state in _STATES}})
        counts["total"] += 1
        counts[row["status"]] += 1
    raw_counts = obj["declared_counts"]
    normalized_counts = None
    if raw_counts is not None:
        if type(raw_counts) is not list:
            _error("declared_counts_list")
        normalized_counts = []
        seen_scopes = set()
        for count in raw_counts:
            count_obj = _object(count, {"cohort", "target", "total", "observed", "censored", "missing", "unknown"}, "count")
            cohort = _string(count_obj["cohort"], "count_cohort")
            target = _string(count_obj["target"], "count_target")
            scope = (cohort, target)
            if scope in seen_scopes:
                _error("duplicate_count_scope")
            seen_scopes.add(scope)
            vals = {key: count_obj[key] for key in ("total", *_STATES)}
            if any(not _strict_int(v) for v in vals.values()):
                _error("count_integer")
            if sum(vals[state] for state in _STATES) != vals["total"]:
                _error("count_conservation")
            if vals != actual.get(scope, {"total": 0, **{state: 0 for state in _STATES}}):
                _error("count_mismatch")
            if scope not in actual and any(vals.values()):
                _error("count_mismatch")
            if targets is not None and target not in targets:
                _error("count_undeclared_target")
            normalized_counts.append({"cohort": cohort, "target": target, **vals})
        if not set(actual).issubset(seen_scopes):
            _error("count_scope_missing")
        normalized_counts.sort(key=lambda item: (item["cohort"], item["target"]))
    return {"axes": axes, "roster_complete": roster_complete, "rows": rows,
            "declared_counts": normalized_counts}


def _bad(reason: str) -> Any:
    _error(reason)


def _typed_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(_typed_equal(left[k], right[k]) for k in left)
    if type(left) is list:
        return len(left) == len(right) and all(_typed_equal(a, b) for a, b in zip(left, right))
    return left == right


def _bound_json(binding: dict[str, Any], label: str) -> tuple[str, Any | None, str]:
    digest = _hash(binding["sha256"], f"{label}_sha256")
    text = binding["json_text"]
    if text is None:
        return digest, None, "asserted"
    if type(text) is not str:
        _error(f"{label}_json_text")
    raw = text.encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != digest:
        _error(f"{label}_hash_mismatch")
    return digest, _loads(text), "verified_bytes"


def validate_packet(value: Any, *, cutoff_ns: int | None = None) -> dict[str, Any]:
    """Validate one packet and report asserted or exact-byte-verified bindings."""
    obj = _object(value, {"packet_id", "artifact", "input", "declaration"}, "packet")
    packet_id = _string(obj["packet_id"], "packet_id")
    artifact_binding = _object(obj["artifact"], {"sha256", "json_text"}, "artifact_binding")
    input_binding = _object(obj["input"], {"sha256", "json_text"}, "input_binding")
    declaration = validate_declaration(obj["declaration"], cutoff_ns=cutoff_ns)
    artifact_digest, artifact_doc, artifact_status = _bound_json(artifact_binding, "artifact")
    input_digest, _, input_status = _bound_json(input_binding, "input")
    if artifact_status == "verified_bytes":
        artifact_obj = _object(artifact_doc, {"schema", "input_sha256", "declaration"}, "artifact_body")
        if type(artifact_obj["schema"]) is not str or artifact_obj["schema"] != "brain-evidence-packet.v1":
            _error("artifact_schema")
        if _hash(artifact_obj["input_sha256"], "artifact_input_sha256") != input_digest:
            _error("artifact_input_binding")
        if not _typed_equal(artifact_obj["declaration"], obj["declaration"]):
            _error("artifact_declaration_binding")
    axes_status = "bound_to_verified_artifact" if artifact_status == "verified_bytes" else "asserted"
    return {"packet_id": packet_id, "declaration": declaration,
            "bindings": {"artifact_sha256": artifact_digest, "input_sha256": input_digest,
                         "artifact_status": artifact_status, "input_status": input_status,
                         "axes_status": axes_status, "facts_status": "declared"}}
