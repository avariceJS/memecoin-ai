"""Independent native claim-review oracles for future citation navigation."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from memecoin_runner import claim_review
from memecoin_runner.claim_review_contract import canonical_sha256, prepare

from claim_review_navigation_cases import hand_derived_cases, reversed_typed_packet


CASE_NAMES = tuple(hand_derived_cases())


def persist_and_read_case(case: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Persist sealed evidence and the complete native packet, then reopen it."""
    directory.mkdir(parents=True, exist_ok=True)
    packet = deepcopy(case["packet"])
    for evidence in packet["evidence"]:
        evidence_path = directory / f"evidence-{evidence['id']}.json"
        evidence_path.write_text(
            json.dumps(evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        evidence.clear()
        evidence.update(json.loads(evidence_path.read_text(encoding="utf-8")))
    packet_path = directory / "claim-review-input.json"
    packet_path.write_text(
        json.dumps(packet, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return prepare(json.loads(packet_path.read_text(encoding="utf-8")))


def persist_and_read_report(report: dict[str, Any], path: Path) -> dict[str, Any]:
    """Round-trip the native report so fixtures exercise persisted packet/report pairs."""
    path.write_text(
        json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", CASE_NAMES)
def test_persisted_sealed_packet_and_report_match_hand_derived_native_oracle(tmp_path: Path, name: str) -> None:
    case = hand_derived_cases()[name]
    original_packet = deepcopy(case["packet"])
    packet = persist_and_read_case(case, tmp_path / name)

    assert packet == original_packet
    assert packet == prepare(packet)
    report = claim_review.analyze(packet)
    persisted_report = persist_and_read_report(report, tmp_path / name / "claim-review-report.json")

    assert persisted_report == report
    assert persisted_report["schema"] == "brain-claim-review.v1"
    assert persisted_report["input_sha256"] == canonical_sha256(packet)
    assert persisted_report["summary"] == case["expected_summary"]
    assert [
        {
            "id": claim["id"],
            "disposition": claim["disposition"],
            "reasons": claim["reasons"],
            "requirements": [
                {"id": requirement["id"], "disposition": requirement["disposition"], "reasons": requirement["reasons"]}
                for requirement in claim["requirements"]
            ],
        }
        for claim in persisted_report["claims"]
    ] == case["expected_claims"]
    assert persisted_report["content_sha256"] == canonical_sha256(
        {key: value for key, value in persisted_report.items() if key != "content_sha256"}
    )


def test_duplicate_requirement_ids_are_local_to_claim_and_false_differs_from_zero(tmp_path: Path) -> None:
    case = hand_derived_cases()["local_requirement_ids_and_typed_values_reordered"]
    packet = persist_and_read_case(case, tmp_path / "typed-local-identities")
    report = claim_review.analyze(packet)

    assert [(claim["id"], claim["value"]) for claim in report["claims"]] == [("c-a", False), ("c-z", 0)]
    assert type(report["claims"][0]["value"]) is bool
    assert type(report["claims"][1]["value"]) is int
    assert [claim["requirements"][0]["id"] for claim in report["claims"]] == ["r-local", "r-local"]
    assert [claim["reasons"] for claim in report["claims"]] == [["conflicting_claims"], ["conflicting_claims"]]
    assert all(claim["requirements"][0]["disposition"] == "supported_for_review" for claim in report["claims"])


def test_reordered_source_arrays_keep_native_sorted_results_and_change_input_identity() -> None:
    original = hand_derived_cases()["local_requirement_ids_and_typed_values_reordered"]["packet"]
    reversed_packet = reversed_typed_packet()

    original_report = claim_review.analyze(original)
    reversed_report = claim_review.analyze(reversed_packet)

    assert [row["id"] for row in original_report["evidence"]] == ["e-a", "e-z"]
    assert [row["id"] for row in reversed_report["evidence"]] == ["e-a", "e-z"]
    assert [row["id"] for row in original_report["claims"]] == ["c-a", "c-z"]
    assert [row["id"] for row in reversed_report["claims"]] == ["c-a", "c-z"]
    assert original_report["summary"] == reversed_report["summary"]
    assert original_report["claims"] == reversed_report["claims"]
    assert original_report["input_sha256"] != reversed_report["input_sha256"]
    assert original_report["content_sha256"] != reversed_report["content_sha256"]
