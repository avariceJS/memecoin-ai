"""Strict detached validation for sealed claim-review JSON contracts.

``canonical_sha256`` hashes plain, bounded JSON using the claim-review canonical
encoding. ``prepare`` validates the complete input envelope and returns an
independent copy with the same shape; it deliberately does not classify evidence
or claims. A digest establishes supplied JSON identity only, not truth.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

_HEX_256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_DEPTH = 64
_MAX_JSON_ITEMS = 10_000
_MAX_EVIDENCE = 1_000
_MAX_CLAIMS = 1_000
_MAX_REQUIREMENTS = 1_000
_INPUT_KEYS = {"schema", "parameters", "evidence", "claims"}
_CONTENT_KEYS = {
    "schema", "kind", "parameters", "input_pins", "assertions",
    "support", "limitations", "native",
}
_ASSERTION_STATUSES = {"supported", "contradicted", "unknown", "unsupported"}
_VERIFICATION = {"verified_from_supplied_bytes", "declared", "unverified"}


def _fail(message: str) -> None:
    raise ValueError(message)


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict:
        _fail(f"{where}: expected object")
    actual = set(value)
    missing = keys - actual
    extra = actual - keys
    if missing:
        _fail(f"{where}: missing required fields")
    if extra:
        _fail(f"{where}: unknown fields")
    return value


def _nonempty_string(value: Any, where: str) -> None:
    if type(value) is not str or not value.strip():
        _fail(f"{where}: expected nonempty string")


def _plain_nonnegative_int(value: Any, where: str) -> None:
    if type(value) is not int or value < 0:
        _fail(f"{where}: expected nonnegative integer")


def _digest(value: Any, where: str) -> None:
    if type(value) is not str or _HEX_256.fullmatch(value) is None:
        _fail(f"{where}: expected lowercase SHA-256")


def _json_value(value: Any, where: str, depth: int = 0) -> None:
    if depth > _MAX_DEPTH:
        _fail(f"{where}: JSON nesting exceeds limit")
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            _fail(f"{where}: non-finite JSON number")
        return
    if type(value) is list:
        if len(value) > _MAX_JSON_ITEMS:
            _fail(f"{where}: JSON array exceeds limit")
        for item in value:
            _json_value(item, where, depth + 1)
        return
    if type(value) is dict:
        if len(value) > _MAX_JSON_ITEMS:
            _fail(f"{where}: JSON object exceeds limit")
        for key, item in value.items():
            if type(key) is not str:
                _fail(f"{where}: JSON object keys must be strings")
            _json_value(item, where, depth + 1)
        return
    _fail(f"{where}: expected plain JSON value")


def _unique_id(value: Any, where: str, seen: set[str]) -> None:
    _nonempty_string(value, where)
    if value in seen:
        _fail(f"{where}: duplicate ID")
    seen.add(value)


def _pins(value: Any, where: str) -> None:
    if type(value) is not list or len(value) > _MAX_JSON_ITEMS:
        _fail(f"{where}: expected bounded array")
    seen: set[str] = set()
    for index, pin in enumerate(value):
        item_where = f"{where}[{index}]"
        _object(pin, {"id", "sha256"}, item_where)
        _unique_id(pin["id"], f"{item_where}.id", seen)
        _digest(pin["sha256"], f"{item_where}.sha256")


def canonical_sha256(value: Any) -> str:
    """Return SHA-256 of bounded plain JSON in the canonical contract encoding."""
    _json_value(value, "value")
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        _fail("value: cannot encode canonical JSON")
    return hashlib.sha256(encoded).hexdigest()


def prepare(payload: Any) -> dict[str, Any]:
    """Validate a claim-review input and return a fresh, detached same-shape copy.

    Structural defects raise stable ``ValueError`` messages. Well-formed but
    incorrect evidence digests/references are retained for later analysis.
    """
    _object(payload, _INPUT_KEYS, "input")
    if payload["schema"] != "brain-claim-review-input.v1" or type(payload["schema"]) is not str:
        _fail("input.schema: unsupported schema")

    parameters = _object(payload["parameters"], {"role", "profile", "cutoff_ns"}, "parameters")
    _nonempty_string(parameters["role"], "parameters.role")
    _nonempty_string(parameters["profile"], "parameters.profile")
    _plain_nonnegative_int(parameters["cutoff_ns"], "parameters.cutoff_ns")

    evidence = payload["evidence"]
    if type(evidence) is not list or len(evidence) > _MAX_EVIDENCE:
        _fail("evidence: expected array within limit")
    evidence_ids: set[str] = set()
    for index, packet in enumerate(evidence):
        where = f"evidence[{index}]"
        _object(packet, {"id", "sha256", "content"}, where)
        _unique_id(packet["id"], f"{where}.id", evidence_ids)
        _digest(packet["sha256"], f"{where}.sha256")
        content = _object(packet["content"], _CONTENT_KEYS, f"{where}.content")
        _nonempty_string(content["schema"], f"{where}.content.schema")
        _nonempty_string(content["kind"], f"{where}.content.kind")
        _object(content["parameters"], set(content["parameters"]) if type(content["parameters"]) is dict else set(), f"{where}.content.parameters")
        _json_value(content["parameters"], f"{where}.content.parameters")
        _pins(content["input_pins"], f"{where}.content.input_pins")
        assertions = content["assertions"]
        if type(assertions) is not list or len(assertions) > _MAX_JSON_ITEMS:
            _fail(f"{where}.content.assertions: expected bounded array")
        assertion_keys: set[str] = set()
        for ai, assertion in enumerate(assertions):
            aw = f"{where}.content.assertions[{ai}]"
            _object(assertion, {"key", "status", "verification"}, aw)
            _unique_id(assertion["key"], f"{aw}.key", assertion_keys)
            if type(assertion["status"]) is not str or assertion["status"] not in _ASSERTION_STATUSES:
                _fail(f"{aw}.status: unsupported status")
            if type(assertion["verification"]) is not str or assertion["verification"] not in _VERIFICATION:
                _fail(f"{aw}.verification: unsupported value")
        _object(content["support"], set(content["support"]) if type(content["support"]) is dict else set(), f"{where}.content.support")
        _json_value(content["support"], f"{where}.content.support")
        limitations = content["limitations"]
        if type(limitations) is not list or len(limitations) > _MAX_JSON_ITEMS:
            _fail(f"{where}.content.limitations: expected bounded array")
        for li, limitation in enumerate(limitations):
            _nonempty_string(limitation, f"{where}.content.limitations[{li}]")
        _object(content["native"], set(content["native"]) if type(content["native"]) is dict else set(), f"{where}.content.native")
        _json_value(content["native"], f"{where}.content.native")

    claims = payload["claims"]
    if type(claims) is not list or len(claims) > _MAX_CLAIMS:
        _fail("claims: expected array within limit")
    claim_ids: set[str] = set()
    for index, claim in enumerate(claims):
        where = f"claims[{index}]"
        _object(claim, {"id", "subject", "predicate", "value", "requirements"}, where)
        _unique_id(claim["id"], f"{where}.id", claim_ids)
        _nonempty_string(claim["subject"], f"{where}.subject")
        _nonempty_string(claim["predicate"], f"{where}.predicate")
        value = claim["value"]
        if value is not None and type(value) not in (bool, str, int, float):
            _fail(f"{where}.value: expected JSON scalar")
        _json_value(value, f"{where}.value")
        requirements = claim["requirements"]
        if type(requirements) is not list or len(requirements) > _MAX_REQUIREMENTS:
            _fail(f"{where}.requirements: expected array within limit")
        req_ids: set[str] = set()
        for ri, requirement in enumerate(requirements):
            rw = f"{where}.requirements[{ri}]"
            _object(requirement, {
                "id", "evidence_id", "evidence_sha256", "evidence_schema",
                "evidence_kind", "assertion", "expected_parameters",
                "required_input_pins", "max_age_ns",
            }, rw)
            _unique_id(requirement["id"], f"{rw}.id", req_ids)
            for field in ("evidence_id", "assertion", "evidence_schema", "evidence_kind"):
                _nonempty_string(requirement[field], f"{rw}.{field}")
            _digest(requirement["evidence_sha256"], f"{rw}.evidence_sha256")
            _object(requirement["expected_parameters"], set(requirement["expected_parameters"]) if type(requirement["expected_parameters"]) is dict else set(), f"{rw}.expected_parameters")
            _json_value(requirement["expected_parameters"], f"{rw}.expected_parameters")
            _pins(requirement["required_input_pins"], f"{rw}.required_input_pins")
            age = requirement["max_age_ns"]
            if age is not None:
                _plain_nonnegative_int(age, f"{rw}.max_age_ns")
                content = next((p["content"] for p in evidence if p["id"] == requirement["evidence_id"]), None)
                as_of = content["parameters"].get("as_of_ns") if content is not None else None
                # Missing and explicit null availability are descriptive unknowns,
                # not malformed contract structure. Present values stay strict.
                if content is not None and "as_of_ns" in content["parameters"] and as_of is not None:
                    _plain_nonnegative_int(as_of, f"{rw}.evidence.as_of_ns")

    # JSON round trip enforces a fresh recursively detached built-in structure.
    try:
        return json.loads(json.dumps(
            payload, ensure_ascii=False, allow_nan=False,
            separators=(",", ":"),
        ))
    except (TypeError, ValueError, UnicodeEncodeError):
        _fail("input: cannot detach JSON value")
