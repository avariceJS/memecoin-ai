from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys

import pytest

from memecoin_experience.workbench_journey import analyze_artifacts
from memecoin_runner import claim_review
from tests.test_workbench_artifact_fixtures import tree_sha256
from tests.workbench_artifact_fixtures import inspect_snapshot
from tests.workbench_journey_fixtures import request_for


ENTRYPOINTS = (("-m", "memecoin_experience.workbench_cli"),
               ("-m", "memecoin_experience", "offline-workbench"))


def _run(request, entry, markdown=False):
    args = [sys.executable, *entry, "--artifacts"]
    if markdown:
        args.append("--markdown")
    return subprocess.run(args, input=json.dumps(request), text=True, capture_output=True)


def test_independent_reader_facts_bind_final_packets_reports_and_unchanged_stores(tmp_path):
    request, refs = request_for(tmp_path)
    before = [(tree_sha256(r["source_store"]), tree_sha256(r["snapshot_store"])) for r in refs]
    result = analyze_artifacts(request)
    assert [(tree_sha256(r["source_store"]), tree_sha256(r["snapshot_store"])) for r in refs] == before

    for side, ref in zip(("left", "right"), refs, strict=True):
        source_rows = list(ref["source"].rows())
        snapshot_rows = inspect_snapshot(ref)
        # Derive actual finite roster and target statuses from persisted native rows.
        actual = sorted((row["pool"], row["id"], row["decision_ns"], tuple(row["target_status"]))
                        for row in snapshot_rows)
        packet = result["sides"][side]["packet"]["declaration"]
        actual_events = {row["id"] for row in source_rows if row["kind"] == "event"}
        assert actual_events == set(ref["row_ids"])
        assert len(packet["rows"]) == len(actual) * len(ref["schema"]["targets"])
        by_id = {(pool, row_id): (decision_ns, statuses) for pool, row_id, decision_ns, statuses in actual}
        status_map = {"observed": "observed", "pending": "censored", "censored": "censored",
                      "missing_future": "missing", "exact": "observed", "lower_bound": "censored",
                      "masked": "missing"}
        for packet_row in packet["rows"]:
            pool, row_id = json.loads(packet_row["decision_id"])
            decision_ns, statuses = by_id[pool, row_id]
            target_index = next(i for i, target in enumerate(ref["schema"]["targets"])
                                if target["name"] == packet_row["target"])
            assert packet_row["decision_ns"] == decision_ns
            assert packet_row["status"] == status_map.get(statuses[target_index], "unknown")
            assert packet_row["cohort"] == request["sides"][side]["cohort"]
        assert packet["axes"]["population"] == request["sides"][side]["population"]
        assert packet["axes"]["window"] == request["sides"][side]["window"]
        assert result["reports"][f"{side}.source_review"]["report"]["schema"] == "senses-source-review-v1"
        assert result["reports"][f"{side}.snapshot_evidence"]["report"]["schema"] == "brain-snapshot-evidence.v1"
        assert result["reports"][f"{side}.representation_inspection"]["report"]["lineage"]["source_truth"] == "declared_unverified"

    assert result["claim_review"]["report"] == claim_review.analyze(result["claim_review"]["request"])
    assert result["claim_review"]["report"]["evidence"][0]["verification_basis"] == "producer_declared_verification"
    assert "population" in " ".join(result["limitations"])


def test_two_pass_metadata_pin_does_not_verify_arbitrary_predicate_or_accept_stale_pin(tmp_path):
    request, _ = request_for(tmp_path)
    first = analyze_artifacts(request)
    evidence = first["claim_review"]["request"]["evidence"][0]
    claim = {"id": "declared", "subject": "caller subject", "predicate": "arbitrary predicate",
             "value": True, "requirements": [{"id": "req", "evidence_id": "comparison",
             "evidence_sha256": evidence["sha256"], "evidence_schema": evidence["content"]["schema"],
             "evidence_kind": evidence["content"]["kind"], "assertion": "comparable_for_review",
             "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None}]}
    second_request = copy.deepcopy(request)
    second_request["claims"] = [claim]
    second = analyze_artifacts(second_request)
    assert second["claim_review"]["request"]["claims"] == [claim]
    assert second["claim_review"]["report"] == claim_review.analyze(second["claim_review"]["request"])
    assert "claim definitions remain caller declarations" in " ".join(second["limitations"])
    stale = copy.deepcopy(second_request)
    stale["claims"][0]["requirements"][0]["evidence_sha256"] = "0" * 64
    report = analyze_artifacts(stale)["claim_review"]["report"]
    assert report["claims"][0]["disposition"] in {"blocked", "unknown"}


@pytest.mark.parametrize("entry", ENTRYPOINTS)
@pytest.mark.parametrize("markdown", [False, True])
def test_cli_mandatory_source_failure_is_bounded_no_stdout_and_never_mutates_artifacts(tmp_path, entry, markdown):
    request, refs = request_for(tmp_path)
    before = [(tree_sha256(r["source_store"]), tree_sha256(r["snapshot_store"])) for r in refs]
    request["sides"]["left"]["source_request"]["source"]["pin"] = "0" * 64
    failed = _run(request, entry, markdown)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.startswith("workbench_") and len(failed.stderr.encode()) <= 96
    assert [(tree_sha256(r["source_store"]), tree_sha256(r["snapshot_store"])) for r in refs] == before


def test_fresh_replay_expected_reports_are_exact_and_nested_tampering_fails(tmp_path):
    request, refs = request_for(tmp_path)
    initial = analyze_artifacts(request)
    replay = copy.deepcopy(request)
    replay["expected_reports"] = {key: copy.deepcopy(value["report"]) for key, value in initial["reports"].items()}
    repeated = analyze_artifacts(replay)
    assert repeated["status"] == initial["status"]
    corrupt = copy.deepcopy(replay)
    corrupt["expected_reports"]["right.snapshot_evidence"]["rows"][0]["status"] = "tampered"
    with pytest.raises(ValueError, match="workbench_expected_report_mismatch"):
        analyze_artifacts(corrupt)
    assert all(tree_sha256(r["source_store"]) and tree_sha256(r["snapshot_store"]) for r in refs)
