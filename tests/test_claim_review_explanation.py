from __future__ import annotations

import copy
import json
import os
import subprocess
import sys

from memecoin_runner.claim_review import analyze as native_analyze
from memecoin_runner.claim_review_contract import canonical_sha256
from memecoin_runner.claim_review_explanation import analyze


def packet(*, claims: list[dict] | None = None) -> dict:
    content = {
        "schema": "synthetic.v1", "kind": "synthetic",
        "parameters": {"as_of_ns": 90}, "input_pins": [],
        "assertions": [{"key": "a", "status": "supported", "verification": "verified_from_supplied_bytes"}],
        "support": {"producer_known": 1}, "limitations": ["synthetic only"], "native": {"detail": "kept"},
    }
    digest = canonical_sha256(content)
    req = {
        "id": "r1", "evidence_id": "e1", "evidence_sha256": digest,
        "evidence_schema": "synthetic.v1", "evidence_kind": "synthetic", "assertion": "a",
        "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None,
    }
    if claims is None:
        claims = [{"id": "c1", "subject": "s", "predicate": "p", "value": True, "requirements": [req]}]
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "synthetic", "profile": "test", "cutoff_ns": 100},
        "evidence": [{"id": "e1", "sha256": digest, "content": content}], "claims": claims,
    }


def claim(claim_id: str, value: object, requirements: list[dict] | None = None, **kwargs) -> dict:
    return {"id": claim_id, "subject": kwargs.get("subject", "s"), "predicate": kwargs.get("predicate", "p"),
            "value": value, "requirements": [] if requirements is None else requirements}


def test_preserves_complete_native_review_and_exact_disposition_denominators() -> None:
    source = packet()
    original = copy.deepcopy(source)
    result = analyze(source)
    assert result["review"] == native_analyze(source)
    assert result["review"]["evidence"][0]["content"]["support"] == {"producer_known": 1}
    assert result["review"]["evidence"][0]["content"]["native"] == {"detail": "kept"}
    assert result["summary"]["disposition_counts"] == {
        "supported_for_review": 1, "blocked": 0, "unknown": 0,
    }
    assert result["summary"]["claims_with_no_reason_count"] == 1
    assert source == original
    assert result == analyze(source)
    assert result["content_sha256"] == canonical_sha256(
        {key: value for key, value in result.items() if key != "content_sha256"}
    )


def test_claim_and_requirement_reasons_remain_separate_and_overlap_by_unique_claim() -> None:
    source = packet()
    first_req = source["claims"][0]["requirements"][0]
    first_req["id"] = "missing"
    first_req["evidence_id"] = "absent"
    second_req = {**first_req, "id": "also-missing"}
    source["claims"] = [
        claim("c1", True, [first_req, second_req]),
        claim("c2", 1, [first_req]),
        claim("c3", 3, []),
    ]
    result = analyze(source)
    groups = {(row["scope"], row["reason"]): row for row in result["reason_index"]}
    assert groups[("claim", "conflicting_claims")]["affected_claim_ids"] == ["c1", "c2", "c3"]
    assert groups[("claim", "requirements_empty")]["affected_claim_ids"] == ["c3"]
    missing = groups[("requirement", "evidence_missing")]
    assert missing["affected_claim_count"] == 2
    assert missing["requirement_references"] == [
        {"claim_id": "c1", "requirement_id": "also-missing"},
        {"claim_id": "c1", "requirement_id": "missing"},
        {"claim_id": "c2", "requirement_id": "missing"},
    ]
    assert result["summary"]["disposition_counts"] == {"supported_for_review": 0, "blocked": 3, "unknown": 0}
    assert result["summary"]["reason_groups_overlap"] is True
    assert result["summary"]["reason_group_counts_are_not_claim_denominators"] is True


def test_typed_conflicts_bool_int_and_int_float_and_equal_typed_values() -> None:
    source = packet()
    req = source["claims"][0]["requirements"]
    source["claims"] = [claim("b", True, req), claim("i", 1, req), claim("f", 1.0, req), claim("i2", 1, req)]
    result = analyze(source)
    assert len(result["conflicts"]) == 1
    groups = result["conflicts"][0]["values"]
    assert [(row["type"], row["value"], row["claim_ids"]) for row in groups] == [
        ("boolean", True, ["b"]), ("integer", 1, ["i", "i2"]), ("number", 1.0, ["f"]),
    ]
    assert all(claim["disposition"] == "blocked" for claim in result["review"]["claims"])
    same = packet(claims=[claim("x", 4), claim("y", 4)])
    assert analyze(same)["conflicts"] == []


def test_empty_review_and_empty_claim_requirements_are_explicit() -> None:
    empty = packet(claims=[])
    empty["evidence"] = []
    result = analyze(empty)
    assert result["review"]["claims"] == []
    assert result["reason_index"] == []
    assert result["conflicts"] == []
    assert result["summary"]["disposition_counts"] == {"supported_for_review": 0, "blocked": 0, "unknown": 0}
    no_req = analyze(packet(claims=[claim("empty", "value")]))
    assert no_req["review"]["claims"][0]["reasons"] == ["requirements_empty"]
    assert no_req["review"]["claims"][0]["disposition"] == "unknown"


def test_cli_json_and_markdown_are_real_subprocess_outputs_and_hostile_text_is_escaped() -> None:
    source = packet()
    source["claims"][0]["subject"] = "</code>\n# injected **text** `x`"
    other = copy.deepcopy(source["claims"][0])
    other["id"] = "second"
    other["value"] = False
    source["claims"].append(other)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    base = [sys.executable, "-m", "memecoin_runner.claim_review_explanation"]
    as_json = subprocess.run(base, input=json.dumps(source), text=True, capture_output=True, env=env, check=False)
    assert as_json.returncode == 0, as_json.stderr
    assert json.loads(as_json.stdout)["review"] == native_analyze(source)
    markdown = subprocess.run(base + ["--format", "markdown"], input=json.dumps(source), text=True,
                              capture_output=True, env=env, check=False)
    assert markdown.returncode == 0, markdown.stderr
    assert "&lt;/code&gt;" in markdown.stdout
    assert "injected &#42;&#42;text&#42;&#42; &#96;x&#96;" in markdown.stdout
    assert "Reason groups overlap" in markdown.stdout
    assert "does not authenticate facts" in markdown.stdout


def test_cli_rejects_duplicate_nonfinite_malformed_and_deep_json_without_result() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    command = [sys.executable, "-m", "memecoin_runner.claim_review_explanation"]
    for text in ('{"schema":"x","schema":"y"}', '{"x":NaN}', '{broken'):
        run = subprocess.run(command, input=text, text=True, capture_output=True, env=env, check=False)
        assert run.returncode == 2
        assert run.stdout == ""
        assert "Traceback" not in run.stderr
    deep = "[" * 2000 + "0" + "]" * 2000
    run = subprocess.run(command, input=deep, text=True, capture_output=True, env=env, check=False)
    assert run.returncode == 2
    assert run.stdout == ""
    assert "Traceback" not in run.stderr
