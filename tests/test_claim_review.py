from __future__ import annotations

import json
import os
import subprocess
import sys
from copy import deepcopy
from memecoin_runner.claim_review import analyze
from memecoin_runner.claim_review_contract import canonical_sha256


def _packet(*, status: str = "supported", verification: str = "verified_from_supplied_bytes") -> dict:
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
        "id": "r1",
        "evidence_id": "e1",
        "evidence_sha256": digest,
        "evidence_schema": "synthetic-source.v1",
        "evidence_kind": "source_snapshot",
        "assertion": "complete",
        "expected_parameters": {"window": "daily"},
        "required_input_pins": [{"id": "source-a", "sha256": "a" * 64}],
        "max_age_ns": 20,
    }
    payload = {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "research reviewer", "profile": "offline synthetic", "cutoff_ns": 100},
        "evidence": [{"id": "e1", "sha256": digest, "content": content}],
        "claims": [
            {
                "id": "c1",
                "subject": "dataset-a",
                "predicate": "complete",
                "value": True,
                "requirements": [requirement],
            }
        ],
    }
    return payload


def test_supported_claim_preserves_producer_packet_and_hash_provenance() -> None:
    payload = _packet()
    original = deepcopy(payload)

    result = analyze(payload)

    claim = result["claims"][0]
    assert claim["disposition"] == "supported_for_review"
    assert claim["requirements"][0]["reasons"] == []
    evidence = result["evidence"][0]
    assert evidence["hash_verified"] is True
    assert evidence["verification_basis"] == "producer_declared_verification"
    assert evidence["content"]["support"] == {"producer_denominator": 7, "producer_known_count": 5}
    assert evidence["content"]["native"] == {"producer_output": {"kept": True}}
    assert payload == original
    assert result["content_sha256"] == canonical_sha256(
        {key: value for key, value in result.items() if key != "content_sha256"}
    )


def test_hash_mismatch_blocks_without_using_content_as_support() -> None:
    payload = _packet()
    payload["evidence"][0]["content"]["native"]["producer_output"]["kept"] = False

    result = analyze(payload)

    requirement = result["claims"][0]["requirements"][0]
    assert requirement["disposition"] == "blocked"
    assert requirement["reasons"] == ["evidence_hash_mismatch"]
    assert result["evidence"][0]["hash_verified"] is False


def test_unverified_and_unknown_assertion_is_unknown_with_stable_reasons() -> None:
    result = analyze(_packet(status="unknown", verification="declared"))

    requirement = result["claims"][0]["requirements"][0]
    assert requirement["disposition"] == "unknown"
    assert requirement["reasons"] == ["assertion_unknown", "assertion_unverified"]


def test_stale_evidence_and_missing_assertion_are_both_reported() -> None:
    payload = _packet()
    payload["evidence"][0]["content"]["parameters"]["as_of_ns"] = 70
    payload["evidence"][0]["content"]["assertions"] = []
    # Re-pin the changed, well-formed producer packet to test independent reasons.
    digest = canonical_sha256(payload["evidence"][0]["content"])
    payload["evidence"][0]["sha256"] = digest
    payload["claims"][0]["requirements"][0]["evidence_sha256"] = digest

    requirement = analyze(payload)["claims"][0]["requirements"][0]
    assert requirement["disposition"] == "blocked"
    assert requirement["reasons"] == ["evidence_stale", "assertion_missing"]


def test_conflicting_typed_values_block_all_claims_in_group() -> None:
    payload = _packet()
    second = deepcopy(payload["claims"][0])
    second["id"] = "c2"
    second["value"] = 1  # bool and integer are distinct JSON scalar types
    payload["claims"].append(second)

    result = analyze(payload)

    assert [claim["disposition"] for claim in result["claims"]] == ["blocked", "blocked"]
    assert all(claim["reasons"] == ["conflicting_claims"] for claim in result["claims"])


def test_empty_requirements_are_unknown_and_explicitly_explained() -> None:
    payload = _packet()
    payload["claims"][0]["requirements"] = []

    claim = analyze(payload)["claims"][0]

    assert claim["disposition"] == "unknown"
    assert claim["reasons"] == ["requirements_empty"]


def test_module_cli_help_and_strict_duplicate_key_rejection() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    help_run = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review", "--help"],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert help_run.returncode == 0
    assert "brain-claim-review-input.v1" in help_run.stdout

    duplicate_run = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review"],
        input='{"schema":"x","schema":"y"}',
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )
    assert duplicate_run.returncode == 2
    assert duplicate_run.stdout == ""
    assert "duplicate_json_key" in duplicate_run.stderr


def test_module_cli_emits_json_result_for_valid_input() -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    run = subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_review"],
        input=json.dumps(_packet()),
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )

    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout)["claims"][0]["disposition"] == "supported_for_review"
    assert run.stderr == ""
