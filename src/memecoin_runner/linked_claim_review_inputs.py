"""Bind exact claim identities and prerequisite declarations to native review.

This module runs the existing sealed-packet analyzer on a detached copy. It
does not interpret prerequisite closure or authenticate producer declarations.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .claim_review_contract import canonical_sha256, prepare
from .claim_review_explanation import analyze as explain_claim_review

_INPUT_KEYS = {"review_input", "prerequisites"}


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise ValueError(f"{where}: expected object")
    if set(value) != keys:
        raise ValueError(f"{where}: expected exact fields")
    return value


def _id(value: Any, where: str) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{where}: expected nonempty string")


def _prerequisites(value: Any, claim_ids: list[str]) -> list[dict[str, Any]]:
    if type(value) is not list:
        raise ValueError("prerequisites: expected array")
    allowed = set(claim_ids)
    seen_claims: set[str] = set()
    result: list[dict[str, Any]] = []
    for index, row in enumerate(value):
        where = f"prerequisites[{index}]"
        _object(row, {"claim_id", "requires"}, where)
        claim_id = row["claim_id"]
        _id(claim_id, f"{where}.claim_id")
        if claim_id not in allowed:
            raise ValueError(f"{where}.claim_id: unknown claim ID")
        if claim_id in seen_claims:
            raise ValueError(f"{where}.claim_id: duplicate claim ID")
        seen_claims.add(claim_id)

        requires = row["requires"]
        if type(requires) is not list:
            raise ValueError(f"{where}.requires: expected array")
        seen_requires: set[str] = set()
        detached_requires: list[str] = []
        for edge_index, required_id in enumerate(requires):
            edge_where = f"{where}.requires[{edge_index}]"
            _id(required_id, edge_where)
            if required_id not in allowed:
                raise ValueError(f"{edge_where}: unknown claim ID")
            if required_id in seen_requires:
                raise ValueError(f"{edge_where}: duplicate prerequisite ID")
            seen_requires.add(required_id)
            detached_requires.append(required_id)
        result.append({"claim_id": claim_id, "requires": detached_requires})
    return result


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Analyze native review input and bind prerequisite rows to exact claim IDs.

    ``review_input`` is the existing ``brain-claim-review-input.v1`` packet.
    The returned native result and explanation are produced by existing review
    components; declared evidence verification remains producer-declared.
    """
    _object(payload, _INPUT_KEYS, "input")
    review_input = payload["review_input"]
    # Validate before hashing or invoking any analyzer, and keep all work on
    # detached values so neither analyzer nor a caller can mutate source input.
    native_input = prepare(review_input)
    original_input = deepcopy(review_input)
    claim_ids = [claim["id"] for claim in native_input["claims"]]
    prerequisites = _prerequisites(payload["prerequisites"], claim_ids)

    explanation = explain_claim_review(native_input)
    native_result = explanation["review"]
    reviewed_ids = [claim["id"] for claim in native_result["claims"]]
    if len(reviewed_ids) != len(claim_ids) or set(reviewed_ids) != set(claim_ids):
        raise ValueError("native review: claim identity mapping mismatch")

    result = {
        "schema": "brain-linked-claim-review-inputs.v1",
        "kind": "linked_claim_review_inputs",
        "review_input": original_input,
        "input_sha256": canonical_sha256(original_input),
        "claim_ids": claim_ids,
        "prerequisites": prerequisites,
        "native_result": native_result,
        "explanation": explanation,
        "limitations": [
            "Claim IDs and prerequisite declarations are bound to this supplied packet; prerequisite closure is not evaluated here.",
            "Evidence identity is the supplied logical JSON identity; hashes and verification declarations do not authenticate producer facts.",
            "Native dispositions and reasons describe only the existing offline claim review.",
        ],
    }
    result["content_sha256"] = canonical_sha256(result)
    return result
