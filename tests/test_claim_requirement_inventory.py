from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy

from memecoin_runner.claim_requirement_inventory import analyze
from memecoin_runner.claim_review import analyze as native_analyze
from memecoin_runner.claim_review_contract import canonical_sha256
from test_claim_review import _packet


def _add_claim(payload: dict, claim_id: str, req_id: str, *, evidence_id: str = "e1", digest: str | None = None) -> None:
    claim = deepcopy(payload["claims"][0])
    claim["id"] = claim_id
    claim["requirements"][0]["id"] = req_id
    claim["requirements"][0]["evidence_id"] = evidence_id
    if digest is not None:
        claim["requirements"][0]["evidence_sha256"] = digest
    payload["claims"].append(claim)


def test_empty_inputs_keep_native_empty_review_and_exact_counts() -> None:
    payload = {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "reviewer", "profile": "synthetic", "cutoff_ns": 1},
        "evidence": [],
        "claims": [],
    }
    result = analyze(payload)
    assert result["schema"] == "brain-claim-requirement-inventory.v1"
    assert result["kind"] == "claim_requirement_inventory"
    assert result["summary"] == {
        "claim_count": 0, "requirement_count": 0, "evidence_count": 0,
        "referenced_identity_count": 0, "affected_claim_count": 0,
        "unused_packet_count": 0, "same_id_conflict_count": 0,
    }
    assert result["native_review"]["claims"] == []


def test_claim_with_no_requirements_keeps_native_unknown_disposition() -> None:
    payload = _packet()
    payload["claims"][0]["requirements"] = []
    result = analyze(payload)
    assert result["summary"]["claim_count"] == 1
    assert result["summary"]["requirement_count"] == 0
    assert result["evidence_identities"] == []
    assert result["native_review"]["claims"][0]["disposition"] == "unknown"
    assert result["native_review"]["claims"][0]["reasons"] == ["requirements_empty"]


def test_shared_identity_counts_each_claim_once_and_keeps_native_review() -> None:
    payload = _packet()
    _add_claim(payload, "c2", "r1")  # requirement IDs are scoped to each claim
    _add_claim(payload, "c3", "r1")
    result = analyze(payload)
    item = result["evidence_identities"][0]
    assert item["references"] == [
        {"claim_id": "c1", "requirement_id": "r1"},
        {"claim_id": "c2", "requirement_id": "r1"},
        {"claim_id": "c3", "requirement_id": "r1"},
    ]
    assert item["affected_claim_count"] == 3
    assert result["summary"]["affected_claim_count"] == 3
    assert result["native_review"]["summary"]["claim_count"] == 3
    assert result["native_review"]["evidence"][0]["content"]["support"]["producer_denominator"] == 7
    assert result["content_sha256"] == canonical_sha256(
        {key: value for key, value in result.items() if key != "content_sha256"}
    )


def test_unused_packet_is_reported_without_becoming_a_reference() -> None:
    payload = _packet()
    packet = deepcopy(payload["evidence"][0])
    packet["id"] = "unused"
    payload["evidence"].append(packet)
    result = analyze(payload)
    assert result["summary"]["unused_packet_count"] == 1
    assert result["unused_packets"] == [{
        "evidence_id": "unused", "packet_declared_sha256": packet["sha256"],
        "packet_computed_sha256": packet["sha256"], "packet_hash_verified": True,
    }]


def test_same_id_with_different_declared_hashes_remains_two_identities() -> None:
    payload = _packet()
    _add_claim(payload, "c2", "r2", digest="f" * 64)
    result = analyze(payload)
    assert len(result["evidence_identities"]) == 2
    assert result["summary"]["same_id_conflict_count"] == 1
    conflict = result["same_id_conflicts"][0]
    assert conflict["evidence_id"] == "e1"
    assert conflict["declared_sha256_values"] == sorted((payload["claims"][0]["requirements"][0]["evidence_sha256"], "f" * 64))
    assert result["native_review"]["claims"][1]["requirements"][0]["reasons"] == ["evidence_hash_mismatch"]


def test_missing_packet_and_tampered_packet_are_distinguished() -> None:
    missing = _packet()
    missing["claims"][0]["requirements"][0]["evidence_id"] = "missing"
    missing_result = analyze(missing)["evidence_identities"][0]
    assert missing_result["packet_present"] is False
    assert missing_result["packet_declared_sha256"] is None
    assert missing_result["requirements"][0]["reasons"] == ["evidence_missing"]

    tampered = _packet()
    tampered["evidence"][0]["content"]["native"]["producer_output"]["kept"] = False
    tampered_result = analyze(tampered)["evidence_identities"][0]
    assert tampered_result["packet_present"] is True
    assert tampered_result["packet_hash_verified"] is False
    assert tampered_result["requirements"][0]["reasons"] == ["evidence_hash_mismatch"]


def test_multiple_native_reasons_and_independent_claim_reasons_are_preserved() -> None:
    payload = _packet()
    payload["evidence"][0]["content"]["parameters"]["as_of_ns"] = 70
    payload["evidence"][0]["content"]["assertions"] = []
    digest = canonical_sha256(payload["evidence"][0]["content"])
    payload["evidence"][0]["sha256"] = digest
    payload["claims"][0]["requirements"][0]["evidence_sha256"] = digest
    payload["claims"][0]["value"] = "left"
    _add_claim(payload, "c2", "r1")
    payload["claims"][1]["value"] = "right"

    item = analyze(payload)["evidence_identities"][0]
    assert item["requirements"][0]["reasons"] == ["evidence_stale", "assertion_missing"]
    assert item["requirements"][1]["reasons"] == ["evidence_stale", "assertion_missing"]
    assert item["requirements"][0]["disposition"] == "blocked"
    assert [claim["reasons"] for claim in analyze(payload)["native_review"]["claims"]] == [
        ["conflicting_claims"], ["conflicting_claims"],
    ]


def test_order_determinism_and_input_nonmutation() -> None:
    payload = _packet()
    _add_claim(payload, "c2", "r2")
    original = deepcopy(payload)
    first = analyze(payload)
    assert first == analyze(original)
    assert payload == original
    payload["claims"].reverse()
    payload["evidence"].reverse()
    second = analyze(payload)
    assert first["evidence_identities"] == second["evidence_identities"]
    assert first["same_id_conflicts"] == second["same_id_conflicts"]
    assert second["native_review"] == native_analyze(payload)
    assert first["native_review"]["claims"][0]["id"] == "c1"


def test_typed_conflicting_claim_values_remain_native_and_do_not_change_fanout() -> None:
    payload = _packet()
    payload["claims"][0]["value"] = True
    _add_claim(payload, "c2", "r1")
    payload["claims"][1]["value"] = 1
    result = analyze(payload)
    assert result["evidence_identities"][0]["affected_claim_count"] == 2
    assert [claim["reasons"] for claim in result["native_review"]["claims"]] == [
        ["conflicting_claims"], ["conflicting_claims"],
    ]


def test_cli_json_markdown_and_hostile_caller_text_are_safe() -> None:
    payload = _packet()
    payload["claims"][0]["id"] = "claim|<script>\ntext"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    command = [sys.executable, "-m", "memecoin_runner.claim_requirement_inventory"]
    json_run = subprocess.run(command, input=json.dumps(payload), text=True, capture_output=True, env=env, check=False)
    assert json_run.returncode == 0, json_run.stderr
    assert json.loads(json_run.stdout)["schema"] == "brain-claim-requirement-inventory.v1"
    markdown_run = subprocess.run(command + ["--format", "markdown"], input=json.dumps(payload), text=True, capture_output=True, env=env, check=False)
    assert markdown_run.returncode == 0, markdown_run.stderr
    assert "claim\\|&lt;script&gt;<br>text" in markdown_run.stdout
    assert "<script>" not in markdown_run.stdout


def test_cli_rejects_duplicate_nonfinite_and_deep_json_without_result() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    command = [sys.executable, "-m", "memecoin_runner.claim_requirement_inventory"]
    for raw, expected in (
        ('{"x":1,"x":2}', "duplicate_json_key"),
        ('{"x":NaN}', "nonfinite_json_number"),
        ('{"x":' + "[" * 100 + "0" + "]" * 100 + "}", ""),
    ):
        run = subprocess.run(command, input=raw, text=True, capture_output=True, env=env, check=False)
        assert run.returncode == 2
        assert run.stdout == ""
        assert "Traceback" not in run.stderr
        if expected:
            assert expected in run.stderr
