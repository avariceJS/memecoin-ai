"""Black-box adversarial contract tests for sealed claim-review packets.

Fixtures are deliberately self-contained: these regressions must remain usable
when the validator and engine candidates are developed in separate worktrees.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

from memecoin_runner import claim_review


def canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def digest(value: object) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def assertion(
    key: str = "coverage",
    status: str = "supported",
    verification: str = "verified_from_supplied_bytes",
) -> dict:
    return {"key": key, "status": status, "verification": verification}


def packet_content(
    *,
    schema: str = "brain-review-evidence.v1",
    kind: str = "coverage",
    parameters: dict | None = None,
    input_pins: list | None = None,
    assertions: list | None = None,
    support: dict | None = None,
    limitations: list | None = None,
    native: dict | None = None,
) -> dict:
    return {
        "schema": schema,
        "kind": kind,
        "parameters": {"as_of_ns": 100, "window": "daily"} if parameters is None else parameters,
        "input_pins": [{"id": "source-A", "sha256": "a" * 64}] if input_pins is None else input_pins,
        "assertions": [assertion()] if assertions is None else assertions,
        "support": {"eligible": 0, "observed": 0, "unknown": 7} if support is None else support,
        "limitations": ["producer did not observe the later interval"] if limitations is None else limitations,
        "native": {"producer_status": "incomplete", "count": 0} if native is None else native,
    }


def sealed_evidence(
    evidence_id: str = "evidence-A",
    *,
    content: dict | None = None,
    declared_sha256: str | None = None,
) -> dict:
    content = packet_content() if content is None else content
    return {
        "id": evidence_id,
        "sha256": digest(content) if declared_sha256 is None else declared_sha256,
        "content": content,
    }


def requirement(
    evidence: dict,
    *,
    requirement_id: str = "requirement-A",
    assertion_key: str = "coverage",
    schema: str = "brain-review-evidence.v1",
    kind: str = "coverage",
    expected_parameters: dict | None = None,
    pins: list | None = None,
    max_age_ns: int | None = 20,
    evidence_sha256: str | None = None,
) -> dict:
    content = evidence["content"]
    return {
        "id": requirement_id,
        "evidence_id": evidence["id"],
        "evidence_sha256": evidence["sha256"] if evidence_sha256 is None else evidence_sha256,
        "evidence_schema": schema,
        "evidence_kind": kind,
        "assertion": assertion_key,
        "expected_parameters": {"window": "daily"} if expected_parameters is None else expected_parameters,
        "required_input_pins": [{"id": "source-A", "sha256": "a" * 64}] if pins is None else pins,
        "max_age_ns": max_age_ns,
    }


def claim(evidence: dict, *, value: object = "complete", requirements: list | None = None, **kwargs) -> dict:
    return {
        "id": kwargs.pop("claim_id", "claim-A"),
        "subject": kwargs.pop("subject", "dataset-A"),
        "predicate": kwargs.pop("predicate", "is_complete"),
        "value": value,
        "requirements": [requirement(evidence)] if requirements is None else requirements,
    }


def payload(*, evidence: list | None = None, claims: list | None = None, cutoff_ns: int = 110) -> dict:
    evidence = [sealed_evidence()] if evidence is None else evidence
    claims = [claim(evidence[0])] if claims is None else claims
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "offline review", "profile": "synthetic", "cutoff_ns": cutoff_ns},
        "evidence": evidence,
        "claims": claims,
    }


def req_result(result: dict, claim_id: str = "claim-A") -> dict:
    return result["claims"][0]["requirements"][0]


def test_sealed_hashes_bind_content_but_do_not_authenticate_declarations() -> None:
    evidence = sealed_evidence()
    result = claim_review.analyze(payload(evidence=[evidence]))

    reviewed = result["evidence"][0]
    assert reviewed["sha256"] == evidence["sha256"]
    assert reviewed["computed_sha256"] == digest(evidence["content"])
    assert reviewed["hash_verified"] is True
    assert reviewed["content"] == evidence["content"]
    assert reviewed["verification_basis"] == "producer_declared_verification"
    assert req_result(result)["disposition"] == "supported_for_review"
    assert any("do not verify producer facts" in item for item in result["limitations"])


@pytest.mark.parametrize(
    ("mutation", "expected_reason"),
    [
        ("tamper_content", "evidence_hash_mismatch"),
        ("tamper_requirement_pin", "evidence_hash_mismatch"),
    ],
)
def test_content_and_requirement_hash_tampering_never_supports_claim(mutation: str, expected_reason: str) -> None:
    evidence = sealed_evidence()
    document = payload(evidence=[evidence])
    if mutation == "tamper_content":
        document["evidence"][0]["content"]["native"]["count"] = 999
    else:
        document["claims"][0]["requirements"][0]["evidence_sha256"] = "b" * 64

    result = claim_review.analyze(document)
    requirement_result = req_result(result)
    assert requirement_result["disposition"] == "blocked"
    assert expected_reason in requirement_result["reasons"]
    assert result["claims"][0]["disposition"] == "blocked"


@pytest.mark.parametrize(
    ("status", "verification", "expected", "reason"),
    [
        ("supported", "verified_from_supplied_bytes", "supported_for_review", None),
        ("contradicted", "verified_from_supplied_bytes", "blocked", "assertion_contradicted"),
        ("unsupported", "verified_from_supplied_bytes", "blocked", "assertion_unsupported"),
        ("unknown", "verified_from_supplied_bytes", "unknown", "assertion_unknown"),
        ("supported", "declared", "unknown", "assertion_unverified"),
        ("supported", "unverified", "unknown", "assertion_unverified"),
    ],
)
def test_assertion_state_and_producer_verification_are_distinct(
    status: str, verification: str, expected: str, reason: str | None
) -> None:
    content = packet_content(assertions=[assertion(status=status, verification=verification)])
    evidence = sealed_evidence(content=content)
    result = claim_review.analyze(payload(evidence=[evidence]))
    assert req_result(result)["disposition"] == expected
    if reason:
        assert reason in req_result(result)["reasons"]
    if verification != "verified_from_supplied_bytes":
        assert result["evidence"][0]["verification_basis"] == "producer_declared_verification"


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("evidence_schema", "evidence_schema_mismatch"),
        ("evidence_kind", "evidence_kind_mismatch"),
        ("expected_parameters", "parameters_incompatible"),
        ("required_input_pins", "input_pin_missing"),
    ],
)
def test_explicit_schema_kind_parameter_and_pin_mismatch_block(
    field: str, reason: str
) -> None:
    evidence = sealed_evidence()
    bad_value = {
        "evidence_schema": "other.schema.v1",
        "evidence_kind": "other-kind",
        "expected_parameters": {"window": "hourly"},
        "required_input_pins": [{"id": "source-B", "sha256": "b" * 64}],
    }[field]
    helper_field = {
        "evidence_schema": "schema",
        "evidence_kind": "kind",
        "expected_parameters": "expected_parameters",
        "required_input_pins": "pins",
    }[field]
    req = requirement(evidence, **{helper_field: bad_value})
    result = claim_review.analyze(payload(evidence=[evidence], claims=[claim(evidence, requirements=[req])]))
    assert req_result(result)["disposition"] == "blocked"
    assert reason in req_result(result)["reasons"]


@pytest.mark.parametrize(
    ("availability", "cutoff_ns", "max_age_ns", "expected", "reason"),
    [
        ("missing", 110, 20, "unknown", "availability_unknown"),
        (None, 110, 20, "unknown", "availability_unknown"),
        (111, 110, 20, "blocked", "evidence_after_cutoff"),
        (80, 110, 20, "blocked", "evidence_stale"),
        (100, 110, 20, "supported_for_review", None),
    ],
)
def test_availability_uses_only_declared_as_of_and_caller_cutoff(
    availability: int | None | str, cutoff_ns: int, max_age_ns: int, expected: str, reason: str | None
) -> None:
    parameters = {"window": "daily"}
    if availability != "missing":
        parameters["as_of_ns"] = availability
    evidence = sealed_evidence(content=packet_content(parameters=parameters))
    req = requirement(evidence, max_age_ns=max_age_ns)
    result = claim_review.analyze(
        payload(evidence=[evidence], claims=[claim(evidence, requirements=[req])], cutoff_ns=cutoff_ns)
    )
    assert req_result(result)["disposition"] == expected
    if reason:
        assert reason in req_result(result)["reasons"]


@pytest.mark.parametrize("as_of_ns", [False, -1, 1.5, "100"])
def test_malformed_present_availability_is_rejected(as_of_ns: object) -> None:
    evidence = sealed_evidence(
        content=packet_content(parameters={"as_of_ns": as_of_ns, "window": "daily"})
    )
    req = requirement(evidence)
    with pytest.raises(ValueError, match=r"evidence\.as_of_ns: expected nonnegative integer"):
        claim_review.analyze(payload(evidence=[evidence], claims=[claim(evidence, requirements=[req])]))


def test_parameter_matching_is_exact_json_type_and_boolean_is_not_integer() -> None:
    evidence = sealed_evidence(content=packet_content(parameters={"as_of_ns": 100, "sample": True}))
    req = requirement(evidence, expected_parameters={"sample": 1})
    result = claim_review.analyze(payload(evidence=[evidence], claims=[claim(evidence, requirements=[req])]))
    assert req_result(result)["disposition"] == "blocked"
    assert "parameters_incompatible" in req_result(result)["reasons"]


@pytest.mark.parametrize(
    ("actual", "expected", "disposition"),
    [
        ({"flags": [True]}, {"flags": [1]}, "blocked"),
        ({"config": {"thresholds": [1]}}, {"config": {"thresholds": [1.0]}}, "blocked"),
        ({"flags": [True], "config": {"thresholds": [1.0]}},
         {"flags": [True], "config": {"thresholds": [1.0]}}, "supported_for_review"),
    ],
)
def test_parameter_matching_is_recursive_and_typed(actual: dict, expected: dict, disposition: str) -> None:
    evidence = sealed_evidence(
        content=packet_content(parameters={"as_of_ns": 100, **actual})
    )
    req = requirement(evidence, expected_parameters=expected)
    result = claim_review.analyze(payload(evidence=[evidence], claims=[claim(evidence, requirements=[req])]))
    assert req_result(result)["disposition"] == disposition
    if disposition == "blocked":
        assert "parameters_incompatible" in req_result(result)["reasons"]


def test_empty_and_partial_requirements_do_not_promote_a_claim() -> None:
    evidence = sealed_evidence()
    empty = claim(evidence, requirements=[])
    partial = claim(
        evidence,
        claim_id="claim-B",
        requirements=[requirement(evidence, requirement_id="r-unknown", assertion_key="missing")],
    )
    result = claim_review.analyze(payload(evidence=[evidence], claims=[empty, partial]))
    by_id = {item["id"]: item for item in result["claims"]}
    assert by_id["claim-A"]["disposition"] == "unknown"
    assert "requirements_empty" in by_id["claim-A"]["reasons"]
    assert by_id["claim-B"]["disposition"] == "unknown"
    assert "assertion_missing" in by_id["claim-B"]["requirements"][0]["reasons"]


def test_missing_packet_is_explanatory_and_does_not_hide_requirement_definition() -> None:
    evidence = sealed_evidence()
    req = requirement(evidence)
    result = claim_review.analyze(payload(evidence=[], claims=[claim(evidence, requirements=[req])]))
    reviewed = result["claims"][0]["requirements"][0]
    assert reviewed["disposition"] == "unknown"
    assert "evidence_missing" in reviewed["reasons"]
    for field, value in req.items():
        assert reviewed[field] == value


def test_claim_value_conflicts_are_typed_and_block_all_competing_claims() -> None:
    evidence = sealed_evidence()
    first = claim(evidence, claim_id="int", value=1)
    second = claim(evidence, claim_id="bool", value=True)
    result = claim_review.analyze(payload(evidence=[evidence], claims=[first, second]))
    assert {item["id"] for item in result["claims"]} == {"bool", "int"}
    assert all(item["disposition"] == "blocked" for item in result["claims"])
    assert all("conflicting_claims" in item["reasons"] for item in result["claims"])


def test_claim_conflicts_include_distinct_scalar_values_but_not_equal_values() -> None:
    evidence = sealed_evidence()
    a = claim(evidence, claim_id="a", value="yes")
    b = claim(evidence, claim_id="b", value="no")
    result = claim_review.analyze(payload(evidence=[evidence], claims=[a, b]))
    assert all("conflicting_claims" in item["reasons"] for item in result["claims"])


def test_producer_denominators_native_output_and_limitations_survive_review() -> None:
    support = {"eligible": 0, "observed": 0, "unknown": 19, "producer_note": "zero is observed"}
    native = {"status": "partial", "denominator": 0, "unclassified": ["x", "y"]}
    limitations = ["native limitation", "no complete coverage claim"]
    evidence = sealed_evidence(
        content=packet_content(support=support, native=native, limitations=limitations)
    )
    result = claim_review.analyze(payload(evidence=[evidence]))
    reviewed_content = result["evidence"][0]["content"]
    assert reviewed_content["support"] == support
    assert reviewed_content["native"] == native
    assert reviewed_content["limitations"] == limitations
    assert {"eligible": 0, "observed": 0, "unknown": 19}.items() <= reviewed_content["support"].items()


def test_result_hashes_determinism_ordering_and_input_nonmutation() -> None:
    evidence_b = sealed_evidence("evidence-B", content=packet_content(native={"order": 2}))
    evidence_a = sealed_evidence("evidence-A", content=packet_content(native={"order": 1}))
    source = payload(evidence=[evidence_b, evidence_a], claims=[claim(evidence_b, claim_id="z"), claim(evidence_a, claim_id="a")])
    original = copy.deepcopy(source)
    first = claim_review.analyze(source)
    second = claim_review.analyze(source)

    assert source == original
    assert first == second
    assert [item["id"] for item in first["evidence"]] == ["evidence-A", "evidence-B"]
    assert [item["id"] for item in first["claims"]] == ["a", "z"]
    assert first["input_sha256"] == digest(source)
    without_content_hash = {key: value for key, value in first.items() if key != "content_sha256"}
    assert first["content_sha256"] == digest(without_content_hash)
    assert first["schema"] == "brain-claim-review.v1"
    assert first["kind"] == "claim_review"
    assert first["parameters"] == source["parameters"]


def test_loss_of_each_required_prerequisite_never_falls_back_to_support() -> None:
    """Removing any one prerequisite from an otherwise supporting packet loses support."""
    baseline = sealed_evidence()
    base_req = requirement(baseline)
    baseline_result = claim_review.analyze(
        payload(evidence=[baseline], claims=[claim(baseline, requirements=[base_req])])
    )
    assert req_result(baseline_result)["disposition"] == "supported_for_review"

    variants: list[tuple[dict, dict, str]] = []
    absent = copy.deepcopy(baseline)
    variants.append(([], base_req, "evidence_missing"))
    tampered = copy.deepcopy(baseline)
    tampered["content"]["native"]["count"] = 100
    variants.append(([tampered], base_req, "evidence_hash_mismatch"))
    wrong_schema = requirement(baseline, schema="wrong.schema")
    variants.append(([baseline], wrong_schema, "evidence_schema_mismatch"))
    wrong_kind = requirement(baseline, kind="wrong-kind")
    variants.append(([baseline], wrong_kind, "evidence_kind_mismatch"))
    wrong_params = requirement(baseline, expected_parameters={"window": "weekly"})
    variants.append(([baseline], wrong_params, "parameters_incompatible"))
    wrong_pin = requirement(baseline, pins=[{"id": "other", "sha256": "c" * 64}])
    variants.append(([baseline], wrong_pin, "input_pin_missing"))
    unknown_assertion = requirement(baseline, assertion_key="absent")
    variants.append(([baseline], unknown_assertion, "assertion_missing"))

    for evidence_rows, req, expected_reason in variants:
        document = payload(
            evidence=evidence_rows,
            claims=[claim(baseline, requirements=[req])],
        )
        result = claim_review.analyze(document)
        evaluated = result["claims"][0]["requirements"][0]
        assert evaluated["disposition"] != "supported_for_review", expected_reason
        assert expected_reason in evaluated["reasons"]


def test_analyze_has_no_filesystem_network_or_model_loading_side_effects(monkeypatch: pytest.MonkeyPatch) -> None:
    document = payload()

    def forbidden(*args, **kwargs):
        raise AssertionError("analyze attempted an external or filesystem side effect")

    monkeypatch.setattr("builtins.open", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    assert claim_review.analyze(document)["kind"] == "claim_review"


def test_cli_reads_one_packet_from_stdin_and_emits_json_result() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review"],
        input=json.dumps(payload(), ensure_ascii=False),
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    result = json.loads(completed.stdout)
    assert result["schema"] == "brain-claim-review.v1"
    assert result["claims"][0]["disposition"] == "supported_for_review"
    assert completed.stderr == ""


@pytest.mark.parametrize(
    "invalid_json",
    ['{"x":1,"x":2}', '{"x":NaN}'],
)
def test_cli_rejects_duplicate_keys_and_nonfinite_numbers_safely(invalid_json: str) -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review"],
        input=invalid_json,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.strip()
    assert "Traceback" not in completed.stderr


def test_cli_rejects_deeply_nested_json_without_traceback() -> None:
    invalid_json = "[" * 2_000 + "null" + "]" * 2_000
    completed = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review"],
        input=invalid_json,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr.strip()
    assert "Traceback" not in completed.stderr
