"""Explainable dispositions for explicitly supplied claim and evidence packets.

This module reviews the producer declarations in a sealed packet. It does not
authenticate producer facts or authorize operational use.
"""

from __future__ import annotations

import json
import math
import sys
from typing import Any

from .claim_review_contract import canonical_sha256, prepare

_LIMITATIONS = [
    "Content hashes establish supplied logical JSON identity only; they do not verify producer facts or authenticate their source.",
    "Verification values are producer-declared. Any verified_from_supplied_bytes declaration is labelled producer_declared_verification.",
    "Historical cutoff and age conclusions rely on supplied as_of_ns declarations and the supplied cutoff_ns.",
    "This review provides no operational approval, training, scoring, or threshold search.",
]
_REASON_ORDER = (
    "evidence_missing",
    "evidence_hash_mismatch",
    "evidence_schema_mismatch",
    "evidence_kind_mismatch",
    "parameters_incompatible",
    "input_pin_missing",
    "input_pin_mismatch",
    "availability_unknown",
    "evidence_after_cutoff",
    "evidence_stale",
    "assertion_missing",
    "assertion_unknown",
    "assertion_unverified",
    "assertion_contradicted",
    "assertion_unsupported",
)
_BLOCKED_REASONS = frozenset(
    {
        "evidence_hash_mismatch",
        "evidence_schema_mismatch",
        "evidence_kind_mismatch",
        "parameters_incompatible",
        "input_pin_missing",
        "input_pin_mismatch",
        "evidence_after_cutoff",
        "evidence_stale",
        "assertion_contradicted",
        "assertion_unsupported",
    }
)


def _requirement_disposition(reasons: list[str]) -> str:
    if any(reason in _BLOCKED_REASONS for reason in reasons):
        return "blocked"
    if reasons:
        return "unknown"
    return "supported_for_review"


def _typed_json_equal(actual: Any, expected: Any) -> bool:
    """Compare plain JSON recursively without Python's bool/int coercive equality."""
    if type(actual) is not type(expected):
        return False
    if type(actual) is dict:
        return (
            actual.keys() == expected.keys()
            and all(_typed_json_equal(actual[key], expected[key]) for key in actual)
        )
    if type(actual) is list:
        return len(actual) == len(expected) and all(
            _typed_json_equal(left, right) for left, right in zip(actual, expected)
        )
    return actual == expected


def _requirements(claim: dict[str, Any], evidence_by_id: dict[str, dict[str, Any]], cutoff: int) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for definition in sorted(claim["requirements"], key=lambda item: item["id"]):
        reasons: set[str] = set()
        packet = evidence_by_id.get(definition["evidence_id"])
        if packet is None:
            reasons.add("evidence_missing")
        else:
            content = packet["content"]
            # Never use a packet whose declared content digest does not match
            # its supplied content to establish support metadata.
            intact = packet["computed_sha256"] == packet["sha256"]
            if not intact or definition["evidence_sha256"] != packet["sha256"]:
                reasons.add("evidence_hash_mismatch")
            if intact:
                if definition["evidence_schema"] != content["schema"]:
                    reasons.add("evidence_schema_mismatch")
                if definition["evidence_kind"] != content["kind"]:
                    reasons.add("evidence_kind_mismatch")
                params = content["parameters"]
                for key, expected in definition["expected_parameters"].items():
                    actual = params.get(key, _MISSING)
                    if actual is _MISSING or not _typed_json_equal(actual, expected):
                        reasons.add("parameters_incompatible")

                pins = {pin["id"]: pin["sha256"] for pin in content["input_pins"]}
                for required in definition["required_input_pins"]:
                    actual_hash = pins.get(required["id"])
                    if actual_hash is None:
                        reasons.add("input_pin_missing")
                    elif actual_hash != required["sha256"]:
                        reasons.add("input_pin_mismatch")

                if definition["max_age_ns"] is not None:
                    as_of = params.get("as_of_ns")
                    if type(as_of) is not int or as_of < 0:
                        reasons.add("availability_unknown")
                    elif as_of > cutoff:
                        reasons.add("evidence_after_cutoff")
                    elif cutoff - as_of > definition["max_age_ns"]:
                        reasons.add("evidence_stale")

                assertion = next(
                    (item for item in content["assertions"] if item["key"] == definition["assertion"]),
                    None,
                )
                if assertion is None:
                    reasons.add("assertion_missing")
                else:
                    status = assertion["status"]
                    verification = assertion["verification"]
                    if status == "unknown":
                        reasons.add("assertion_unknown")
                    if verification != "verified_from_supplied_bytes":
                        reasons.add("assertion_unverified")
                    if status == "contradicted":
                        reasons.add("assertion_contradicted")
                    if status == "unsupported":
                        reasons.add("assertion_unsupported")

        ordered_reasons = [reason for reason in _REASON_ORDER if reason in reasons]
        output.append(
            {
                **definition,
                "disposition": _requirement_disposition(ordered_reasons),
                "reasons": ordered_reasons,
                "evidence_id": definition["evidence_id"],
                "evidence_sha256": definition["evidence_sha256"],
            }
        )
    return output


_MISSING = object()


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Return deterministic claim dispositions for a detached validated packet."""
    supplied = prepare(payload)
    input_sha256 = canonical_sha256(payload)
    cutoff = supplied["parameters"]["cutoff_ns"]

    evidence: list[dict[str, Any]] = []
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for item in sorted(supplied["evidence"], key=lambda row: row["id"]):
        computed = canonical_sha256(item["content"])
        detail = {
            "id": item["id"],
            "sha256": item["sha256"],
            "computed_sha256": computed,
            "hash_verified": computed == item["sha256"],
            "content": item["content"],
            "verification_basis": "producer_declared_verification",
        }
        evidence.append(detail)
        evidence_by_id[item["id"]] = detail

    claims: list[dict[str, Any]] = []
    conflict_groups: dict[tuple[str, str], set[tuple[type, str]]] = {}
    for claim in supplied["claims"]:
        conflict_groups.setdefault((claim["subject"], claim["predicate"]), set()).add(
            (type(claim["value"]), canonical_sha256(claim["value"]))
        )
    conflicting = {
        pair
        for pair, values in conflict_groups.items()
        if len(values) > 1
    }

    for claim in sorted(supplied["claims"], key=lambda row: row["id"]):
        requirements = _requirements(claim, evidence_by_id, cutoff)
        reasons: list[str] = []
        if not requirements:
            reasons.append("requirements_empty")
        if (claim["subject"], claim["predicate"]) in conflicting:
            reasons.append("conflicting_claims")
        if "conflicting_claims" in reasons or any(item["disposition"] == "blocked" for item in requirements):
            disposition = "blocked"
        elif not requirements or any(item["disposition"] == "unknown" for item in requirements):
            disposition = "unknown"
        else:
            disposition = "supported_for_review"
        claims.append({**claim, "disposition": disposition, "reasons": reasons, "requirements": requirements})

    summary = {
        "evidence_count": len(evidence),
        "claim_count": len(claims),
        "requirement_count": sum(len(claim["requirements"]) for claim in claims),
        "supported_for_review_count": sum(item["disposition"] == "supported_for_review" for item in claims),
        "blocked_count": sum(item["disposition"] == "blocked" for item in claims),
        "unknown_count": sum(item["disposition"] == "unknown" for item in claims),
    }
    result: dict[str, Any] = {
        "schema": "brain-claim-review.v1",
        "kind": "claim_review",
        "parameters": supplied["parameters"],
        "input_sha256": input_sha256,
        "evidence": evidence,
        "claims": claims,
        "summary": summary,
        "limitations": list(_LIMITATIONS),
    }
    result["content_sha256"] = canonical_sha256(result)
    return result


_HELP = """Usage: python -m memecoin_runner.claim_review [--help]

Read one brain-claim-review-input.v1 JSON object from stdin and write one
brain-claim-review.v1 result to stdout. Input is validated against the exact
sealed packet contract. This is offline descriptive review only; content
hashes identify supplied JSON and do not verify producer facts or authorize
operational use.
"""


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


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args in ([], ["--help"], ["-h"]):
        if args:
            sys.stdout.write(_HELP)
            return 0
    else:
        print(f"error: unrecognized arguments: {' '.join(args)}", file=sys.stderr)
        return 2
    try:
        payload = json.load(
            sys.stdin,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_object,
        )
        result = analyze(payload)
        json.dump(result, sys.stdout, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        sys.stdout.write("\n")
        return 0
    except (ValueError, TypeError, json.JSONDecodeError, ImportError, RecursionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
