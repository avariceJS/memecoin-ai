"""Compare two explicitly supplied, byte-pinned evidence packets.

This is an offline declaration/support qualification API. It does not discover
files or establish provenance, row truth, independence, causality, significance,
improvement, promotion, or operational permission. The denominator is exactly
the finite identity roster supplied in either packet; an absent identity is a
known side-only member only when the opposite roster declares itself complete.

Synthetic module CLI example::

    python -m memecoin_runner.evidence_comparability < packet.json

The input is one JSON object with ``schema``, ``parameters``, ``left`` and
``right``. Output is deterministic JSON; malformed input exits with status 2.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any

from .evidence_packet import canonical_json, validate_packet
from .evidence_support import reconcile


_INPUT_SCHEMA = "brain-evidence-comparison-input.v1"
_RESULT_SCHEMA = "brain-evidence-comparability.v1"
_AXES = ("population", "window", "targets", "representation", "clock")


def _fail(reason: str) -> None:
    raise ValueError(f"evidence_comparability_{reason}")


def _object(value: Any, keys: set[str], reason: str) -> dict[str, Any]:
    if type(value) is not dict or set(value) != keys or any(type(k) is not str for k in value):
        _fail(reason)
    return value


def _compatible_axes(left: dict[str, Any], right: dict[str, Any]) -> tuple[list[dict[str, str]], list[str]]:
    results: list[dict[str, str]] = []
    reasons: list[str] = []
    for name in _AXES:
        lvalue, rvalue = left["declaration"]["axes"][name], right["declaration"]["axes"][name]
        if lvalue is None or rvalue is None:
            status, reason = "unknown", f"{name}_unknown"
        elif lvalue != rvalue:
            status, reason = "incompatible", f"{name}_mismatch"
        else:
            status, reason = "compatible", f"{name}_compatible"
        results.append({"axis": name, "status": status, "reason": reason})
        if status != "compatible":
            reasons.append(reason)
    return results, reasons


def analyze(payload: Any) -> dict[str, Any]:
    """Validate and compare two packets without modifying *payload*.

    All hash pins bind exact supplied UTF-8 bytes when ``json_text`` is present.
    If bytes are omitted, their format-checked SHA256 values remain assertions.
    The result preserves both complete packet-validation records and the entire
    support reconciliation output.
    """
    request = _object(payload, {"schema", "parameters", "left", "right"}, "input_keys")
    if type(request["schema"]) is not str or request["schema"] != _INPUT_SCHEMA:
        _fail("input_schema")
    params = _object(request["parameters"], {"role", "cutoff_ns"}, "parameters_keys")
    if type(params["role"]) is not str or params["role"] != "offline_review":
        _fail("role")
    cutoff = params["cutoff_ns"]
    if cutoff is not None and (type(cutoff) is not int or cutoff < 0):
        _fail("cutoff_ns")

    left = validate_packet(request["left"], cutoff_ns=cutoff)
    right = validate_packet(request["right"], cutoff_ns=cutoff)
    axes, reasons = _compatible_axes(left, right)
    support = reconcile(left["declaration"], right["declaration"])
    if support["identity_mismatches"]:
        reasons.append("identity_mismatch")
    for label, packet in (("left", left), ("right", right)):
        if not packet["declaration"]["roster_complete"]:
            reasons.append(f"roster_incomplete_{label}")
        bindings = packet["bindings"]
        if bindings["artifact_status"] != "verified_bytes":
            reasons.append(f"artifact_asserted_{label}")
        if bindings["input_status"] != "verified_bytes":
            reasons.append(f"input_asserted_{label}")
    if support["summary"]["common_observed_count"] == 0:
        reasons.append("no_common_observed_support")
    reasons = sorted(set(reasons))

    if any(axis["status"] == "incompatible" for axis in axes) or support["identity_mismatches"]:
        status = "incompatible"
    elif any(axis["status"] == "unknown" for axis in axes) or any(
        reason.startswith(("roster_incomplete_", "artifact_asserted_", "input_asserted_"))
        or reason == "no_common_observed_support" for reason in reasons
    ):
        status = "unknown"
    else:
        status = "comparable_for_review"

    result: dict[str, Any] = {
        "schema": _RESULT_SCHEMA,
        "kind": "evidence_comparability",
        "parameters": {"role": params["role"], "cutoff_ns": cutoff},
        "input_sha256": hashlib.sha256(canonical_json(payload)).hexdigest(),
        "packets": {"left": left, "right": right},
        "axes": axes,
        "support": support,
        "status": status,
        "reasons": reasons,
        "limitations": [
            "Support denominators cover only the finite identities supplied by either packet, not an inferred full population.",
            "A byte-verified digest proves byte equality to the supplied digest only; it does not establish provenance, row truth, or scientific meaning.",
            "Comparable for review is metadata qualification only; it does not prove independence, causality, significance, improvement, or promotion eligibility.",
            "No forecasts, losses, scores, models, or upstream evidence are recomputed or verified.",
        ],
    }
    result["content_sha256"] = hashlib.sha256(canonical_json(result)).hexdigest()
    return result


def _reject_constant(_: str) -> Any:
    _fail("nonfinite_json")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate_key")
        result[key] = value
    return result


def _main() -> int:
    try:
        payload = json.load(sys.stdin, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        result = analyze(payload)
        sys.stdout.buffer.write(canonical_json(result) + b"\n")
        return 0
    except (ValueError, TypeError, RecursionError, UnicodeError) as exc:
        message = str(exc)
        if not message.startswith("evidence_"):
            message = "evidence_comparability_invalid_json"
        error = {"schema": "brain-evidence-comparability-error.v1", "error": message}
        sys.stdout.buffer.write(canonical_json(error) + b"\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
