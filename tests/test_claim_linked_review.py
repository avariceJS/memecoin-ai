from __future__ import annotations

from copy import deepcopy

import pytest

from linked_claim_review_cases import CASE_NAMES, linked_claim_case, persist_and_read_case
from memecoin_runner.claim_linked_review import analyze, render_markdown
from memecoin_runner.claim_review_contract import canonical_sha256


def _linked(case: dict) -> dict:
    return {"review_input": case["review_input"], "prerequisites": case["prerequisites"]}


@pytest.mark.parametrize("name", [name for name in CASE_NAMES if name != "missing_prerequisite_id"])
def test_persisted_cases_match_hand_derived_closure_expectations(tmp_path, name):
    case = linked_claim_case(name)
    frozen_input = persist_and_read_case(case, tmp_path / name)
    payload = {"review_input": frozen_input, "prerequisites": case["prerequisites"]}
    before = deepcopy(payload)

    result = analyze(payload)

    expected = case["linked_expectations"]
    rows = {row["claim_id"]: row for row in result["claims"]}
    for claim_id, hand_derived in expected.items():
        assert rows[claim_id]["native_disposition"] == hand_derived["individually"]
        assert rows[claim_id]["prerequisite_closure"] == hand_derived["closure"]
        if "missing_or_unresolved" in hand_derived:
            assert rows[claim_id]["unresolved_prerequisite_ids"] == hand_derived["missing_or_unresolved"]
        if "prerequisite_ids" in hand_derived:
            assert rows[claim_id]["transitive_prerequisite_ids"] == hand_derived["prerequisite_ids"]
        if "reasons" in hand_derived:
            native_claim = next(row for row in result["bound_review"]["native_result"]["claims"] if row["id"] == claim_id)
            native_reasons = set(native_claim["reasons"])
            native_reasons.update(reason for requirement in native_claim["requirements"] for reason in requirement["reasons"])
            assert set(hand_derived["reasons"]) <= native_reasons

    assert payload == before
    assert result == analyze(payload)
    assert result["input_sha256"] == canonical_sha256(payload)
    assert result["native_review_input_sha256"] == result["bound_review"]["input_sha256"]
    assert result["content_sha256"] == canonical_sha256({k: v for k, v in result.items() if k != "content_sha256"})
    assert result["summary"]["requested_claim_count"] == len(case["review_input"]["claims"])
    assert result["summary"]["reviewed_claim_count"] == result["bound_review"]["native_result"]["summary"]["claim_count"]
    assert result["summary"]["denominator_state"] == "known"


def test_exact_composite_binding_changes_when_only_graph_edges_change():
    case = linked_claim_case("unsupported_prerequisite")
    original = _linked(case)
    changed = deepcopy(original)
    changed["prerequisites"] = []
    assert analyze(original)["input_sha256"] != analyze(changed)["input_sha256"]


def test_shared_diamond_evidence_is_inventoried_once():
    case = linked_claim_case("diamond_shared_dependency")
    root = next(item for item in case["review_input"]["evidence"] if item["id"] == "ev-root")
    for claim in case["review_input"]["claims"]:
        requirement = claim["requirements"][0]
        requirement["evidence_id"] = root["id"]
        requirement["evidence_sha256"] = root["sha256"]
    result = analyze(_linked(case))
    shared = [row for row in result["evidence_inventory"] if row["distinct_referencing_claim_count"] > 1]
    assert len(shared) == 1
    assert shared[0]["evidence_id"] == "ev-root"
    assert shared[0]["distinct_referencing_claim_count"] == 4
    assert result["summary"]["shared_evidence_identity_count"] == 1
    assert result["summary"]["native_evidence_count"] == 4


def test_empty_and_unknown_denominators_are_distinct_and_preserved():
    case = linked_claim_case("unknown_and_empty_denominators")
    result = analyze(_linked(case))
    assert result["summary"]["requested_claim_count"] == 2
    assert result["summary"]["reviewed_claim_count"] == 2
    assert result["summary"]["unresolved_closure_count"] == 2
    assert result["summary"]["native_requirement_count"] == 1
    empty = next(row for row in result["claims"] if row["claim_id"] == "empty")
    assert empty["native_disposition"] == "unknown"
    assert empty["native_reasons"] == ["requirements_empty"]


@pytest.mark.parametrize("prerequisites,message", [
    ([{"claim_id": "target", "requires": ["absent"]}], "unknown claim ID"),
    ([{"claim_id": "target", "requires": ["prerequisite"]}, {"claim_id": "prerequisite", "requires": ["target"]}], "cycle detected"),
    ([{"claim_id": "target", "requires": ["prerequisite", "prerequisite"]}], "duplicate prerequisite ID"),
])
def test_rejects_missing_ambiguous_or_cyclic_prerequisite_graph(prerequisites, message):
    case = linked_claim_case("unsupported_prerequisite")
    with pytest.raises(ValueError, match=message):
        analyze({"review_input": case["review_input"], "prerequisites": prerequisites})


def test_native_conflicts_stay_native_and_hostile_render_is_safe():
    case = linked_claim_case("conflicting_native_claims")
    hostile = "</code>\n# injected **markdown** ```"
    for claim in case["review_input"]["claims"]:
        claim["subject"] = hostile
    result = analyze(_linked(case))
    assert all(row["native_disposition"] == "blocked" for row in result["claims"])
    assert all("conflicting_claims" in row["native_reasons"] for row in result["claims"])
    rendered = render_markdown(result)
    assert "# injected **markdown**" in rendered
    assert rendered.startswith("# Linked claim review")
    assert rendered.count("````json\n") == 1
    json_block = rendered.split("````json\n", 1)[1]
    assert "\\n# injected" in json_block
    assert json_block.endswith("}\n````\n")
    assert "does not authorize action" in rendered


def test_rejects_fixture_with_absent_prerequisite_id():
    case = linked_claim_case("missing_prerequisite_id")
    with pytest.raises(ValueError, match="unknown claim ID"):
        analyze(_linked(case))
