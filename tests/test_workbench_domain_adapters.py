from __future__ import annotations

import copy
import hashlib
import json

import pytest

from memecoin_experience import workbench_adapters
from memecoin_experience.workbench_adapters import run_adapter
from memecoin_runner import claim_review, evidence_comparability
from memecoin_runner.claim_review_contract import canonical_sha256
from memecoin_runner.evidence_packet import canonical_json
from linked_claim_review_cases import linked_claim_case, persist_and_read_case

H = "a" * 64


def _axes(**changes):
    axes = {
        "population": {"id": "all", "definition_sha256": H},
        "window": {"start_ns": 0, "end_ns": 100},
        "targets": [{"id": "return", "definition_sha256": H, "horizon_ns": 10}],
        "representation": {"profile": "raw-v1", "schema_sha256": H, "mask_semantics": "observed-only"},
        "clock": {"unit": "ns", "basis": "event", "availability": "known"},
    }
    axes.update(changes)
    return axes


def _declaration(*rows, complete=True, axes=None):
    return {"axes": axes or _axes(), "roster_complete": complete, "rows": list(rows), "declared_counts": None}


def _row(identity, status="observed", *, cohort="c", at=10, target="return"):
    return {"decision_id": identity, "cohort": cohort, "target": target, "decision_ns": at, "status": status}


def _packet(packet_id, declaration, *, byte_bound=True):
    input_text = '{"declared":true}'
    input_hash = hashlib.sha256(input_text.encode()).hexdigest()
    artifact = {"schema": "brain-evidence-packet.v1", "input_sha256": input_hash,
                "declaration": declaration}
    artifact_text = canonical_json(artifact).decode()
    return {
        "packet_id": packet_id,
        "artifact": {"sha256": hashlib.sha256(artifact_text.encode()).hexdigest(),
                     "json_text": artifact_text if byte_bound else None},
        "input": {"sha256": input_hash, "json_text": input_text if byte_bound else None},
        "declaration": declaration,
    }


def _comparison(left, right):
    return {"schema": "brain-evidence-comparison-input.v1",
            "parameters": {"role": "offline_review", "cutoff_ns": None},
            "left": left, "right": right}


def _claim_payload(*, status="supported", verification="verified_from_supplied_bytes",
                   as_of=90, include_evidence=True, include_assertion=True):
    content = {
        "schema": "synthetic-evaluation.v1", "kind": "evaluation",
        "parameters": {"as_of_ns": as_of, "profile": "sealed-synthetic"},
        "input_pins": [{"id": "source", "sha256": H}],
        "assertions": ([{"key": "complete", "status": status, "verification": verification}]
                       if include_assertion else []),
        "support": {"denominator": 3, "observed": 2, "censored": 1},
        "limitations": ["Synthetic declaration only."],
        "native": {"parameters": {"window": [1, 2]}, "producer_detail": [1, {"x": True}]},
    }
    digest = canonical_sha256(content)
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "offline reviewer", "profile": "sealed-synthetic", "cutoff_ns": 100},
        "evidence": ([{"id": "ev", "sha256": digest, "content": content}] if include_evidence else []),
        "claims": [{"id": "claim", "subject": "fixture", "predicate": "complete", "value": True,
                    "requirements": [{
                        "id": "r", "evidence_id": "ev", "evidence_sha256": digest,
                        "evidence_schema": "synthetic-evaluation.v1", "evidence_kind": "evaluation",
                        "assertion": "complete", "expected_parameters": {"profile": "sealed-synthetic"},
                        "required_input_pins": [{"id": "source", "sha256": H}], "max_age_ns": 20,
                    }]}],
    }


@pytest.mark.parametrize("adapter,payload,producer", [
    ("evidence_comparability",
     _comparison(_packet("L", _declaration(_row("d"))), _packet("R", _declaration(_row("d")))),
     evidence_comparability.analyze),
    ("claim_review", _claim_payload(), claim_review.analyze),
])
def test_native_adapters_keep_complete_report_and_independent_hashes(adapter, payload, producer):
    original = copy.deepcopy(payload)
    direct = producer(copy.deepcopy(payload))
    result = run_adapter(adapter, payload, {})
    assert result["report"] == direct
    assert payload == original
    assert result["producer_version"] in {"evidence-comparability.v1", "claim-review.v1"}
    assert result["report"]["input_sha256"] == hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    content = dict(result["report"])
    expected = content.pop("content_sha256")
    assert expected == hashlib.sha256(json.dumps(
        content, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False).encode()).hexdigest()


def test_comparability_preserves_mismatch_empty_unknown_and_declared_pin_states():
    left = _declaration(_row("shared"), _row("c", "censored"))
    right_axes = _axes(population={"id": "subset", "definition_sha256": H},
                       window={"start_ns": 0, "end_ns": 99},
                       representation={"profile": "other", "schema_sha256": H, "mask_semantics": "observed-only"},
                       targets=[{"id": "other", "definition_sha256": H, "horizon_ns": 10}])
    right = _declaration(_row("other", "unknown", target="other"), complete=False, axes=right_axes)
    payload = _comparison(_packet("L", left, byte_bound=False), _packet("R", right))
    before = copy.deepcopy(payload)
    report = run_adapter("evidence_comparability", payload, {})["report"]
    direct = evidence_comparability.analyze(before)
    assert report == direct
    assert report["status"] == "incompatible"
    assert {item["reason"] for item in report["axes"] if item["status"] == "incompatible"} >= {
        "population_mismatch", "window_mismatch", "targets_mismatch", "representation_mismatch"}
    assert report["support"]["summary"]["unknown_count"] == 2
    assert "artifact_asserted_left" in report["reasons"]
    assert report["packets"]["left"]["declaration"] == direct["packets"]["left"]["declaration"]
    assert payload == before
    empty = _declaration()
    empty_report = run_adapter("evidence_comparability", _comparison(_packet("L", empty), _packet("R", empty)), {})["report"]
    assert empty_report["status"] == "unknown"
    assert "no_common_observed_support" in empty_report["reasons"]


@pytest.mark.parametrize(
    "kwargs,disposition,reasons",
    [
        ({}, "supported_for_review", []),
        ({"as_of": 70}, "blocked", ["evidence_stale"]),
        ({"include_evidence": False}, "unknown", ["evidence_missing"]),
        ({"verification": "declared"}, "unknown", ["assertion_unverified"]),
        ({"status": "unknown", "verification": "declared"}, "unknown",
         ["assertion_unknown", "assertion_unverified"]),
        ({"status": "unsupported"}, "blocked", ["assertion_unsupported"]),
        ({"status": "contradicted"}, "blocked", ["assertion_contradicted"]),
        ({"include_assertion": False}, "unknown", ["assertion_missing"]),
    ],
)
def test_claim_review_real_declarations_remain_distinct(kwargs, disposition, reasons):
    payload = _claim_payload(**kwargs)
    before = copy.deepcopy(payload)
    report = run_adapter("claim_review", payload, {})["report"]
    assert report == claim_review.analyze(before)
    assert report["claims"][0]["disposition"] == disposition
    assert report["claims"][0]["requirements"][0]["reasons"] == reasons
    assert report["evidence"][0]["content"]["native"]["parameters"] == {"window": [1, 2]} if payload["evidence"] else True
    assert report["limitations"][1].startswith("Verification values are producer-declared")
    assert payload == before
    if kwargs.get("verification") == "verified_from_supplied_bytes":
        assert report["evidence"][0]["verification_basis"] == "producer_declared_verification"


def test_linked_claim_domain_adapter_consumes_reopened_sealed_input(tmp_path):
    case = linked_claim_case("unsupported_prerequisite")
    reopened_review_input = persist_and_read_case(case, tmp_path / "linked-claim")
    payload = {
        "review_input": reopened_review_input,
        "prerequisites": copy.deepcopy(case["prerequisites"]),
    }
    before = copy.deepcopy(payload)

    wrapped = run_adapter("claim_linked_review", payload, {})
    report = wrapped["report"]
    claims = {item["claim_id"]: item for item in report["claims"]}

    assert wrapped["producer"] == "memecoin_runner.claim_linked_review"
    assert wrapped["producer_version"] == "claim-linked-review.v1"
    assert report["input_sha256"] == canonical_sha256(payload)
    assert report["summary"] == {
        "requested_claim_count": 2,
        "reviewed_claim_count": 2,
        "resolved_closure_count": 0,
        "unresolved_closure_count": 2,
        "denominator_state": "known",
        "native_evidence_count": 2,
        "native_requirement_count": 2,
        "native_disposition_counts": {
            "supported_for_review": 1,
            "blocked": 1,
            "unknown": 0,
        },
        "shared_evidence_identity_count": 0,
        "shared_evidence_is_counted_once": True,
    }
    assert claims["target"]["native_disposition"] == "supported_for_review"
    assert claims["target"]["prerequisite_closure"] == "unresolved"
    assert claims["target"]["unresolved_prerequisite_ids"] == ["prerequisite"]
    assert claims["prerequisite"]["native_disposition"] == "blocked"
    assert report["bound_review"]["native_result"]["summary"]["requirement_count"] == 2
    assert report["bound_review"]["native_result"]["summary"]["evidence_count"] == 2
    assert payload == before


@pytest.mark.parametrize("adapter,payload", [
    ("evidence_comparability", _comparison(_packet("L", _declaration(_row("d"))), _packet("R", _declaration(_row("d"))))),
    ("claim_review", _claim_payload()),
])
def test_native_adapter_rejects_wrong_pins_schema_kind_and_producer_mutation(monkeypatch, adapter, payload):
    table = workbench_adapters._NATIVE_ADAPTERS
    original = table[adapter]
    producer, name, version, schema, kind = original

    def altered(field, value):
        def fake(data):
            output = producer(data)
            output[field] = value
            if field != "content_sha256":
                output["content_sha256"] = hashlib.sha256(
                    json.dumps({k: v for k, v in output.items() if k != "content_sha256"},
                        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
                ).hexdigest()
            return output
        return fake

    cases = [("input_sha256", "0" * 64, "workbench_adapter_input_hash_mismatch"),
             ("schema", "wrong.v1", "workbench_adapter_report"),
             ("kind", "wrong", "workbench_adapter_report"),
             ("content_sha256", "0" * 64, "workbench_adapter_content_hash_mismatch")]
    for field, value, code in cases:
        monkeypatch.setitem(table, adapter, (altered(field, value), name, version, schema, kind))
        with pytest.raises(ValueError, match=f"^{code}$"):
            run_adapter(adapter, copy.deepcopy(payload), {})

    def mutating(data):
        output = producer(data)
        data["schema"] = "mutated"
        return output

    monkeypatch.setitem(table, adapter, (mutating, name, version, schema, kind))
    with pytest.raises(ValueError, match="^workbench_adapter_input_mutated$"):
        run_adapter(adapter, copy.deepcopy(payload), {})
