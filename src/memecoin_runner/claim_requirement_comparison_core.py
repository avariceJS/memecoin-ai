"""Pure comparison of two explicit claim requirement sets.

Both sides are reviewed by the native claim-review implementation against the
same supplied evidence and claim identities. The comparison describes those
reviews; it does not select a preferred set or authorize use.
"""

from __future__ import annotations

import json
from typing import Any

from . import claim_review
from .claim_review_contract import canonical_sha256

_INPUT_KEYS = {"schema", "parameters", "evidence", "claims", "requirement_sets"}
_CLAIM_KEYS = {"id", "subject", "predicate", "value"}
_SET_KEYS = {"id", "requirements_by_claim"}
_LIMITATIONS = [
    "Content hashes establish supplied logical JSON identity only; they do not verify producer facts or authenticate their source.",
    "Differences describe the two supplied reviews and do not establish causal sufficiency or counterfactual necessity when multiple requirements change.",
    "Unknown and blocked dispositions indicate no support from this review; they are not operational recommendations.",
    "This comparison provides no operational approval, policy selection, training, scoring, optimization, or threshold search.",
]


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{where}: expected object")
    if set(value) != keys:
        raise ValueError(f"{where}: invalid fields")
    return value


def _identifier(value: Any, where: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{where}: expected nonempty string")


def _detached(value: Any) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError, UnicodeEncodeError, RecursionError):
        raise ValueError("input: expected bounded plain JSON") from None


def _review_input(parameters: dict[str, Any], evidence: list[Any], claims: list[dict[str, Any]], requirements: dict[str, list[Any]]) -> dict[str, Any]:
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": parameters,
        "evidence": evidence,
        "claims": [
            {**claim, "requirements": requirements[claim["id"]]}
            for claim in claims
        ],
    }


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Compare exactly two named requirement maps using complete native reviews."""
    # The canonical encoder enforces bounded, finite, plain JSON and provides
    # the identity of the complete caller-supplied comparison envelope.
    input_sha256 = canonical_sha256(payload)
    _object(payload, _INPUT_KEYS, "input")
    if type(payload["schema"]) is not str or payload["schema"] != "brain-claim-requirement-comparison-input.v1":
        raise ValueError("input.schema: unsupported schema")

    claims_value = payload["claims"]
    if type(claims_value) is not list or len(claims_value) > 1000:
        raise ValueError("claims: expected array within limit")
    claims: list[dict[str, Any]] = []
    claim_ids: set[str] = set()
    for index, raw in enumerate(claims_value):
        claim = _object(raw, _CLAIM_KEYS, f"claims[{index}]")
        _identifier(claim["id"], f"claims[{index}].id")
        if claim["id"] in claim_ids:
            raise ValueError(f"claims[{index}].id: duplicate ID")
        claim_ids.add(claim["id"])
        _identifier(claim["subject"], f"claims[{index}].subject")
        _identifier(claim["predicate"], f"claims[{index}].predicate")
        if claim["value"] is not None and type(claim["value"]) not in (str, bool, int, float):
            raise ValueError(f"claims[{index}].value: expected JSON scalar")
        claims.append(claim)

    sets_value = payload["requirement_sets"]
    if type(sets_value) is not list or len(sets_value) != 2:
        raise ValueError("requirement_sets: expected exactly two sets")
    sets: list[dict[str, Any]] = []
    set_ids: set[str] = set()
    for index, raw in enumerate(sets_value):
        item = _object(raw, _SET_KEYS, f"requirement_sets[{index}]")
        _identifier(item["id"], f"requirement_sets[{index}].id")
        if item["id"] in set_ids:
            raise ValueError(f"requirement_sets[{index}].id: duplicate ID")
        set_ids.add(item["id"])
        mapping = item["requirements_by_claim"]
        if type(mapping) is not dict or set(mapping) != claim_ids:
            raise ValueError(f"requirement_sets[{index}].requirements_by_claim: claim IDs must match exactly")
        for claim_id, requirement_list in mapping.items():
            if type(requirement_list) is not list:
                raise ValueError(f"requirement_sets[{index}].requirements_by_claim[{claim_id!r}]: expected array")
        sets.append({"id": item["id"], "requirements_by_claim": mapping})

    # Native prepare validates parameters, evidence, requirements, pins, bounds,
    # and all nested shapes. It is intentionally the authority for both sides.
    reviews: dict[str, dict[str, Any]] = {}
    prepared_inputs: dict[str, dict[str, Any]] = {}
    for side, requirement_set in zip(("left", "right"), sets):
        review_input = _review_input(
            payload["parameters"], payload["evidence"], claims,
            requirement_set["requirements_by_claim"],
        )
        # Prepare explicitly before review, so the complete generated input is
        # validated using the same native contract, then analyze it unchanged.
        from .claim_review_contract import prepare
        prepared_inputs[side] = prepare(review_input)
        reviews[side] = claim_review.analyze(prepared_inputs[side])

    review_claims = {
        side: {claim["id"]: claim for claim in review["claims"]}
        for side, review in reviews.items()
    }
    transitions: list[dict[str, Any]] = []
    matrix: dict[str, dict[str, int]] = {}
    for claim_id in sorted(claim_ids):
        left = review_claims["left"][claim_id]
        right = review_claims["right"][claim_id]
        left_defs = {req["id"]: req for req in sets[0]["requirements_by_claim"][claim_id]}
        right_defs = {req["id"]: req for req in sets[1]["requirements_by_claim"][claim_id]}
        left_results = {req["id"]: req for req in left["requirements"]}
        right_results = {req["id"]: req for req in right["requirements"]}
        requirement_transitions = []
        for requirement_id in sorted(set(left_defs) | set(right_defs)):
            left_result = left_results.get(requirement_id)
            right_result = right_results.get(requirement_id)
            left_reasons = set(left_result["reasons"] if left_result else [])
            right_reasons = set(right_result["reasons"] if right_result else [])
            left_definition = left_defs.get(requirement_id)
            right_definition = right_defs.get(requirement_id)
            requirement_transitions.append({
                "id": requirement_id,
                "present_left": left_definition is not None,
                "present_right": right_definition is not None,
                "left": _detached(left_result) if left_result is not None else None,
                "right": _detached(right_result) if right_result is not None else None,
                "definition_changed": (
                    left_definition is not None and right_definition is not None
                    and canonical_sha256(left_definition) != canonical_sha256(right_definition)
                ),
                "reasons_added": sorted(right_reasons - left_reasons),
                "reasons_removed": sorted(left_reasons - right_reasons),
                "disposition_changed": (
                    left_result is not None and right_result is not None
                    and left_result["disposition"] != right_result["disposition"]
                ),
            })
        changed = left["disposition"] != right["disposition"] or left["reasons"] != right["reasons"] or any(
            item["present_left"] != item["present_right"] or item["definition_changed"]
            or item["reasons_added"] or item["reasons_removed"] or item["disposition_changed"]
            for item in requirement_transitions
        )
        transitions.append({
            "claim_id": claim_id,
            "left_disposition": left["disposition"],
            "right_disposition": right["disposition"],
            "left_reasons": list(left["reasons"]),
            "right_reasons": list(right["reasons"]),
            "changed": changed,
            "requirement_transitions": requirement_transitions,
        })
        key = f"{left['disposition']}->{right['disposition']}"
        matrix[key] = matrix.get(key, 0) + 1

    summary = {
        "claim_denominator": len(claim_ids),
        # Keep the native claim-review spelling available to existing report
        # consumers while making the comparison denominator explicit.
        "claim_count": len(claim_ids),
        "claim_transition_matrix": {key: matrix[key] for key in sorted(matrix)},
        "requirement_union_count": sum(len(item["requirement_transitions"]) for item in transitions),
        "left_requirement_count": sum(len(reqs) for reqs in sets[0]["requirements_by_claim"].values()),
        "right_requirement_count": sum(len(reqs) for reqs in sets[1]["requirements_by_claim"].values()),
        "changed_claim_count": sum(item["changed"] for item in transitions),
    }
    result: dict[str, Any] = {
        "schema": "brain-claim-requirement-comparison.v1",
        "kind": "claim_requirement_comparison",
        "parameters": _detached(payload["parameters"]),
        "input_sha256": input_sha256,
        "requirement_sets": [
            {
                "id": item["id"],
                "requirements_by_claim": _detached(item["requirements_by_claim"]),
                "review_input_sha256": reviews[side]["input_sha256"],
            }
            for side, item in zip(("left", "right"), sets)
        ],
        "reviews": {side: _detached(review) for side, review in reviews.items()},
        "transitions": transitions,
        "summary": summary,
        "limitations": list(_LIMITATIONS),
    }
    result["content_sha256"] = canonical_sha256(result)
    return _detached(result)
