from __future__ import annotations

from copy import deepcopy

import pytest

from memecoin_runner.claim_review import analyze as analyze_claim_review
from memecoin_runner.claim_review_contract import canonical_sha256
from memecoin_runner.linked_claim_review_inputs import analyze


def _packet(*, status="supported", verification="verified_from_supplied_bytes"):
    content = {
        "schema": "synthetic-source.v1",
        "kind": "source_snapshot",
        "parameters": {"as_of_ns": 90, "window": "daily"},
        "input_pins": [{"id": "source-a", "sha256": "a" * 64}],
        "assertions": [{"key": "complete", "status": status, "verification": verification}],
        "support": {"producer_denominator": 7, "producer_known_count": 5},
        "limitations": ["Synthetic producer assertion."],
        "native": {"producer_output": {"kept": True}},
    }
    digest = canonical_sha256(content)
    requirement = {
        "id": "r1", "evidence_id": "e1", "evidence_sha256": digest,
        "evidence_schema": "synthetic-source.v1", "evidence_kind": "source_snapshot",
        "assertion": "complete", "expected_parameters": {"window": "daily"},
        "required_input_pins": [{"id": "source-a", "sha256": "a" * 64}], "max_age_ns": 20,
    }
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "research reviewer", "profile": "offline synthetic", "cutoff_ns": 100},
        "evidence": [{"id": "e1", "sha256": digest, "content": content}],
        "claims": [{"id": "claim-a", "subject": "dataset-a", "predicate": "complete", "value": True,
                    "requirements": [requirement]}],
    }


def _input(review_input=None, prerequisites=None):
    return {"review_input": _packet() if review_input is None else review_input,
            "prerequisites": [] if prerequisites is None else prerequisites}


def test_binds_exact_native_input_and_complete_review_explanation_without_mutation():
    payload = _input(_packet(status="unknown", verification="declared"), [
        {"claim_id": "claim-a", "requires": []},
    ])
    before = deepcopy(payload)

    result = analyze(payload)

    expected = analyze_claim_review(before["review_input"])
    assert result["review_input"] == before["review_input"]
    assert result["native_result"] == expected
    assert result["explanation"]["review"] == expected
    assert result["input_sha256"] == expected["input_sha256"]
    assert result["claim_ids"] == ["claim-a"]
    claim = result["native_result"]["claims"][0]
    assert claim["reasons"] == []
    assert claim["requirements"][0]["reasons"] == ["assertion_unknown", "assertion_unverified"]
    evidence = result["native_result"]["evidence"][0]
    assert evidence["id"] == "e1"
    assert evidence["verification_basis"] == "producer_declared_verification"
    assert evidence["content"]["support"] == {"producer_denominator": 7, "producer_known_count": 5}
    assert payload == before
    assert result["content_sha256"] == canonical_sha256(
        {key: value for key, value in result.items() if key != "content_sha256"}
    )


def test_multiple_claim_id_order_and_prerequisite_bindings_are_deterministic():
    packet = _packet()
    second = deepcopy(packet["claims"][0])
    second["id"] = "claim-b"
    packet["claims"].append(second)
    linked = _input(packet, [{"claim_id": "claim-b", "requires": ["claim-a"]}])

    first = analyze(linked)
    second_result = analyze(linked)

    assert first == second_result
    assert first["claim_ids"] == ["claim-a", "claim-b"]
    assert first["prerequisites"] == [{"claim_id": "claim-b", "requires": ["claim-a"]}]
    assert [claim["id"] for claim in first["native_result"]["claims"]] == ["claim-a", "claim-b"]


@pytest.mark.parametrize(("prerequisites", "message"), [
    ([{"claim_id": "claim-a", "requires": []}, {"claim_id": "claim-a", "requires": []}], "duplicate claim ID"),
    ([{"claim_id": "missing", "requires": []}], "unknown claim ID"),
    ([{"claim_id": "claim-a", "requires": ["missing"]}], "unknown claim ID"),
    ([{"claim_id": "claim-a", "requires": ["claim-a", "claim-a"]}], "duplicate prerequisite ID"),
    ([{"claim_id": "claim-a", "requires": [True]}], "expected nonempty string"),
    ([{"claim_id": "claim-a", "requires": "claim-b"}], "expected array"),
    ([{"claim_id": "claim-a", "requires": [], "extra": 1}], "expected exact fields"),
])
def test_rejects_ambiguous_missing_and_malformed_prerequisite_bindings(prerequisites, message):
    with pytest.raises(ValueError, match=message):
        analyze(_input(prerequisites=prerequisites))


def test_rejects_duplicate_claim_ids_and_shape_drift_before_review():
    packet = _packet()
    packet["claims"].append(deepcopy(packet["claims"][0]))
    with pytest.raises(ValueError, match="duplicate ID"):
        analyze(_input(packet))

    packet = _packet()
    packet["claims"][0]["value"] = [True]
    with pytest.raises(ValueError, match="expected JSON scalar"):
        analyze(_input(packet))


def test_native_contract_preserves_bool_int_and_nested_value_identity():
    packet = _packet()
    packet["claims"][0]["value"] = True
    expected = analyze_claim_review(packet)

    packet["claims"][0]["value"] = 1
    actual = analyze(_input(packet))

    assert expected["input_sha256"] != actual["input_sha256"]
    assert expected["claims"][0]["value"] is True
    assert actual["native_result"]["claims"][0]["value"] == 1

    packet = _packet()
    content = packet["evidence"][0]["content"]
    content["parameters"]["nested"] = {"values": [1, {"flag": True}]}
    digest = canonical_sha256(content)
    packet["evidence"][0]["sha256"] = digest
    requirement = packet["claims"][0]["requirements"][0]
    requirement["evidence_sha256"] = digest
    requirement["expected_parameters"]["nested"] = {"values": [1, {"flag": 1}]}
    result = analyze(_input(packet))
    assert result["native_result"]["claims"][0]["requirements"][0]["reasons"] == [
        "parameters_incompatible"
    ]


def test_changed_claim_binding_is_rejected_and_empty_unknown_denominators_survive():
    with pytest.raises(ValueError, match="unknown claim ID"):
        analyze(_input(prerequisites=[{"claim_id": "claim-a", "requires": ["claim-z"]}]))

    packet = _packet()
    packet["claims"] = []
    result = analyze(_input(packet))
    assert result["claim_ids"] == []
    assert result["prerequisites"] == []
    assert result["native_result"]["summary"]["claim_count"] == 0
    assert result["native_result"]["summary"]["unknown_count"] == 0

    packet = _packet()
    packet["claims"][0]["requirements"] = []
    result = analyze(_input(packet))
    assert result["native_result"]["summary"]["claim_count"] == 1
    assert result["native_result"]["summary"]["unknown_count"] == 1
    assert result["native_result"]["claims"][0]["reasons"] == ["requirements_empty"]


def test_rejects_caller_supplied_native_result_and_coercive_outer_shapes():
    with pytest.raises(ValueError, match="expected exact fields"):
        analyze({**_input(), "native_result": {"claims": []}})
    with pytest.raises(ValueError, match="expected array"):
        analyze({"review_input": _packet(), "prerequisites": (),})
