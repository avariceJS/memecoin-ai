from __future__ import annotations

from copy import deepcopy

import pytest

from memecoin_runner.claim_requirement_comparison_core import analyze
from memecoin_runner.claim_review_contract import canonical_sha256


def _input() -> dict:
    content = {
        "schema": "synthetic-source.v1", "kind": "source_snapshot",
        "parameters": {"window": "daily", "as_of_ns": 90}, "input_pins": [],
        "assertions": [{"key": "complete", "status": "supported", "verification": "verified_from_supplied_bytes"}],
        "support": {"producer_denominator": 4}, "limitations": ["synthetic only"], "native": {},
    }
    digest = canonical_sha256(content)
    requirement = {
        "id": "r1", "evidence_id": "e1", "evidence_sha256": digest,
        "evidence_schema": "synthetic-source.v1", "evidence_kind": "source_snapshot",
        "assertion": "complete", "expected_parameters": {"window": "daily"},
        "required_input_pins": [], "max_age_ns": 20,
    }
    claim = {"id": "c1", "subject": "dataset", "predicate": "complete", "value": True}
    return {
        "schema": "brain-claim-requirement-comparison-input.v1",
        "parameters": {"role": "reviewer", "profile": "synthetic", "cutoff_ns": 100},
        "evidence": [{"id": "e1", "sha256": digest, "content": content}],
        "claims": [claim],
        "requirement_sets": [
            {"id": "Baseline / A", "requirements_by_claim": {"c1": [requirement]}},
            {"id": "Baseline / B", "requirements_by_claim": {"c1": [dict(requirement, max_age_ns=30)]}},
        ],
    }


def test_complete_native_reviews_and_same_disposition_definition_change():
    payload = _input()
    original = deepcopy(payload)
    result = analyze(payload)

    assert payload == original
    assert result["schema"] == "brain-claim-requirement-comparison.v1"
    assert [item["id"] for item in result["requirement_sets"]] == ["Baseline / A", "Baseline / B"]
    assert set(result["reviews"]) == {"left", "right"}
    for side, review in result["reviews"].items():
        assert review["schema"] == "brain-claim-review.v1"
        assert review["claims"][0]["disposition"] == "supported_for_review"
        assert result["requirement_sets"][0 if side == "left" else 1]["review_input_sha256"] == review["input_sha256"]
    transition = result["transitions"][0]
    assert transition["changed"] is True
    assert transition["left_disposition"] == transition["right_disposition"] == "supported_for_review"
    assert transition["requirement_transitions"][0]["definition_changed"] is True
    assert transition["requirement_transitions"][0]["left"]["reasons"] == []
    assert transition["requirement_transitions"][0]["right"]["reasons"] == []
    assert result["summary"]["claim_denominator"] == 1
    assert result["summary"]["claim_transition_matrix"] == {"supported_for_review->supported_for_review": 1}
    assert result["summary"]["requirement_union_count"] == 1
    assert result["content_sha256"] == canonical_sha256({k: v for k, v in result.items() if k != "content_sha256"})
    assert result == analyze(payload)


def test_added_removed_requirements_and_empty_set_keep_native_claim_reasons():
    payload = _input()
    payload["requirement_sets"][0]["requirements_by_claim"]["c1"] = []
    result = analyze(payload)
    transition = result["transitions"][0]
    assert transition["left_disposition"] == "unknown"
    assert transition["left_reasons"] == ["requirements_empty"]
    assert transition["right_disposition"] == "supported_for_review"
    req = transition["requirement_transitions"][0]
    assert req["present_left"] is False and req["present_right"] is True
    assert req["left"] is None and req["right"]["id"] == "r1"
    assert result["summary"]["claim_denominator"] == 1
    assert result["summary"]["claim_transition_matrix"] == {"unknown->supported_for_review": 1}
    assert result["summary"]["left_requirement_count"] == 0
    assert result["summary"]["right_requirement_count"] == 1


@pytest.mark.parametrize("mutate", [
    lambda p: p.update(extra=True),
    lambda p: p.update(requirement_sets=p["requirement_sets"][:1]),
    lambda p: p["requirement_sets"][1].update(id="Baseline / A"),
    lambda p: p["requirement_sets"][1]["requirements_by_claim"].update(other=[]),
    lambda p: p["requirement_sets"][1]["requirements_by_claim"].update(c1={}),
    lambda p: p["claims"][0].update(requirements=[]),
])
def test_malformed_comparison_envelopes_are_rejected(mutate):
    payload = _input()
    mutate(payload)
    with pytest.raises(ValueError):
        analyze(payload)


def test_conflicting_shared_claims_remain_native_and_count_once():
    payload = _input()
    payload["claims"].append({"id": "c2", "subject": "dataset", "predicate": "complete", "value": False})
    for requirement_set in payload["requirement_sets"]:
        requirement_set["requirements_by_claim"]["c2"] = []
    result = analyze(payload)
    assert [item["claim_id"] for item in result["transitions"]] == ["c1", "c2"]
    assert result["reviews"]["left"]["claims"][0]["reasons"] == ["conflicting_claims"]
    assert result["reviews"]["left"]["claims"][1]["reasons"] == ["requirements_empty", "conflicting_claims"]
    assert result["summary"]["claim_denominator"] == 2
    assert sum(result["summary"]["claim_transition_matrix"].values()) == 2
