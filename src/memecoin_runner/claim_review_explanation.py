"""Readable, additive explanations for native claim-review results.

This module describes the supplied packet and the native review. It does not
authenticate facts, choose among conflicting values, or authorize use.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
from collections import defaultdict
from typing import Any

from .claim_review import analyze as analyze_claim_review
from .claim_review_contract import canonical_sha256

_SCHEMA = "brain-claim-review-explanation.v1"
_KIND = "claim_review_explanation"
_DISPOSITIONS = ("supported_for_review", "blocked", "unknown")


def _reason_index(review: dict[str, Any]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], dict[str, set[Any]]] = defaultdict(
        lambda: {"claims": set(), "requirements": set()}
    )
    for claim in review["claims"]:
        for reason in claim["reasons"]:
            grouped[("claim", reason)]["claims"].add(claim["id"])
        for requirement in claim["requirements"]:
            for reason in requirement["reasons"]:
                entry = grouped[("requirement", reason)]
                entry["claims"].add(claim["id"])
                entry["requirements"].add((claim["id"], requirement["id"]))

    result: list[dict[str, Any]] = []
    for scope, reason in sorted(grouped):
        entry = grouped[(scope, reason)]
        result.append({
            "scope": scope,
            "reason": reason,
            "affected_claim_count": len(entry["claims"]),
            "affected_claim_ids": sorted(entry["claims"]),
            "requirement_references": [
                {"claim_id": claim_id, "requirement_id": requirement_id}
                for claim_id, requirement_id in sorted(entry["requirements"])
            ],
        })
    return result


def _value_type(value: Any) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if type(value) is int:
        return "integer"
    if type(value) is float:
        return "number"
    return "string"


def _conflicts(review: dict[str, Any]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for claim in review["claims"]:
        value = claim["value"]
        # A canonical value digest plus the exact Python JSON scalar type keeps
        # true, 1, and 1.0 distinct even where host-language equality would not.
        key = f"{_value_type(value)}:{canonical_sha256(value)}"
        value_group = groups[(claim["subject"], claim["predicate"])].setdefault(
            key, {"type": _value_type(value), "value": value, "claim_ids": []}
        )
        value_group["claim_ids"].append(claim["id"])

    result = []
    for (subject, predicate), values in sorted(groups.items()):
        if len(values) < 2:
            continue
        value_groups = sorted(
            values.values(),
            key=lambda item: (item["type"], canonical_sha256(item["value"])),
        )
        for value_group in value_groups:
            value_group["claim_ids"].sort()
        result.append({
            "subject": subject,
            "predicate": predicate,
            "native_disposition": "blocked",
            "values": value_groups,
        })
    return result


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Return an explanation and the unmodified complete native review."""
    review = analyze_claim_review(payload)
    index = _reason_index(review)
    claims_with_reasons = {
        claim_id
        for item in index
        for claim_id in item["affected_claim_ids"]
    }
    result = {
        "schema": _SCHEMA,
        "kind": _KIND,
        "input_sha256": review["input_sha256"],
        "summary": {
            "claim_count": review["summary"]["claim_count"],
            "disposition_counts": {
                disposition: review["summary"][f"{disposition}_count"]
                for disposition in _DISPOSITIONS
            },
            "claims_with_no_reason_count": review["summary"]["claim_count"] - len(claims_with_reasons),
            "reason_groups_overlap": True,
            "reason_group_counts_are_not_claim_denominators": True,
        },
        "reason_index": index,
        "conflicts": _conflicts(review),
        "review": review,
        "limitations": [
            "Reasons describe the native review of this supplied packet; reason groups may overlap.",
            "Competing values identify supplied claims with the same exact subject and predicate; they do not establish which value is factually correct.",
            "Content hashes establish supplied logical JSON identity only and do not authenticate producer facts or their source.",
            "Verification values and cutoff or age conclusions are producer-declared; no operational approval is provided.",
        ],
        "content_sha256": "",
    }
    result["content_sha256"] = canonical_sha256(
        {key: value for key, value in result.items() if key != "content_sha256"}
    )
    return result


def _markdown(result: dict[str, Any]) -> str:
    summary = result["summary"]
    lines = [
        "# Claim review explanation",
        "",
        f"Claims: {summary['claim_count']}; supported for review: {summary['disposition_counts']['supported_for_review']}; blocked: {summary['disposition_counts']['blocked']}; unknown: {summary['disposition_counts']['unknown']}.",
        f"Claims with no listed reason: {summary['claims_with_no_reason_count']}.",
        "Reason groups overlap. Their counts are unique affected claims within each group and must not be added to derive claim or support totals.",
        "",
        "## Reasons",
        "",
    ]
    if not result["reason_index"]:
        lines.append("No claim-level or requirement-level reasons were reported.")
    for item in result["reason_index"]:
        lines.append(
            f"- `{item['scope']}` reason `{item['reason']}` affects {item['affected_claim_count']} claim(s)."
        )
        lines.append("  Claim IDs: " + (", ".join(_pre(item_id) for item_id in item["affected_claim_ids"]) or "none"))
        if item["scope"] == "requirement":
            refs = ", ".join(
                f"({_pre(ref['claim_id'])}, {_pre(ref['requirement_id'])})"
                for ref in item["requirement_references"]
            )
            lines.append("  Requirement references (claim ID, requirement ID): " + (refs or "none"))
    lines.extend(["", "## Conflicting values", ""])
    if not result["conflicts"]:
        lines.append("No conflicting subject/predicate value groups were reported.")
    for group in result["conflicts"]:
        lines.append(
            f"- Subject {_pre(group['subject'])}; predicate {_pre(group['predicate'])}; native disposition `{group['native_disposition']}`."
        )
        for value in group["values"]:
            lines.append(
                f"  - Type `{value['type']}`; value {_pre(value['value'])}; claim IDs: "
                + (", ".join(_pre(cid) for cid in value["claim_ids"]) or "none")
            )
    lines.extend(["", "## Limits", ""])
    lines.extend(f"- {limit}" for limit in result["limitations"])
    lines.extend([
        "",
        "A disposition of `unknown` is distinct from `blocked` and `supported_for_review`. This describes identity and declarations in the supplied packet; it does not authenticate facts or choose a conflicting value.",
        "",
    ])
    return "\n".join(lines)


def _pre(value: Any) -> str:
    rendered = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    markdown_entities = {
        "\\": "&#92;", "`": "&#96;", "*": "&#42;", "_": "&#95;",
        "[": "&#91;", "]": "&#93;", "#": "&#35;",
    }
    escaped = "".join(
        markdown_entities[character] if character in markdown_entities
        else html.escape(character, quote=True)
        for character in rendered
    )
    return "<code>" + escaped + "</code>"


_HELP = """Usage: python -m memecoin_runner.claim_review_explanation [--format json|markdown]

Read one brain-claim-review-input.v1 object from stdin. JSON is the default and
contains the complete native review. Markdown is a concise descriptive summary.
Neither format authenticates facts or authorizes operational use.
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
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--help", "-h", action="store_true")
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    except SystemExit as exc:
        return int(exc.code)
    if args.help:
        sys.stdout.write(_HELP)
        return 0
    try:
        payload = json.load(
            sys.stdin,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
            object_pairs_hook=_unique_object,
        )
        result = analyze(payload)
        if args.format == "markdown":
            sys.stdout.write(_markdown(result))
        else:
            sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        return 0
    except (ValueError, TypeError, json.JSONDecodeError, RecursionError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
