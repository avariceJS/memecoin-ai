"""Native-boundary checks and independent hand-derived linked expectations."""

from __future__ import annotations

from copy import deepcopy

import pytest

from memecoin_runner import claim_review
from memecoin_runner.claim_review_contract import canonical_sha256, prepare

from linked_claim_review_cases import CASE_NAMES, linked_claim_case, persist_and_read_case


_NATIVE_EXPECTATIONS = {
    "unsupported_prerequisite": {
        "target": ("supported_for_review", []),
        "prerequisite": ("blocked", []),
    },
    "missing_prerequisite_id": {
        "target": ("supported_for_review", []),
    },
    "diamond_shared_dependency": {
        "left": ("supported_for_review", []),
        "right": ("supported_for_review", []),
        "root": ("supported_for_review", []),
        "top": ("supported_for_review", []),
    },
    "conflicting_native_claims": {
        "conflict-a": ("blocked", ["conflicting_claims"]),
        "conflict-b": ("blocked", ["conflicting_claims"]),
    },
    "conflicting_native_evidence": {
        "uses-alternate-seal": ("blocked", []),
        "uses-sealed-digest": ("supported_for_review", []),
    },
    "unknown_and_empty_denominators": {
        "empty": ("unknown", ["requirements_empty"]),
        "unknown": ("unknown", []),
    },
    "tampered_exact_byte_binding": {
        "tampered": ("blocked", []),
    },
}


@pytest.mark.parametrize("name", CASE_NAMES)
def test_persisted_sealed_examples_exercise_native_review_and_keep_oracles_separate(tmp_path, name: str) -> None:
    case = linked_claim_case(name)
    original = deepcopy(case["review_input"])
    persisted_input = persist_and_read_case(case, tmp_path / name)
    native = claim_review.analyze(persisted_input)

    assert persisted_input == original
    assert persisted_input == prepare(persisted_input)
    assert native["input_sha256"] == canonical_sha256(persisted_input)
    assert {row["id"] for row in native["claims"]} == set(_NATIVE_EXPECTATIONS[name])
    for row in native["claims"]:
        expected_disposition, expected_claim_reasons = _NATIVE_EXPECTATIONS[name][row["id"]]
        assert (row["disposition"], row["reasons"]) == (expected_disposition, expected_claim_reasons)
        for requirement in row["requirements"]:
            if name == "unsupported_prerequisite":
                if row["id"] == "prerequisite":
                    assert requirement["reasons"] == ["assertion_unsupported"]
                else:
                    assert requirement["reasons"] == []
            elif name == "diamond_shared_dependency" or name == "missing_prerequisite_id":
                assert requirement["disposition"] == "supported_for_review"
                assert requirement["reasons"] == []
            elif name == "conflicting_native_claims":
                assert requirement["disposition"] == "supported_for_review"
                assert requirement["reasons"] == []
            elif name == "conflicting_native_evidence":
                if row["id"] == "uses-alternate-seal":
                    assert requirement["disposition"] == "blocked"
                    assert requirement["reasons"] == ["evidence_hash_mismatch"]
                else:
                    assert requirement["disposition"] == "supported_for_review"
                    assert requirement["reasons"] == []
            elif name == "unknown_and_empty_denominators" and row["id"] == "unknown":
                assert requirement["disposition"] == "unknown"
                assert requirement["reasons"] == ["availability_unknown", "assertion_unknown", "assertion_unverified"]
            elif name == "tampered_exact_byte_binding":
                assert requirement["disposition"] == "blocked"
                assert requirement["reasons"] == ["evidence_hash_mismatch"]

    assert case["linked_expectations"]  # independent expected closure is case data, not native output
    if name == "unknown_and_empty_denominators":
        assert native["summary"] == {
            "evidence_count": 1,
            "claim_count": 2,
            "requirement_count": 1,
            "supported_for_review_count": 0,
            "blocked_count": 0,
            "unknown_count": 2,
        }
    if name == "tampered_exact_byte_binding":
        assert native["evidence"][0]["hash_verified"] is False
        assert native["evidence"][0]["computed_sha256"] != native["evidence"][0]["sha256"]


def test_hand_derived_closures_record_supported_target_with_blocked_prerequisite_and_diamond() -> None:
    unsupported = linked_claim_case("unsupported_prerequisite")["linked_expectations"]
    assert unsupported["target"] == {
        "individually": "supported_for_review",
        "closure": "unresolved",
        "missing_or_unresolved": ["prerequisite"],
    }
    diamond = linked_claim_case("diamond_shared_dependency")["linked_expectations"]
    assert diamond["top"]["prerequisite_ids"] == ["left", "right", "root"]
    assert diamond["left"]["prerequisite_ids"] == ["root"]
    assert diamond["right"]["prerequisite_ids"] == ["root"]
    assert all(item["closure"] == "resolved" for item in diamond.values())


def test_missing_prerequisite_is_preserved_for_future_structural_consumer_rejection() -> None:
    case = linked_claim_case("missing_prerequisite_id")
    assert case["prerequisites"] == [{"claim_id": "target", "requires": ["not-in-packet"]}]
    assert "absent from native claim identities" in case["structural_expectation"]
    assert case["linked_expectations"]["target"]["missing_or_unresolved"] == ["not-in-packet"]


def test_fixture_identity_and_sealing_are_repeatable() -> None:
    first = linked_claim_case("diamond_shared_dependency")
    second = linked_claim_case("diamond_shared_dependency")
    assert first == second
    for evidence in first["review_input"]["evidence"]:
        assert evidence["sha256"] == canonical_sha256(evidence["content"])
