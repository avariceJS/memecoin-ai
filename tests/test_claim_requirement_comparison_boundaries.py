"""Independent adversarial oracles for explicit requirement-set comparison.

The native claim reviewer is the oracle for each side. These tests intentionally
do not reproduce requirement comparison logic in their fixtures.
"""

from __future__ import annotations

import copy
import hashlib
import json

import pytest

from memecoin_runner import claim_review


def digest(value: object) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def sealed_packet(*, as_of_ns: object = 100, omit_as_of: bool = False, status: str = "supported", verification: str = "verified_from_supplied_bytes") -> dict:
    parameters = {"window": "daily"}
    if not omit_as_of:
        parameters["as_of_ns"] = as_of_ns
    content = {
        "schema": "brain-review-evidence.v1",
        "kind": "coverage",
        "parameters": parameters,
        "input_pins": [{"id": "source-A", "sha256": "a" * 64}],
        "assertions": [{"key": "coverage", "status": status, "verification": verification}],
        "support": {"eligible": 0, "observed": 0, "unknown": 11},
        "limitations": ["synthetic producer declaration"],
        "native": {"producer_state": "partial"},
    }
    return {"id": "evidence-A", "sha256": digest(content), "content": content}


def req(
    *,
    requirement_id: str = "r-main",
    window: object = "daily",
    pins: list | None = None,
    max_age_ns: int | None = 20,
    evidence_id: str = "evidence-A",
    evidence_sha256: str | None = None,
    assertion: str = "coverage",
) -> dict:
    return {
        "id": requirement_id,
        "evidence_id": evidence_id,
        "evidence_sha256": "0" * 64 if evidence_sha256 is None else evidence_sha256,
        "evidence_schema": "brain-review-evidence.v1",
        "evidence_kind": "coverage",
        "assertion": assertion,
        "expected_parameters": {"window": window},
        "required_input_pins": [{"id": "source-A", "sha256": "a" * 64}] if pins is None else pins,
        "max_age_ns": max_age_ns,
    }


def claim(claim_id: str = "claim-A", value: object = "complete", subject: str = "dataset-A") -> dict:
    return {"id": claim_id, "subject": subject, "predicate": "is_complete", "value": value}


def comparison_input(
    left: list,
    right: list,
    *,
    claims: list | None = None,
    evidence: list | None = None,
    names: tuple[str, str] = ("before", "after"),
) -> dict:
    shared_claims = [claim()] if claims is None else claims
    return {
        "schema": "brain-claim-requirement-comparison-input.v1",
        "parameters": {"role": "offline review", "profile": "synthetic", "cutoff_ns": 110},
        "evidence": [sealed_packet()] if evidence is None else evidence,
        "claims": shared_claims,
        "requirement_sets": [
            {"id": names[0], "requirements_by_claim": {item["id"]: copy.deepcopy(left) for item in shared_claims}},
            {"id": names[1], "requirements_by_claim": {item["id"]: copy.deepcopy(right) for item in shared_claims}},
        ],
    }


def comparison_core():
    # Lazy import keeps fixture/oracle design independent of the sibling core
    # implementation while making its absence explicit when these run.
    from memecoin_runner import claim_requirement_comparison_core

    return claim_requirement_comparison_core


def native_input(payload: dict, side: int) -> dict:
    """Construct a full native input solely from caller supplied source fields."""
    requirements_by_claim = payload["requirement_sets"][side]["requirements_by_claim"]
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": copy.deepcopy(payload["parameters"]),
        "evidence": copy.deepcopy(payload["evidence"]),
        "claims": [
            {**copy.deepcopy(item), "requirements": copy.deepcopy(requirements_by_claim[item["id"]])}
            for item in payload["claims"]
        ],
    }


def test_both_complete_reviews_match_native_oracle_and_preserve_same_id_definition_change() -> None:
    evidence = sealed_packet()
    first = req(evidence_sha256=evidence["sha256"])
    # Missing evidence keeps the native result unknown for both definitions.
    second = req(evidence_sha256=evidence["sha256"], window="weekly")
    payload = comparison_input([first], [second], evidence=[])

    result = comparison_core().analyze(payload)

    assert result["reviews"]["left"] == claim_review.analyze(native_input(payload, 0))
    assert result["reviews"]["right"] == claim_review.analyze(native_input(payload, 1))
    transition = result["transitions"][0]["requirement_transitions"][0]
    assert transition["id"] == "r-main"
    assert transition["definition_changed"] is True
    assert transition["disposition_changed"] is False
    assert transition["reasons_added"] == []
    assert transition["reasons_removed"] == []
    assert transition["left"]["disposition"] == transition["right"]["disposition"]
    assert transition["left"]["reasons"] == transition["right"]["reasons"]


def test_multi_reason_counts_added_removed_empty_and_missing_evidence_are_explicit() -> None:
    evidence = sealed_packet()
    stable = req(requirement_id="stable", evidence_sha256=evidence["sha256"])
    bad = req(
        requirement_id="stable", window="weekly", pins=[{"id": "source-B", "sha256": "b" * 64}],
        evidence_sha256=evidence["sha256"],
    )
    removed = req(requirement_id="removed", evidence_id="absent", evidence_sha256="c" * 64)
    left = [stable, removed]
    right = [bad, req(requirement_id="added", evidence_id="absent", evidence_sha256="d" * 64)]
    payload = comparison_input(left, right, claims=[claim("claim-A"), claim("claim-empty")], evidence=[evidence])
    payload["requirement_sets"][0]["requirements_by_claim"]["claim-empty"] = []
    payload["requirement_sets"][1]["requirements_by_claim"]["claim-empty"] = []

    result = comparison_core().analyze(payload)

    assert result["reviews"]["left"] == claim_review.analyze(native_input(payload, 0))
    assert result["reviews"]["right"] == claim_review.analyze(native_input(payload, 1))
    transitions = {item["id"]: item for item in result["transitions"][0]["requirement_transitions"]}
    assert transitions["added"]["left"] is None
    assert transitions["added"]["right"]["reasons"] == ["evidence_missing"]
    assert transitions["removed"]["left"]["reasons"] == ["evidence_missing"]
    assert transitions["removed"]["right"] is None
    assert transitions["stable"]["right"]["reasons"] == ["parameters_incompatible", "input_pin_missing"]
    empty_transition = next(item for item in result["transitions"] if item["claim_id"] == "claim-empty")
    assert empty_transition["left_reasons"] == ["requirements_empty"]
    # Native summaries independently establish the side-specific requirement
    # counts; the comparison summary must use each claim once, not reason count.
    assert result["reviews"]["left"]["summary"]["requirement_count"] == 2
    assert result["reviews"]["right"]["summary"]["requirement_count"] == 2
    assert result["summary"]["claim_count"] == 2


def test_typed_conflicts_are_retained_and_unknown_or_unverified_evidence_abstains() -> None:
    uncertain = sealed_packet(omit_as_of=True, status="unknown", verification="declared")
    claims = [claim("bool-claim", True), claim("int-claim", 1)]
    requirements = [req(evidence_sha256=uncertain["sha256"])]
    payload = comparison_input(
        requirements, requirements, claims=claims, evidence=[uncertain], names=("left label", "right label")
    )
    result = comparison_core().analyze(payload)

    for side in (0, 1):
        expected = claim_review.analyze(native_input(payload, side))
        assert result["reviews"]["left" if side == 0 else "right"] == expected
        assert all(item["disposition"] == "blocked" for item in expected["claims"])
        assert all("conflicting_claims" in item["reasons"] for item in expected["claims"])
        assert all(
            {"availability_unknown", "assertion_unknown", "assertion_unverified"} <= set(item["requirements"][0]["reasons"])
            for item in expected["claims"]
        )
    assert "winner" not in result and "recommendation" not in result
    assert [item["id"] for item in result["requirement_sets"]] == ["left label", "right label"]


def test_tampering_remains_native_blocked_and_duplicate_identifiers_reject() -> None:
    evidence = sealed_packet()
    tampered = copy.deepcopy(evidence)
    tampered["content"]["native"]["producer_state"] = "changed without resealing"
    requirement = req(evidence_sha256=evidence["sha256"])
    payload = comparison_input([requirement], [requirement], evidence=[tampered])
    result = comparison_core().analyze(payload)
    for side in ("left", "right"):
        native = result["reviews"][side]
        assert native["claims"][0]["disposition"] == "blocked"
        assert "evidence_hash_mismatch" in native["claims"][0]["requirements"][0]["reasons"]

    duplicate_requirement = req(requirement_id="r-main", evidence_sha256=evidence["sha256"])
    duplicate_input = comparison_input([requirement, duplicate_requirement], [requirement], evidence=[evidence])
    with pytest.raises(ValueError):
        comparison_core().analyze(duplicate_input)

    duplicate_claim = claim("claim-A")
    duplicate_claim_input = comparison_input([requirement], [requirement], claims=[claim(), duplicate_claim], evidence=[evidence])
    with pytest.raises(ValueError):
        comparison_core().analyze(duplicate_claim_input)


def test_order_determinism_nonmutation_and_strict_set_mappings() -> None:
    evidence = sealed_packet()
    left = [req(requirement_id="z", evidence_sha256=evidence["sha256"]), req(requirement_id="a", evidence_sha256=evidence["sha256"])]
    right = [req(requirement_id="b", evidence_sha256=evidence["sha256"])]
    payload = comparison_input(left, right, claims=[claim("z-claim"), claim("a-claim")], evidence=[evidence])
    original = copy.deepcopy(payload)

    first = comparison_core().analyze(payload)
    second = comparison_core().analyze(payload)

    assert payload == original
    assert first == second
    assert [item["claim_id"] for item in first["transitions"]] == ["a-claim", "z-claim"]
    assert all(
        [item["id"] for item in row["requirement_transitions"]]
        == sorted(item["id"] for item in row["requirement_transitions"])
        for row in first["transitions"]
    )
    malformed = copy.deepcopy(payload)
    del malformed["requirement_sets"][1]["requirements_by_claim"]["z-claim"]
    with pytest.raises(ValueError):
        comparison_core().analyze(malformed)


def test_renderer_escapes_hostile_caller_text_without_losing_json_detail() -> None:
    from memecoin_runner import claim_requirement_comparison

    evidence = sealed_packet()
    hostile = "review `\n```\n# forged winner <script>alert(1)</script>"
    item = req(evidence_sha256=evidence["sha256"])
    payload = comparison_input([item], [item], evidence=[evidence], names=(hostile, "ordinary"))
    result = comparison_core().analyze(payload)
    rendered = claim_requirement_comparison.render_markdown(result)

    assert hostile not in rendered
    assert "forged winner" in rendered
    assert "brain-claim-review.v1" in json.dumps(result["reviews"])
