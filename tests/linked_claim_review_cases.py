"""Synthetic linked-claim packets and independently stated closure examples.

These fixtures target the accepted native ``claim_review`` packet contract.
The ``linked_expectations`` values are case-specific, hand-derived examples;
they are deliberately not calculated by a graph traversal helper here.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from memecoin_runner.claim_review_contract import canonical_sha256, prepare


def _content(*, status: str = "supported", verification: str = "verified_from_supplied_bytes", native: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "schema": "linked-claim-synthetic-evidence.v1",
        "kind": "source_snapshot",
        "parameters": {"as_of_ns": 90, "window": "daily"},
        "input_pins": [{"id": "fixture-source", "sha256": "a" * 64}],
        "assertions": [{"key": "condition", "status": status, "verification": verification}],
        "support": {"denominator": 0, "known": 0},
        "limitations": ["Synthetic producer declaration; no source facts are represented."],
        "native": {"fixture": True} if native is None else native,
    }


def _sealed_evidence(evidence_id: str, *, status: str = "supported", verification: str = "verified_from_supplied_bytes", availability_known: bool = True) -> dict[str, Any]:
    content = _content(status=status, verification=verification, native={"evidence_id": evidence_id})
    if not availability_known:
        content["parameters"].pop("as_of_ns")
    return {"id": evidence_id, "sha256": canonical_sha256(content), "content": content}


def _requirement(requirement_id: str, evidence: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": requirement_id,
        "evidence_id": evidence["id"],
        "evidence_sha256": evidence["sha256"],
        "evidence_schema": "linked-claim-synthetic-evidence.v1",
        "evidence_kind": "source_snapshot",
        "assertion": "condition",
        "expected_parameters": {"window": "daily"},
        "required_input_pins": [{"id": "fixture-source", "sha256": "a" * 64}],
        "max_age_ns": 20,
    }


def _claim(claim_id: str, *, evidence: dict[str, Any] | None, value: Any = "present", empty: bool = False) -> dict[str, Any]:
    requirements = [] if empty else [_requirement(f"req-{claim_id}", evidence)]  # type: ignore[arg-type]
    return {"id": claim_id, "subject": f"subject-{claim_id}", "predicate": "condition", "value": value, "requirements": requirements}


def _payload(claims: list[dict[str, Any]], evidence: list[dict[str, Any]], *, cutoff_ns: int = 100) -> dict[str, Any]:
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "independent linked-claim test", "profile": "synthetic", "cutoff_ns": cutoff_ns},
        "evidence": evidence,
        "claims": claims,
    }


def linked_claim_case(name: str) -> dict[str, Any]:
    """Return one deterministic input, edges, and manually enumerated outcomes."""
    if name == "unsupported_prerequisite":
        good = _sealed_evidence("ev-target")
        bad = _sealed_evidence("ev-prerequisite", status="unsupported")
        return {
            "name": name,
            "review_input": _payload([_claim("target", evidence=good), _claim("prerequisite", evidence=bad)], [good, bad]),
            "prerequisites": [{"claim_id": "target", "requires": ["prerequisite"]}],
            "linked_expectations": {
                "target": {"individually": "supported_for_review", "closure": "unresolved", "missing_or_unresolved": ["prerequisite"]},
                "prerequisite": {"individually": "blocked", "closure": "unresolved", "missing_or_unresolved": []},
            },
        }
    if name == "missing_prerequisite_id":
        evidence = _sealed_evidence("ev-existing")
        return {
            "name": name,
            "review_input": _payload([_claim("target", evidence=evidence)], [evidence]),
            "prerequisites": [{"claim_id": "target", "requires": ["not-in-packet"]}],
            "structural_expectation": "prerequisite ID is absent from native claim identities; future graph consumer should reject it",
            "linked_expectations": {"target": {"individually": "supported_for_review", "closure": "unresolved", "missing_or_unresolved": ["not-in-packet"]}},
        }
    if name == "diamond_shared_dependency":
        evidence = [_sealed_evidence(f"ev-{claim_id}") for claim_id in ("root", "left", "right", "top")]
        by_id = {item["id"].removeprefix("ev-"): item for item in evidence}
        return {
            "name": name,
            "review_input": _payload([_claim(key, evidence=by_id[key]) for key in ("top", "right", "root", "left")], evidence),
            "prerequisites": [
                {"claim_id": "top", "requires": ["left", "right"]},
                {"claim_id": "left", "requires": ["root"]},
                {"claim_id": "right", "requires": ["root"]},
            ],
            "linked_expectations": {
                "top": {"individually": "supported_for_review", "closure": "resolved", "prerequisite_ids": ["left", "right", "root"]},
                "left": {"individually": "supported_for_review", "closure": "resolved", "prerequisite_ids": ["root"]},
                "right": {"individually": "supported_for_review", "closure": "resolved", "prerequisite_ids": ["root"]},
                "root": {"individually": "supported_for_review", "closure": "resolved", "prerequisite_ids": []},
            },
        }
    if name == "conflicting_native_claims":
        evidence = _sealed_evidence("ev-conflict")
        first = _claim("conflict-a", evidence=evidence, value=True)
        second = _claim("conflict-b", evidence=evidence, value=1)
        second["subject"] = first["subject"]
        second["predicate"] = first["predicate"]
        return {
            "name": name,
            "review_input": _payload([first, second], [evidence]),
            "prerequisites": [],
            "linked_expectations": {
                "conflict-a": {"individually": "blocked", "closure": "unresolved", "reasons": ["conflicting_claims"]},
                "conflict-b": {"individually": "blocked", "closure": "unresolved", "reasons": ["conflicting_claims"]},
            },
        }
    if name == "conflicting_native_evidence":
        evidence = _sealed_evidence("ev-shared")
        incompatible = _claim("uses-alternate-seal", evidence=evidence)
        incompatible["requirements"][0]["evidence_sha256"] = "b" * 64
        return {
            "name": name,
            "review_input": _payload([_claim("uses-sealed-digest", evidence=evidence), incompatible], [evidence]),
            "prerequisites": [],
            "linked_expectations": {
                "uses-sealed-digest": {"individually": "supported_for_review", "closure": "resolved"},
                "uses-alternate-seal": {"individually": "blocked", "closure": "unresolved", "reasons": ["evidence_hash_mismatch"]},
            },
            "evidence_identity_expectation": "one packet ID is referenced with the actual content digest and a conflicting declared digest",
        }
    if name == "unknown_and_empty_denominators":
        uncertain = _sealed_evidence("ev-unknown", status="unknown", verification="declared", availability_known=False)
        return {
            "name": name,
            "review_input": _payload([_claim("unknown", evidence=uncertain), _claim("empty", evidence=None, empty=True)], [uncertain]),
            "prerequisites": [],
            "linked_expectations": {
                "unknown": {"individually": "unknown", "closure": "unresolved", "reasons": ["availability_unknown", "assertion_unknown", "assertion_unverified"]},
                "empty": {"individually": "unknown", "closure": "unresolved", "reasons": ["requirements_empty"]},
            },
            "denominator_expectation": {"claims": 2, "requirements": 1, "evidence": 1, "zero_requirement_claims": ["empty"]},
        }
    if name == "tampered_exact_byte_binding":
        evidence = _sealed_evidence("ev-tamper")
        tampered = deepcopy(evidence)
        tampered["content"]["native"]["evidence_id"] = "changed-after-seal"
        return {
            "name": name,
            "review_input": _payload([_claim("tampered", evidence=evidence)], [tampered]),
            "prerequisites": [],
            "linked_expectations": {"tampered": {"individually": "blocked", "closure": "unresolved", "reasons": ["evidence_hash_mismatch"]}},
            "binding_expectation": "requirement and evidence retain the original sealed digest; changed content bytes fail native hash verification",
        }
    raise ValueError(f"unknown linked-claim case: {name}")


CASE_NAMES = (
    "unsupported_prerequisite",
    "missing_prerequisite_id",
    "diamond_shared_dependency",
    "conflicting_native_claims",
    "conflicting_native_evidence",
    "unknown_and_empty_denominators",
    "tampered_exact_byte_binding",
)


def persist_and_read_case(case: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Write real content-addressed evidence files, reopen them, then validate input.

    Only evidence files are persisted independently. The complete native input
    is also round-tripped as JSON so consumers can use it as a task-local artifact.
    """
    directory.mkdir(parents=True, exist_ok=True)
    payload = deepcopy(case["review_input"])
    for packet in payload["evidence"]:
        path = directory / f"{packet['id']}.json"
        path.write_text(json.dumps(packet, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        packet.clear()
        packet.update(json.loads(path.read_text(encoding="utf-8")))
    input_path = directory / "claim-review-input.json"
    input_path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    reopened = json.loads(input_path.read_text(encoding="utf-8"))
    return prepare(reopened)
