"""Compose native claim review with explicit prerequisite closure.

This is an offline explanation of supplied review evidence and graph links. It
does not change native dispositions, authenticate producer facts, or authorize
execution or policy decisions.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
from typing import Any

from .claim_dependency_graph import analyze as analyze_graph
from .claim_review_contract import canonical_sha256
from .linked_claim_review_inputs import analyze as analyze_inputs

_SUPPORTED = "supported_for_review"


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Analyze a native claim-review packet and its explicit prerequisites."""
    linked_input_sha256 = canonical_sha256(payload)
    bound = analyze_inputs(payload)
    graph = analyze_graph({
        "claim_ids": bound["claim_ids"],
        "prerequisites": bound["prerequisites"],
    })
    native = bound["native_result"]
    native_by_id = {claim["id"]: claim for claim in native["claims"]}
    graph_by_id = {claim["claim_id"]: claim for claim in graph["claims"]}

    claims: list[dict[str, Any]] = []
    resolved_count = 0
    for claim_id in bound["claim_ids"]:
        closure_ids = graph_by_id[claim_id]["transitive_prerequisites"]
        member_ids = [claim_id, *closure_ids]
        unresolved = [
            {
                "claim_id": member_id,
                "disposition": native_by_id[member_id]["disposition"],
                "reasons": native_by_id[member_id]["reasons"],
            }
            for member_id in member_ids
            if native_by_id[member_id]["disposition"] != _SUPPORTED
        ]
        direct = graph_by_id[claim_id]["direct_prerequisites"]
        direct_unresolved = [
            member_id for member_id in direct
            if native_by_id[member_id]["disposition"] != _SUPPORTED
        ]
        unresolved_prerequisites = [
            member_id for member_id in closure_ids
            if native_by_id[member_id]["disposition"] != _SUPPORTED
        ]
        closure_state = "resolved" if not unresolved else "unresolved"
        resolved_count += closure_state == "resolved"
        claims.append({
            "claim_id": claim_id,
            "native_disposition": native_by_id[claim_id]["disposition"],
            "native_reasons": native_by_id[claim_id]["reasons"],
            "direct_prerequisite_ids": direct,
            "transitive_prerequisite_ids": closure_ids,
            "direct_unresolved_prerequisite_ids": direct_unresolved,
            "unresolved_prerequisite_ids": unresolved_prerequisites,
            "unresolved_closure_members": unresolved,
            "prerequisite_closure": closure_state,
        })

    # Inventory each native evidence identity once. Shared references remain
    # explicit and are not summed as independent support.
    references: dict[tuple[str, str], set[tuple[str, str]]] = {}
    for claim in native["claims"]:
        for requirement in claim["requirements"]:
            key = (requirement["evidence_id"], requirement["evidence_sha256"])
            references.setdefault(key, set()).add((claim["id"], requirement["id"]))
    evidence_inventory = []
    for evidence in native["evidence"]:
        key = (evidence["id"], evidence["sha256"])
        refs = sorted(references.get(key, set()))
        evidence_inventory.append({
            "evidence_id": evidence["id"],
            "sha256": evidence["sha256"],
            "hash_verified": evidence["hash_verified"],
            "verification_basis": evidence["verification_basis"],
            "referenced_by": [
                {"claim_id": claim_id, "requirement_id": requirement_id}
                for claim_id, requirement_id in refs
            ],
            "distinct_referencing_claim_count": len({claim_id for claim_id, _ in refs}),
        })

    requested = len(bound["claim_ids"])
    reviewed = native["summary"]["claim_count"]
    result = {
        "schema": "brain-claim-linked-review.v1",
        "kind": "claim_linked_review",
        "input_sha256": linked_input_sha256,
        "native_review_input_sha256": bound["input_sha256"],
        "summary": {
            "requested_claim_count": requested,
            "reviewed_claim_count": reviewed,
            "resolved_closure_count": resolved_count,
            "unresolved_closure_count": requested - resolved_count,
            "denominator_state": "known",
            "native_evidence_count": native["summary"]["evidence_count"],
            "native_requirement_count": native["summary"]["requirement_count"],
            "native_disposition_counts": {
                "supported_for_review": native["summary"]["supported_for_review_count"],
                "blocked": native["summary"]["blocked_count"],
                "unknown": native["summary"]["unknown_count"],
            },
            "shared_evidence_identity_count": sum(
                item["distinct_referencing_claim_count"] > 1
                for item in evidence_inventory
            ),
            "shared_evidence_is_counted_once": True,
        },
        "claims": claims,
        "evidence_inventory": evidence_inventory,
        "graph": graph,
        "bound_review": bound,
        "limitations": [
            "The native disposition for each individual claim is preserved exactly; prerequisite closure is a separate structural explanation.",
            "A closure is resolved only when the claim and every transitive prerequisite are supported_for_review by the supplied native review.",
            "Native unknown dispositions remain unknown; this report does not infer an abstention unless the native input explicitly records one.",
            "Shared evidence identities are inventoried once and do not imply independent support.",
            "Hashes and verification declarations describe supplied bytes and producer declarations; they do not authenticate producer facts.",
            "This offline report grants no scientific, policy, operational, promotion, or execution judgment.",
        ],
    }
    result["content_sha256"] = canonical_sha256(result)
    return result


def _fence(value: str) -> str:
    longest = run = 0
    for character in value:
        if character == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return "`" * max(3, longest + 1)


def render_markdown(result: dict[str, Any]) -> str:
    """Render deterministic Markdown with complete JSON detail safely fenced."""
    if type(result) is not dict:
        raise ValueError("result: expected object")
    summary = result.get("summary", {})
    if type(summary) is not dict:
        raise ValueError("result.summary: expected object")
    counts = (
        summary.get("requested_claim_count", "unknown"),
        summary.get("reviewed_claim_count", "unknown"),
        summary.get("resolved_closure_count", "unknown"),
        summary.get("unresolved_closure_count", "unknown"),
    )
    rendered = json.dumps(result, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False)
    fence = _fence(rendered)
    return (
        "# Linked claim review\n\n"
        f"Requested: {html.escape(str(counts[0]))}; reviewed: {html.escape(str(counts[1]))}; "
        f"resolved closure: {html.escape(str(counts[2]))}; unresolved closure: {html.escape(str(counts[3]))}.\n\n"
        "Native dispositions and the complete bound review are retained below. This is descriptive offline evidence; it does not authorize action.\n\n"
        f"{fence}json\n{rendered}\n{fence}\n"
    )


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite_json_number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite_json_number")
    return number


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Explain linked claim review from a native JSON input file.")
    parser.add_argument("input_file", help="path to a brain-claim-review-input.v1 JSON file")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        with open(args.input_file, "r", encoding="utf-8") as source:
            payload = json.load(source, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_object)
        result = analyze(payload)
        output = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n" if args.format == "json" else render_markdown(result)
    except (OSError, ValueError, TypeError, json.JSONDecodeError, RecursionError) as exc:
        sys.stderr.write(f"claim linked review: {str(exc) or 'invalid input'}\n")
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
