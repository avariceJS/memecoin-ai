"""Hand-derived, sealed synthetic packets for claim-review navigation oracles.

These expectations describe the accepted native analyzer's contract. They are
written independently of any future navigation implementation: no expected
reason, disposition, or denominator is obtained by inspecting analyzer output.
All evidence and claims are synthetic declarations, not authenticated facts.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from memecoin_runner.claim_review_contract import canonical_sha256


def _content(
    *,
    status: str = "supported",
    verification: str = "verified_from_supplied_bytes",
    as_of_ns: int | None = 90,
    window: Any = "daily",
    pin_sha256: str = "a" * 64,
) -> dict[str, Any]:
    parameters: dict[str, Any] = {"window": window}
    if as_of_ns is not None:
        parameters["as_of_ns"] = as_of_ns
    return {
        "schema": "synthetic-source.v1",
        "kind": "source_snapshot",
        "parameters": parameters,
        "input_pins": [{"id": "source-a", "sha256": pin_sha256}],
        "assertions": [{"key": "complete", "status": status, "verification": verification}],
        "support": {"producer_denominator": 7, "producer_known_count": 5},
        "limitations": ["Synthetic producer declaration; not authenticated."],
        "native": {"producer_output": {"kept": True}},
    }


def _evidence(evidence_id: str, content: dict[str, Any] | None = None) -> dict[str, Any]:
    sealed_content = _content() if content is None else content
    return {"id": evidence_id, "sha256": canonical_sha256(sealed_content), "content": sealed_content}


def _requirement(
    evidence_id: str,
    evidence_sha256: str,
    *,
    requirement_id: str = "r1",
    expected_parameters: dict[str, Any] | None = None,
    required_input_pins: list[dict[str, str]] | None = None,
    max_age_ns: int | None = 20,
) -> dict[str, Any]:
    return {
        "id": requirement_id,
        "evidence_id": evidence_id,
        "evidence_sha256": evidence_sha256,
        "evidence_schema": "synthetic-source.v1",
        "evidence_kind": "source_snapshot",
        "assertion": "complete",
        "expected_parameters": {"window": "daily"} if expected_parameters is None else expected_parameters,
        "required_input_pins": (
            [{"id": "source-a", "sha256": "a" * 64}]
            if required_input_pins is None
            else required_input_pins
        ),
        "max_age_ns": max_age_ns,
    }


def _claim(
    claim_id: str,
    requirement: dict[str, Any] | None,
    *,
    value: Any = True,
    subject: str | None = None,
    predicate: str = "complete",
) -> dict[str, Any]:
    return {
        "id": claim_id,
        "subject": subject or f"dataset-{claim_id}",
        "predicate": predicate,
        "value": value,
        "requirements": [] if requirement is None else [requirement],
    }


def _packet(evidence: list[dict[str, Any]], claims: list[dict[str, Any]], *, cutoff_ns: int = 100) -> dict[str, Any]:
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "synthetic policy review", "profile": "offline fixture", "cutoff_ns": cutoff_ns},
        "evidence": evidence,
        "claims": claims,
    }


def _case(
    packet: dict[str, Any],
    *,
    summary: dict[str, int],
    claims: list[dict[str, Any]],
) -> dict[str, Any]:
    return {"packet": packet, "expected_summary": summary, "expected_claims": claims}


def _expected_claim(
    claim_id: str,
    disposition: str,
    claim_reasons: list[str],
    requirements: list[tuple[str, str, list[str]]],
) -> dict[str, Any]:
    return {
        "id": claim_id,
        "disposition": disposition,
        "reasons": claim_reasons,
        "requirements": [
            {"id": requirement_id, "disposition": requirement_disposition, "reasons": reasons}
            for requirement_id, requirement_disposition, reasons in requirements
        ],
    }


def _base_summary(*, evidence: int = 1, claims: int = 1, requirements: int = 1,
                  supported: int = 0, blocked: int = 0, unknown: int = 0) -> dict[str, int]:
    return {
        "evidence_count": evidence,
        "claim_count": claims,
        "requirement_count": requirements,
        "supported_for_review_count": supported,
        "blocked_count": blocked,
        "unknown_count": unknown,
    }


def hand_derived_cases() -> dict[str, dict[str, Any]]:
    """Return named packets and literal native-output oracles."""
    contradiction = _evidence("e1", _content(status="contradicted"))
    unknown_unverified = _evidence("e1", _content(status="unknown", verification="declared"))
    stale = _evidence("e1", _content(as_of_ns=70))
    after_cutoff = _evidence("e1", _content(as_of_ns=101))
    good = _evidence("e1")
    param_pin_bad = _requirement(
        "e1", good["sha256"], expected_parameters={"window": "hourly"},
        required_input_pins=[{"id": "source-a", "sha256": "b" * 64}],
    )
    missing_requirement = _requirement("absent-evidence", "d" * 64)

    conflict_evidence = _evidence("e1")
    conflict_req_a = _requirement("e1", conflict_evidence["sha256"])
    conflict_req_b = _requirement("e1", conflict_evidence["sha256"])

    typed_evidence_a = _evidence("e-a")
    typed_evidence_z = _evidence("e-z")
    # Deliberately reversed source order. IDs remain stable and the two scalar
    # values are distinct JSON types despite Python's False == 0 behavior.
    typed_packet = _packet(
        [typed_evidence_z, typed_evidence_a],
        [
            _claim("c-z", _requirement("e-z", typed_evidence_z["sha256"], requirement_id="r-local"),
                   value=0, subject="typed-subject"),
            _claim("c-a", _requirement("e-a", typed_evidence_a["sha256"], requirement_id="r-local"),
                   value=False, subject="typed-subject"),
        ],
    )

    return {
        "contradiction": _case(
            _packet([contradiction], [_claim("c1", _requirement("e1", contradiction["sha256"]))]),
            summary=_base_summary(blocked=1),
            claims=[_expected_claim("c1", "blocked", [], [("r1", "blocked", ["assertion_contradicted"])])],
        ),
        "unknown_and_unverified": _case(
            _packet([unknown_unverified], [_claim("c1", _requirement("e1", unknown_unverified["sha256"]))]),
            summary=_base_summary(unknown=1),
            claims=[_expected_claim("c1", "unknown", [], [
                ("r1", "unknown", ["assertion_unknown", "assertion_unverified"])
            ])],
        ),
        "stale": _case(
            _packet([stale], [_claim("c1", _requirement("e1", stale["sha256"]))]),
            summary=_base_summary(blocked=1),
            claims=[_expected_claim("c1", "blocked", [], [("r1", "blocked", ["evidence_stale"])])],
        ),
        "after_cutoff": _case(
            _packet([after_cutoff], [_claim("c1", _requirement("e1", after_cutoff["sha256"]))]),
            summary=_base_summary(blocked=1),
            claims=[_expected_claim("c1", "blocked", [], [("r1", "blocked", ["evidence_after_cutoff"])])],
        ),
        "missing_evidence": _case(
            _packet([], [_claim("c1", missing_requirement)]),
            summary=_base_summary(evidence=0, unknown=1),
            claims=[_expected_claim("c1", "unknown", [], [("r1", "unknown", ["evidence_missing"])])],
        ),
        "parameter_and_pin_mismatch": _case(
            _packet([good], [_claim("c1", param_pin_bad)]),
            summary=_base_summary(blocked=1),
            claims=[_expected_claim("c1", "blocked", [], [(
                "r1", "blocked", ["parameters_incompatible", "input_pin_mismatch"]
            )])],
        ),
        "conflict_with_supported_requirements": _case(
            _packet(
                [conflict_evidence],
                [
                    _claim("c1", conflict_req_a, value=True, subject="same-subject"),
                    _claim("c2", conflict_req_b, value=False, subject="same-subject"),
                ],
            ),
            summary=_base_summary(claims=2, requirements=2, blocked=2),
            claims=[
                _expected_claim("c1", "blocked", ["conflicting_claims"], [("r1", "supported_for_review", [])]),
                _expected_claim("c2", "blocked", ["conflicting_claims"], [("r1", "supported_for_review", [])]),
            ],
        ),
        "empty_requirements": _case(
            _packet([good], [_claim("c1", None)]),
            summary=_base_summary(requirements=0, unknown=1),
            claims=[_expected_claim("c1", "unknown", ["requirements_empty"], [])],
        ),
        "empty_packet": _case(
            _packet([], []),
            summary=_base_summary(evidence=0, claims=0, requirements=0),
            claims=[],
        ),
        "local_requirement_ids_and_typed_values_reordered": _case(
            typed_packet,
            summary=_base_summary(evidence=2, claims=2, requirements=2, blocked=2),
            claims=[
                _expected_claim("c-a", "blocked", ["conflicting_claims"], [("r-local", "supported_for_review", [])]),
                _expected_claim("c-z", "blocked", ["conflicting_claims"], [("r-local", "supported_for_review", [])]),
            ],
        ),
    }


def reversed_typed_packet() -> dict[str, Any]:
    """Semantically identical presentation with evidence and claim arrays reversed."""
    packet = deepcopy(hand_derived_cases()["local_requirement_ids_and_typed_values_reordered"]["packet"])
    packet["evidence"].reverse()
    packet["claims"].reverse()
    return packet
