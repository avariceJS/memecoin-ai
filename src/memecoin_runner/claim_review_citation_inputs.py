"""Strict validation and persistence for inert claim-review citation requests.

Citation files contain only bounded selectors and native identity hashes. They
never contain excerpts or executable instructions, and a digest identifies
supplied JSON without authenticating producer facts.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from .claim_review import analyze
from .claim_review_contract import canonical_sha256, prepare

_SCHEMA = "brain-claim-review-citation.v1"
_CURSOR_SCHEMA = "brain-claim-review-cursor.v1"
_ORDER = "claim_id,requirement_id"
_HEX_256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_STRING = 512
_MAX_IDENTITIES = 10_000
# A fixed storage/transport bound; reject rather than truncate a citation.
MAX_CITATION_BYTES = 64 * 1024
_CITATION_KEYS = {"schema", "input_sha256", "report_sha256", "selector", "order", "limit", "cursor"}
_CURSOR_KEYS = {"schema", "input_sha256", "report_sha256", "selector_sha256", "order", "limit", "offset"}


def _fail(message: str) -> None:
    raise ValueError(message)


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict:
        _fail(f"{where}: expected object")
    missing, extra = keys - value.keys(), value.keys() - keys
    if missing:
        _fail(f"{where}: missing required fields")
    if extra:
        _fail(f"{where}: unknown fields")
    return value


def _string(value: Any, where: str) -> None:
    if type(value) is not str or not value.strip() or len(value) > _MAX_STRING:
        _fail(f"{where}: expected bounded nonempty string")


def _digest(value: Any, where: str) -> None:
    if type(value) is not str or _HEX_256.fullmatch(value) is None:
        _fail(f"{where}: expected lowercase SHA-256")


def _limit(value: Any, where: str = "limit") -> None:
    if type(value) is not int or not 1 <= value <= 100:
        _fail(f"{where}: expected plain integer from 1 through 100")


def _unique_pairs(value: Any) -> list[dict[str, str]]:
    if type(value) is not list or len(value) > _MAX_IDENTITIES:
        _fail("selector.identities: expected bounded array")
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, str]] = []
    for index, item in enumerate(value):
        where = f"selector.identities[{index}]"
        _object(item, {"claim_id", "requirement_id"}, where)
        _string(item["claim_id"], f"{where}.claim_id")
        _string(item["requirement_id"], f"{where}.requirement_id")
        pair = (item["claim_id"], item["requirement_id"])
        if pair in seen:
            _fail(f"{where}: duplicate identity")
        seen.add(pair)
        result.append({"claim_id": pair[0], "requirement_id": pair[1]})
    return result


def validate_selector(selector: Any) -> dict[str, Any]:
    """Validate the exact all/requirements selector without coercion."""
    if type(selector) is not dict or type(selector.get("mode")) is not str:
        _fail("selector: expected exact selector object")
    if selector["mode"] == "all":
        _object(selector, {"mode"}, "selector")
        return {"mode": "all"}
    if selector["mode"] == "requirements":
        _object(selector, {"mode", "identities"}, "selector")
        return {"mode": "requirements", "identities": _unique_pairs(selector["identities"])}
    _fail("selector.mode: unsupported mode")


def _selector_sha256(selector: dict[str, Any]) -> str:
    normalized = validate_selector(selector)
    if normalized["mode"] == "requirements":
        normalized["identities"].sort(key=lambda pair: (pair["claim_id"], pair["requirement_id"]))
    return canonical_sha256(normalized)


def validate_cursor(cursor: Any) -> dict[str, Any]:
    """Validate a versioned position's exact shape and plain integer fields."""
    _object(cursor, _CURSOR_KEYS, "cursor")
    if type(cursor["schema"]) is not str or cursor["schema"] != _CURSOR_SCHEMA:
        _fail("cursor.schema: unsupported schema")
    for key in ("input_sha256", "report_sha256", "selector_sha256"):
        _digest(cursor[key], f"cursor.{key}")
    if type(cursor["order"]) is not str or cursor["order"] != _ORDER:
        _fail("cursor.order: unsupported order")
    _limit(cursor["limit"], "cursor.limit")
    if type(cursor["offset"]) is not int or cursor["offset"] < 0:
        _fail("cursor.offset: expected plain nonnegative integer")
    return dict(cursor)


def validate_citation(citation: Any) -> dict[str, Any]:
    """Validate a citation record and its optional cursor binding."""
    _object(citation, _CITATION_KEYS, "citation")
    if type(citation["schema"]) is not str or citation["schema"] != _SCHEMA:
        _fail("citation.schema: unsupported schema")
    _digest(citation["input_sha256"], "citation.input_sha256")
    _digest(citation["report_sha256"], "citation.report_sha256")
    selector = validate_selector(citation["selector"])
    if type(citation["order"]) is not str or citation["order"] != _ORDER:
        _fail("citation.order: unsupported order")
    _limit(citation["limit"], "citation.limit")
    cursor = None if citation["cursor"] is None else validate_cursor(citation["cursor"])
    result = {
        "schema": _SCHEMA,
        "input_sha256": citation["input_sha256"],
        "report_sha256": citation["report_sha256"],
        "selector": selector,
        "order": _ORDER,
        "limit": citation["limit"],
        "cursor": cursor,
    }
    if cursor is not None and (
        cursor["input_sha256"] != result["input_sha256"]
        or cursor["report_sha256"] != result["report_sha256"]
        or cursor["selector_sha256"] != _selector_sha256(selector)
        or cursor["order"] != result["order"]
        or cursor["limit"] != result["limit"]
    ):
        _fail("cursor: context mismatch")
    if len(_encode(result)) > MAX_CITATION_BYTES:
        _fail("citation: exceeds serialized size limit")
    return result


def prepare_citation(
    packet: Any,
    report: Any,
    selector: Any,
    *,
    limit: int = 50,
    cursor: Any = None,
) -> dict[str, Any]:
    """Build a citation only after validating and regenerating the full report."""
    supplied = prepare(packet)
    expected_report = analyze(supplied)
    if type(report) is not dict or type(report.get("content_sha256")) is not str:
        _fail("report: does not match native analysis")
    content = {key: value for key, value in report.items() if key != "content_sha256"}
    if canonical_sha256(content) != expected_report["content_sha256"]:
        _fail("report: does not match native analysis")
    # Hash equality alone is insufficient for Python bool/int and altered types.
    if _typed_json(report) != _typed_json(expected_report):
        _fail("report: does not match native analysis")
    selected = validate_selector(selector)
    _limit(limit)
    record = {
        "schema": _SCHEMA,
        "input_sha256": expected_report["input_sha256"],
        "report_sha256": expected_report["content_sha256"],
        "selector": selected,
        "order": _ORDER,
        "limit": limit,
        "cursor": None if cursor is None else validate_cursor(cursor),
    }
    result = validate_citation(record)
    if len(_encode(result)) > MAX_CITATION_BYTES:
        _fail("citation: exceeds serialized size limit")
    return result


def _typed_json(value: Any) -> str:
    """Stable typed encoding; keep boolean/int/float distinctions explicit."""
    def tagged(item: Any) -> Any:
        if type(item) is dict:
            return ["object", [[key, tagged(item[key])] for key in sorted(item)]]
        if type(item) is list:
            return ["array", [tagged(child) for child in item]]
        if item is None:
            return ["null"]
        if type(item) is bool:
            return ["boolean", item]
        if type(item) is int:
            return ["integer", item]
        if type(item) is float:
            return ["number", item]
        if type(item) is str:
            return ["string", item]
        return ["invalid"]
    return json.dumps(tagged(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite_json_number")


def _finite_float(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("nonfinite_json_number")
    return result


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _encode(citation: dict[str, Any]) -> bytes:
    try:
        return (json.dumps(citation, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ValueError("citation: cannot encode JSON") from exc


def write_citation(path: str | os.PathLike[str], citation: Any) -> dict[str, Any]:
    """Atomically persist a validated bounded citation JSON file."""
    validated = validate_citation(citation)
    encoded = _encode(validated)
    if len(encoded) > MAX_CITATION_BYTES:
        _fail("citation: exceeds serialized size limit")
    target = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return validated


def read_citation(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Read one strict bounded citation, rejecting duplicate keys and constants."""
    raw = Path(path).read_bytes()
    if len(raw) > MAX_CITATION_BYTES:
        _fail("citation: exceeds serialized size limit")
    try:
        parsed = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant,
                            parse_float=_finite_float, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("citation: invalid JSON") from exc
    return validate_citation(parsed)
