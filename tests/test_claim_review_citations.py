from __future__ import annotations

from copy import deepcopy

import pytest

from memecoin_runner.claim_review import analyze
from memecoin_runner.claim_review_citations import browse, lookup, make_citation, replay
from claim_review_navigation_cases import hand_derived_cases


def _inputs(name: str = "conflict_with_supported_requirements") -> tuple[dict, dict]:
    packet = deepcopy(hand_derived_cases()[name]["packet"])
    return packet, analyze(packet)


def test_browse_lookup_and_citation_replay_preserve_whole_claim_and_page_counts() -> None:
    packet, report = _inputs()
    selector = {"mode": "all"}
    first = browse(packet, report, selector, limit=1)
    assert first["counts"] == {"selected_count": 2, "resolved_count": 2, "unresolved_count": 0, "page_count": 1, "omitted_count": 1}
    item = first["items"][0]
    assert item["claim"]["disposition"] == "blocked"
    assert item["claim"]["reasons"] == ["conflicting_claims"]
    assert item["requirement"]["disposition"] == "supported_for_review"
    citation = make_citation(packet, report, selector, limit=1)
    assert replay(citation, deepcopy(packet), deepcopy(report)) == first
    next_page = replay(make_citation(packet, report, selector, limit=1, cursor=first["next_cursor"]), packet, report)
    assert next_page["offset"] == 1 and next_page["counts"]["page_count"] == 1
    assert lookup(packet, report, "missing", "r1")["unresolved"][0]["reason"] == "claim_not_found"
    assert lookup(packet, report, "c1", "missing")["unresolved"][0]["reason"] == "requirement_not_found"


def test_replay_rejects_changed_input_selection_and_cursor_context() -> None:
    packet, report = _inputs()
    selector = {"mode": "all"}
    citation = make_citation(packet, report, selector, limit=1)
    changed = deepcopy(packet)
    changed["claims"][0]["value"] = "altered"
    with pytest.raises(ValueError):
        replay(citation, changed, analyze(changed))
    with pytest.raises(ValueError):
        replay(citation, packet, report | {"summary": {**report["summary"], "blocked_count": 0}})
    altered_cursor = {**citation, "cursor": {"schema": "brain-claim-review-cursor.v1", "input_sha256": report["input_sha256"], "report_sha256": report["content_sha256"], "selector_sha256": "0" * 64, "order": "claim_id,requirement_id", "limit": 1, "offset": 0}}
    with pytest.raises(ValueError):
        replay(altered_cursor, packet, report)


def test_empty_selection_and_false_reason_value_tampering_are_rejected() -> None:
    packet, report = _inputs()
    empty = browse(packet, report, {"mode": "requirements", "identities": []})
    assert empty["counts"]["selected_count"] == 0 and empty["items"] == []
    tampered = deepcopy(report)
    tampered["claims"][0]["reasons"] = ["invented"]
    from memecoin_runner.claim_review_contract import canonical_sha256
    tampered["content_sha256"] = canonical_sha256({k: v for k, v in tampered.items() if k != "content_sha256"})
    with pytest.raises(ValueError):
        browse(packet, tampered, {"mode": "all"})
