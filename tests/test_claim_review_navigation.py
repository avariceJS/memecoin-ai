from __future__ import annotations

import copy

import pytest

from memecoin_runner.claim_review import analyze
from memecoin_runner.claim_review_contract import canonical_sha256
from memecoin_runner.claim_review_navigation import browse, lookup


def _packet() -> dict:
    content = {
        "schema": "synthetic.v1", "kind": "snapshot",
        "parameters": {"as_of_ns": 9, "window": "daily"},
        "input_pins": [{"id": "pin", "sha256": "a" * 64}],
        "assertions": [{"key": "valid", "status": "supported", "verification": "verified_from_supplied_bytes"}],
        "support": {"producer_count": 2}, "limitations": ["synthetic"], "native": {"detail": True},
    }
    digest = canonical_sha256(content)
    first = {
        "id": "r1", "evidence_id": "e1", "evidence_sha256": digest,
        "evidence_schema": "synthetic.v1", "evidence_kind": "snapshot", "assertion": "valid",
        "expected_parameters": {"window": "daily"},
        "required_input_pins": [{"id": "pin", "sha256": "a" * 64}], "max_age_ns": 5,
    }
    second = {**first, "id": "r2", "expected_parameters": {"window": "weekly"}}
    claim = {"id": "c1", "subject": "s", "predicate": "p", "value": False, "requirements": [second, first]}
    conflicting = {**claim, "id": "c2", "value": 0, "requirements": [{**first, "id": "other"}]}
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "synthetic reviewer", "profile": "test", "cutoff_ns": 10},
        "evidence": [{"id": "e1", "sha256": digest, "content": content}],
        "claims": [claim, conflicting],
    }


def test_browse_pages_in_fixed_pair_order_and_keeps_native_claim_and_requirement_facts_separate() -> None:
    packet = _packet()
    report = analyze(packet)
    first = browse(packet, report, {"mode": "all"}, limit=2)
    assert first["order"] == "claim_id,requirement_id"
    assert [(item["claim"]["id"], item["requirement"]["id"]) for item in first["items"]] == [
        ("c1", "r1"), ("c1", "r2"),
    ]
    assert first["counts"] == {
        "selected_count": 3, "resolved_count": 3, "unresolved_count": 0,
        "page_count": 2, "omitted_count": 1,
    }
    assert first["items"][0]["claim"]["value"] is False
    assert first["items"][0]["requirement"]["disposition"] == "supported_for_review"
    assert first["items"][0]["supplied_evidence"]["content"]["parameters"] == {
        "as_of_ns": 9, "window": "daily",
    }
    assert first["items"][0]["supplied_evidence"]["content"]["assertions"][0]["verification"] == "verified_from_supplied_bytes"
    second = browse(packet, report, {"mode": "all"}, limit=2, cursor=first["next_cursor"])
    assert [(item["claim"]["id"], item["requirement"]["id"]) for item in second["items"]] == [("c2", "other")]
    assert second["next_cursor"] is None
    assert first["identity"]["report_sha256"] == report["content_sha256"]
    assert first["summary"] == report["summary"]


def test_selector_is_pair_local_stable_and_reports_unknown_id_kinds_without_dropping_them() -> None:
    packet = _packet()
    report = analyze(packet)
    selector = {"mode": "requirements", "identities": [
        {"claim_id": "missing", "requirement_id": "r"},
        {"claim_id": "c2", "requirement_id": "other"},
        {"claim_id": "c1", "requirement_id": "missing"},
        {"claim_id": "c1", "requirement_id": "r1"},
    ]}
    reordered = {"mode": "requirements", "identities": list(reversed(selector["identities"]))}
    result = browse(packet, report, selector, limit=1)
    again = browse(packet, report, reordered, limit=1)
    assert result["selection"] == again["selection"]
    assert result["next_cursor"]["selector_sha256"] == again["next_cursor"]["selector_sha256"]
    assert result["unresolved"] == [
        {"claim_id": "c1", "requirement_id": "missing", "reason": "requirement_not_found"},
        {"claim_id": "missing", "requirement_id": "r", "reason": "claim_not_found"},
    ]
    assert result["counts"]["selected_count"] == 4
    assert result["counts"]["resolved_count"] == 2
    empty = browse(packet, report, {"mode": "requirements", "identities": []})
    assert empty["counts"] == {
        "selected_count": 0, "resolved_count": 0, "unresolved_count": 0,
        "page_count": 0, "omitted_count": 0,
    }


def test_lookup_preserves_explicit_missing_identity() -> None:
    packet = _packet()
    result = lookup(packet, analyze(packet), "c1", "absent")
    assert result["unresolved"] == [
        {"claim_id": "c1", "requirement_id": "absent", "reason": "requirement_not_found"},
    ]
    assert result["items"] == []


@pytest.mark.parametrize("bad", [
    {"mode": "all", "identities": []},
    {"mode": "requirements", "identities": [{"claim_id": "c1", "requirement_id": "r1", "extra": 1}]},
    {"mode": "requirements", "identities": [{"claim_id": "c1", "requirement_id": "r1"}] * 2},
    {"mode": "requirements", "identities": [{"claim_id": 1, "requirement_id": "r1"}]},
])
def test_rejects_malformed_or_duplicate_selectors(bad: dict) -> None:
    packet = _packet()
    with pytest.raises(ValueError):
        browse(packet, analyze(packet), bad)


def test_rejects_report_tampering_even_with_recomputed_report_hash() -> None:
    packet = _packet()
    report = analyze(packet)
    changed = copy.deepcopy(report)
    changed["claims"][0]["value"] = True
    changed["content_sha256"] = canonical_sha256({key: value for key, value in changed.items() if key != "content_sha256"})
    with pytest.raises(ValueError, match="does not match native analysis"):
        browse(packet, changed, {"mode": "all"})
    typed = copy.deepcopy(report)
    typed["claims"][0]["value"] = 0
    with pytest.raises(ValueError, match="does not match native analysis"):
        browse(packet, typed, {"mode": "all"})


def test_cursor_binds_packet_selector_limit_and_plain_integer_values() -> None:
    packet = _packet()
    report = analyze(packet)
    selector = {"mode": "all"}
    cursor = browse(packet, report, selector, limit=1)["next_cursor"]
    assert cursor is not None
    other_packet = copy.deepcopy(packet)
    other_packet["parameters"]["profile"] = "different"
    with pytest.raises(ValueError, match="context mismatch"):
        browse(other_packet, analyze(other_packet), selector, limit=1, cursor=cursor)
    with pytest.raises(ValueError, match="context mismatch"):
        browse(packet, report, {"mode": "requirements", "identities": []}, limit=1, cursor=cursor)
    with pytest.raises(ValueError, match="context mismatch"):
        browse(packet, report, selector, limit=2, cursor=cursor)
    with pytest.raises(ValueError, match="plain integer"):
        browse(packet, report, selector, limit=True)
    with pytest.raises(ValueError, match="plain nonnegative integer"):
        browse(packet, report, selector, limit=1, cursor={**cursor, "offset": True})


def test_rejects_offset_past_selection_and_oversized_single_item(monkeypatch: pytest.MonkeyPatch) -> None:
    packet = _packet()
    report = analyze(packet)
    cursor = browse(packet, report, {"mode": "all"}, limit=1)["next_cursor"]
    assert cursor
    with pytest.raises(ValueError, match="beyond resolved selection"):
        browse(packet, report, {"mode": "all"}, limit=1, cursor={**cursor, "offset": 99})
    monkeypatch.setattr("memecoin_runner.claim_review_navigation._MAX_OUTPUT_BYTES", 1)
    with pytest.raises(ValueError, match="single_item_exceeds_output_limit"):
        browse(packet, report, {"mode": "all"}, limit=1)
