from __future__ import annotations

import copy
import json

import pytest

from memecoin_runner.claim_review import analyze
from memecoin_runner.claim_review_citation_inputs import (
    MAX_CITATION_BYTES,
    _selector_sha256,
    prepare_citation,
    read_citation,
    validate_citation,
    validate_cursor,
    validate_selector,
    write_citation,
)
from memecoin_runner.claim_review_contract import canonical_sha256


def _packet() -> dict:
    content = {
        "schema": "synthetic.v1", "kind": "fixture",
        "parameters": {"as_of_ns": 10}, "input_pins": [],
        "assertions": [{"key": "ok", "status": "supported", "verification": "declared"}],
        "support": {}, "limitations": ["sealed synthetic fixture"], "native": {},
    }
    digest = canonical_sha256(content)
    requirement = {
        "id": "r", "evidence_id": "e", "evidence_sha256": digest,
        "evidence_schema": "synthetic.v1", "evidence_kind": "fixture", "assertion": "ok",
        "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None,
    }
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "review", "profile": "offline", "cutoff_ns": 10},
        "evidence": [{"id": "e", "sha256": digest, "content": content}],
        "claims": [{"id": "c", "subject": "s", "predicate": "p", "value": False,
                    "requirements": [requirement]}],
    }


def _citation(selector=None, *, limit=50, cursor=None):
    packet = _packet()
    return prepare_citation(packet, analyze(packet), selector or {"mode": "all"}, limit=limit, cursor=cursor)


def test_selector_is_exact_bounded_and_duplicate_pairs_are_rejected():
    assert validate_selector({"mode": "requirements", "identities": []})["identities"] == []
    assert validate_selector({"mode": "requirements", "identities": [
        {"claim_id": "c", "requirement_id": "r1"},
        {"claim_id": "c2", "requirement_id": "r1"},
    ]})["mode"] == "requirements"
    for bad in (
        {"mode": "all", "identities": []}, {"mode": "requirements"},
        {"mode": "all" , "x": 1}, {"mode": "requirements", "identities": [{"claim_id": "c", "requirement_id": "r"}, {"claim_id": "c", "requirement_id": "r"}]},
        {"mode": "requirements", "identities": [{"claim_id": "c", "requirement_id": "r", "extra": 1}]},
        {"mode": "requirements", "identities": [{"claim_id": True, "requirement_id": "r"}]},
    ):
        with pytest.raises(ValueError):
            validate_selector(bad)


def test_selector_digest_normalizes_identity_order_and_cursor_is_strict():
    left = {"mode": "requirements", "identities": [
        {"claim_id": "b", "requirement_id": "r"}, {"claim_id": "a", "requirement_id": "z"},
    ]}
    right = {"mode": "requirements", "identities": list(reversed(left["identities"]))}
    assert _selector_sha256(left) == _selector_sha256(right)
    cursor = {
        "schema": "brain-claim-review-cursor.v1", "input_sha256": "a" * 64,
        "report_sha256": "b" * 64, "selector_sha256": "c" * 64,
        "order": "claim_id,requirement_id", "limit": 10, "offset": 0,
    }
    assert validate_cursor(cursor) == cursor
    for field, value in (("limit", True), ("offset", False), ("order", "other"), ("schema", "v2")):
        changed = dict(cursor, **{field: value})
        with pytest.raises(ValueError):
            validate_cursor(changed)
    with pytest.raises(ValueError, match="unknown fields"):
        validate_cursor(dict(cursor, path="/tmp/report"))


def test_prepare_citation_regenerates_and_compares_entire_report():
    packet = _packet()
    report = analyze(packet)
    citation = prepare_citation(packet, report, {"mode": "all"}, limit=7)
    assert set(citation) == {"schema", "input_sha256", "report_sha256", "selector", "order", "limit", "cursor"}
    assert citation["report_sha256"] == report["content_sha256"]

    altered = copy.deepcopy(report)
    altered["claims"][0]["value"] = True
    altered["content_sha256"] = canonical_sha256({k: v for k, v in altered.items() if k != "content_sha256"})
    with pytest.raises(ValueError, match="native analysis"):
        prepare_citation(packet, altered, {"mode": "all"})
    altered = copy.deepcopy(report)
    altered["summary"]["claim_count"] = True  # bool/int equality is not accepted
    altered["content_sha256"] = canonical_sha256({k: v for k, v in altered.items() if k != "content_sha256"})
    with pytest.raises(ValueError, match="native analysis"):
        prepare_citation(packet, altered, {"mode": "all"})


def test_cursor_must_match_citation_input_report_selector_order_and_limit():
    selector = {"mode": "requirements", "identities": [{"claim_id": "c", "requirement_id": "r"}]}
    base = _citation(selector, limit=3)
    cursor = {
        "schema": "brain-claim-review-cursor.v1", "input_sha256": base["input_sha256"],
        "report_sha256": base["report_sha256"], "selector_sha256": _selector_sha256(selector),
        "order": base["order"], "limit": 3, "offset": 0,
    }
    assert _citation(selector, limit=3, cursor=cursor)["cursor"] == cursor
    with pytest.raises(ValueError, match="context mismatch"):
        _citation(selector, limit=4, cursor=cursor)
    bad = dict(cursor, selector_sha256="d" * 64)
    with pytest.raises(ValueError, match="context mismatch"):
        _citation(selector, limit=3, cursor=bad)


def test_persisted_round_trip_and_malformed_files_are_rejected(tmp_path):
    citation = _citation({"mode": "requirements", "identities": []})
    path = tmp_path / "citation.json"
    assert write_citation(path, citation) == citation
    assert read_citation(path) == citation

    path.write_text('{"schema":"brain-claim-review-citation.v1","schema":"bad"}')
    with pytest.raises(ValueError, match="duplicate_json_key"):
        read_citation(path)
    path.write_text('{"schema":"brain-claim-review-citation.v1","x":NaN}')
    with pytest.raises(ValueError, match="nonfinite_json_number"):
        read_citation(path)
    path.write_bytes(b" " * (MAX_CITATION_BYTES + 1))
    with pytest.raises(ValueError, match="size limit"):
        read_citation(path)


def test_citation_rejects_extra_fields_wrong_types_and_cursor_rebinding():
    citation = _citation()
    for altered in (dict(citation, excerpt="claimed proof"), dict(citation, limit=True),
                    dict(citation, order="requirement_id,claim_id")):
        with pytest.raises(ValueError):
            validate_citation(altered)
