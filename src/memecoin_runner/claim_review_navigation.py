"""Bounded navigation over an exact native claim-review report.

Navigation verifies the complete report by regenerating it from the explicitly
supplied packet. It preserves producer declarations as declarations and does
not authenticate evidence or authorize operational use.

Responses are capped at 1 MiB of compact UTF-8 JSON. An oversized single
selected item is rejected explicitly; results are never truncated.
"""

from __future__ import annotations

import json
from typing import Any

from .claim_review import analyze
from .claim_review_contract import canonical_sha256, prepare

_CURSOR_SCHEMA = "brain-claim-review-cursor.v1"
_ORDER = "claim_id,requirement_id"
_MAX_PAGE_SIZE = 100
_MAX_SELECTOR_IDENTITIES = 10_000
_MAX_OUTPUT_BYTES = 1_048_576
_CURSOR_KEYS = {
    "schema", "input_sha256", "report_sha256", "selector_sha256",
    "order", "limit", "offset",
}


def _typed_equal(left: Any, right: Any) -> bool:
    """Recursive JSON equality that keeps ``true`` distinct from ``1``."""
    if type(left) is not type(right):
        return False
    if type(left) is dict:
        return left.keys() == right.keys() and all(
            _typed_equal(left[key], right[key]) for key in left
        )
    if type(left) is list:
        return len(left) == len(right) and all(
            _typed_equal(a, b) for a, b in zip(left, right)
        )
    return left == right


def _selector(selector: Any) -> tuple[dict[str, Any], list[tuple[str, str]] | None]:
    if type(selector) is not dict or type(selector.get("mode")) is not str:
        raise ValueError("selector: expected exact selector object")
    mode = selector["mode"]
    if mode == "all":
        if selector.keys() != {"mode"}:
            raise ValueError("selector: unexpected fields for all mode")
        return {"mode": "all"}, None
    if mode != "requirements" or selector.keys() != {"mode", "identities"}:
        raise ValueError("selector: unsupported mode or fields")
    identities = selector["identities"]
    if type(identities) is not list or len(identities) > _MAX_SELECTOR_IDENTITIES:
        raise ValueError("selector.identities: expected bounded array")
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index, identity in enumerate(identities):
        if type(identity) is not dict or identity.keys() != {"claim_id", "requirement_id"}:
            raise ValueError(f"selector.identities[{index}]: expected exact identity object")
        claim_id, requirement_id = identity["claim_id"], identity["requirement_id"]
        if type(claim_id) is not str or not claim_id.strip():
            raise ValueError(f"selector.identities[{index}].claim_id: expected nonempty string")
        if type(requirement_id) is not str or not requirement_id.strip():
            raise ValueError(f"selector.identities[{index}].requirement_id: expected nonempty string")
        pair = (claim_id, requirement_id)
        if pair in seen:
            raise ValueError("selector.identities: duplicate identity")
        seen.add(pair)
        pairs.append(pair)
    pairs.sort()
    return {
        "mode": "requirements",
        "identities": [
            {"claim_id": claim_id, "requirement_id": requirement_id}
            for claim_id, requirement_id in pairs
        ],
    }, pairs


def _cursor(cursor: Any) -> dict[str, Any]:
    if type(cursor) is not dict or cursor.keys() != _CURSOR_KEYS:
        raise ValueError("cursor: expected exact cursor object")
    if type(cursor["schema"]) is not str or cursor["schema"] != _CURSOR_SCHEMA:
        raise ValueError("cursor.schema: unsupported schema")
    for field in ("input_sha256", "report_sha256", "selector_sha256"):
        value = cursor[field]
        if type(value) is not str or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
            raise ValueError(f"cursor.{field}: expected lowercase SHA-256")
    if type(cursor["order"]) is not str or cursor["order"] != _ORDER:
        raise ValueError("cursor.order: unsupported order")
    if type(cursor["limit"]) is not int or not 1 <= cursor["limit"] <= _MAX_PAGE_SIZE:
        raise ValueError("cursor.limit: expected plain integer from 1 to 100")
    if type(cursor["offset"]) is not int or cursor["offset"] < 0:
        raise ValueError("cursor.offset: expected plain nonnegative integer")
    return dict(cursor)


def _encoded_size(value: Any) -> int:
    try:
        return len(json.dumps(
            value, ensure_ascii=False, allow_nan=False, separators=(",", ":"),
        ).encode("utf-8"))
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError) as exc:
        raise ValueError("output: cannot encode bounded JSON") from exc


def _bounded(result: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    for record in records:
        if _encoded_size(record) > _MAX_OUTPUT_BYTES:
            raise ValueError("single_item_exceeds_output_limit")
    if _encoded_size(result) > _MAX_OUTPUT_BYTES:
        raise ValueError("output_exceeds_limit")
    return result


def browse(
    packet: dict[str, Any],
    report: dict[str, Any],
    selector: dict[str, Any],
    *,
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one deterministic page of exact claim/requirement records.

    Both the native input packet and its full native report are mandatory. The
    supplied report is accepted only when it typed-equals a fresh native
    analysis of the validated packet.
    """
    if type(limit) is not int or not 1 <= limit <= _MAX_PAGE_SIZE:
        raise ValueError("limit: expected plain integer from 1 to 100")
    validated_packet = prepare(packet)
    regenerated = analyze(validated_packet)
    if type(report) is not dict or not _typed_equal(report, regenerated):
        raise ValueError("report: does not match native analysis of supplied packet")

    normalized_selector, requested_pairs = _selector(selector)
    selector_sha256 = canonical_sha256(normalized_selector)
    current_cursor = None if cursor is None else _cursor(cursor)
    expected_context = {
        "schema": _CURSOR_SCHEMA,
        "input_sha256": regenerated["input_sha256"],
        "report_sha256": regenerated["content_sha256"],
        "selector_sha256": selector_sha256,
        "order": _ORDER,
        "limit": limit,
    }
    offset = 0
    if current_cursor is not None:
        if any(current_cursor[key] != value for key, value in expected_context.items()):
            raise ValueError("cursor: context mismatch")
        offset = current_cursor["offset"]

    claims_by_id = {claim["id"]: claim for claim in regenerated["claims"]}
    evidence_by_id = {item["id"]: item for item in regenerated["evidence"]}
    if requested_pairs is None:
        selected_pairs = sorted(
            (claim["id"], requirement["id"])
            for claim in regenerated["claims"]
            for requirement in claim["requirements"]
        )
    else:
        selected_pairs = requested_pairs

    resolved: list[tuple[str, str]] = []
    unresolved: list[dict[str, str]] = []
    for claim_id, requirement_id in selected_pairs:
        claim = claims_by_id.get(claim_id)
        if claim is None:
            unresolved.append({
                "claim_id": claim_id,
                "requirement_id": requirement_id,
                "reason": "claim_not_found",
            })
            continue
        if not any(item["id"] == requirement_id for item in claim["requirements"]):
            unresolved.append({
                "claim_id": claim_id,
                "requirement_id": requirement_id,
                "reason": "requirement_not_found",
            })
            continue
        resolved.append((claim_id, requirement_id))

    if offset > len(resolved):
        raise ValueError("cursor.offset: beyond resolved selection")
    page_pairs = resolved[offset:offset + limit]
    records: list[dict[str, Any]] = []
    for claim_id, requirement_id in page_pairs:
        claim = claims_by_id[claim_id]
        requirement = next(item for item in claim["requirements"] if item["id"] == requirement_id)
        evidence = evidence_by_id.get(requirement["evidence_id"])
        records.append({
            "claim": {
                "id": claim["id"],
                "subject": claim["subject"],
                "predicate": claim["predicate"],
                "value": claim["value"],
                "disposition": claim["disposition"],
                "reasons": claim["reasons"],
            },
            "requirement": requirement,
            "supplied_evidence": evidence,
        })

    next_offset = offset + len(page_pairs)
    next_cursor = None
    if next_offset < len(resolved):
        next_cursor = {**expected_context, "offset": next_offset}
    result = {
        "schema": "brain-claim-review-navigation.v1",
        "order": _ORDER,
        "identity": {
            "report_schema": regenerated["schema"],
            "input_sha256": regenerated["input_sha256"],
            "report_sha256": regenerated["content_sha256"],
        },
        "parameters": regenerated["parameters"],
        "summary": regenerated["summary"],
        "selection": normalized_selector,
        "counts": {
            "selected_count": len(selected_pairs),
            "resolved_count": len(resolved),
            "unresolved_count": len(unresolved),
            "page_count": len(records),
            "omitted_count": len(resolved) - len(records),
        },
        "offset": offset,
        "items": records,
        "unresolved": unresolved,
        "next_cursor": next_cursor,
        "limitations": regenerated["limitations"],
    }
    return _bounded(result, records)


def lookup(
    packet: dict[str, Any], report: dict[str, Any], claim_id: str, requirement_id: str,
) -> dict[str, Any]:
    """Return one exact requirement record, or its explicit unresolved identity."""
    if type(claim_id) is not str or not claim_id.strip():
        raise ValueError("claim_id: expected nonempty string")
    if type(requirement_id) is not str or not requirement_id.strip():
        raise ValueError("requirement_id: expected nonempty string")
    return browse(
        packet,
        report,
        {"mode": "requirements", "identities": [
            {"claim_id": claim_id, "requirement_id": requirement_id},
        ]},
        limit=1,
    )
