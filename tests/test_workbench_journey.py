from __future__ import annotations

import copy
import hashlib
import json
import shutil

import pytest

from memecoin_experience import snapshot_evidence, source_review, split_review
from memecoin_experience import observations, sparse
from memecoin_experience.observations import Source
from memecoin_experience.storage import Snapshot, atomic_json, digest
from memecoin_experience.workbench_journey import analyze_artifacts
from memecoin_runner import claim_review, evidence_comparability
from tests.test_workbench_artifact_fixtures import tree_sha256
from tests.experience_sealed_fixtures import review_for, references
from tests.workbench_artifact_fixtures import CUTOFF, build_artifact, build_candle_artifact, build_status_artifact, PROFILES


H = lambda value: hashlib.sha256(value.encode()).hexdigest()


def _source_request(ref):
    cutoff = ref.get("cutoff_ns", CUTOFF)
    return {
        "schema": "senses-source-review-request-v1",
        "source": {"store": str(ref["source_store"]), "pin": ref["source_pin"], "role": ref["role"]},
        "parameters": {
            "cutoff_ns": cutoff, "profile": ref.get("profile"), "entities": None,
            "streams": None, "start_ns": None, "end_ns": None,
        },
    }


def _side(ref, *, mandatory=True, cohort="fixture", population_id="fixture-population", window=None):
    snapshot = ref["snapshot"]
    cutoff = ref.get("cutoff_ns", CUTOFF)
    inspection = {
        "store": str(ref["snapshot_store"]),
        "snapshot_pin": ref["snapshot_pin"],
        "expected_schema": ref["schema"],
    }
    if ref.get("profile") is not None:
        inspection.update(expected_profile=ref["profile"], source_store=str(ref["source_store"]))
    side = {
        "mandatory": mandatory,
        "source_request": _source_request(ref),
        "snapshot_ref": references(ref["source"], snapshot),
        "inspection": inspection,
        "review": review_for(snapshot),
        "population": {"id": population_id, "definition_sha256": H(population_id)},
        "window": window or {"start_ns": 0, "end_ns": cutoff},
        "cohort": cohort,
    }
    side["snapshot_ref"]["role"] = ref["role"]
    for source_ref in side["snapshot_ref"]["sources"]:
        source_ref["role"] = ref["role"]
    return side


def _request(tmp_path, *, mandatory=True):
    left = build_artifact(tmp_path / "left")
    right = build_artifact(tmp_path / "right")
    return {
        "schema": "brain-offline-workbench-artifact-request.v1",
        "parameters": {"role": "offline_review", "profile": "sealed-synthetic", "cutoff_ns": CUTOFF},
        "sides": {
            "left": _side(left, mandatory=mandatory, cohort="left"),
            "right": _side(right, mandatory=mandatory, cohort="right"),
        },
        "claims": [],
    }, (left, right)


def _request_for_refs(left, right, *, profile, cutoff):
    return {
        "schema": "brain-offline-workbench-artifact-request.v1",
        "parameters": {"role": "offline_review", "profile": profile, "cutoff_ns": cutoff},
        "sides": {"left": _side(left, cohort="left"), "right": _side(right, cohort="right")},
        "claims": [],
    }


def _single_entity_candle(ref, root):
    """Keep one real entity so the native snapshot roster has unique row IDs."""
    root.mkdir(parents=True, exist_ok=True)
    rows = [row for row in ref["source"].rows() if row.get("entity", "").endswith("touching")]
    source_store, snapshot_store = root / "source", root / "snapshot"
    source_pin = observations.publish(
        source_store, rows, schema=ref["source"].schema, cutoff=ref["cutoff_ns"],
        sources=ref["source"].manifest["binding"].get("sources", []),
    )
    source = Source(source_store, source_pin, role="train")
    built = sparse.materialize(source_store, source_pin, snapshot_store,
        plan=ref["plan"], role="train", chunk=2, profile=ref["profile"])
    schema = sparse.schema(source, ref["plan"])
    snapshot = Snapshot(snapshot_store, built["snapshot"], expected_schema=schema)
    return {
        "source_store": source_store, "source_pin": source_pin,
        "snapshot_store": snapshot_store, "snapshot_pin": snapshot.pin,
        "schema": schema, "role": "train", "cutoff_ns": ref["cutoff_ns"],
        "profile": ref["profile"], "source": source, "snapshot": snapshot,
    }


def _native_bundle(request):
    return analyze_artifacts(request)


def test_real_artifact_journey_preserves_native_reports_and_exact_derived_packets(tmp_path):
    request, refs = _request(tmp_path)
    original = copy.deepcopy(request)
    tree_before = [(tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"])) for ref in refs]
    result = _native_bundle(request)
    assert request == original
    assert result["schema"] == "brain-offline-workbench-artifact-bundle.v1"
    assert result["status"] == "complete"
    assert set(result["reports"]) == {
        "left.source_review", "left.snapshot_evidence", "left.split_snapshot_review",
        "left.representation_inspection", "right.source_review", "right.snapshot_evidence",
        "right.split_snapshot_review", "right.representation_inspection",
        "representation_compatibility", "evidence_comparability", "claim_review",
    }
    assert result["reports"]["left.source_review"]["report"] == source_review.inspect(request["sides"]["left"]["source_request"])
    assert result["reports"]["left.snapshot_evidence"]["report"] == snapshot_evidence.read(request["sides"]["left"]["snapshot_ref"])
    assert result["reports"]["left.split_snapshot_review"]["report"] == split_review.analyze_artifacts({
        "snapshot_ref": request["sides"]["left"]["snapshot_ref"],
        "review": request["sides"]["left"]["review"],
    })
    assert result["reports"]["representation_compatibility"]["report"] == result["representation_compatibility"]
    assert result["reports"]["evidence_comparability"]["report"] == result["comparison"]["report"]
    assert result["comparison"]["report"] == evidence_comparability.analyze(result["comparison"]["request"])
    assert result["claim_review"]["report"] == claim_review.analyze(result["claim_review"]["request"])
    policy_evidence = result["claim_review"]["request"]["evidence"][0]
    pin_ids = [item["id"] for item in policy_evidence["content"]["input_pins"]]
    assert pin_ids == sorted(pin_ids) and len(pin_ids) == len(set(pin_ids))
    assert {"left.source", "right.source", "left.snapshot", "right.snapshot",
        "evidence_comparability", "representation_compatibility.report"} <= set(pin_ids)
    assert result["claim_review"]["report"]["evidence"][0]["verification_basis"] == "producer_declared_verification"
    for report_entry in result["reports"].values():
        expected_outer_hash = hashlib.sha256(json.dumps(
            report_entry["report"], sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False).encode()).hexdigest()
        assert report_entry["report_sha256"] == expected_outer_hash
    for side in ("left", "right"):
        packet = result["sides"][side]["packet"]
        artifact_text = packet["artifact"]["json_text"]
        input_text = packet["input"]["json_text"]
        assert hashlib.sha256(artifact_text.encode()).hexdigest() == packet["artifact"]["sha256"]
        assert hashlib.sha256(input_text.encode()).hexdigest() == packet["input"]["sha256"]
        assert json.loads(artifact_text)["declaration"] == packet["declaration"]
        expected_inputs = {
            kind: result["reports"][f"{side}.{kind}"]["report"]
            for kind in ("source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")
        }
        assert input_text == json.dumps(expected_inputs, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False)
        assert packet["declaration"]["roster_complete"] is True
        assert packet["declaration"]["axes"]["population"] == request["sides"][side]["population"]
        assert all(row["cohort"] == request["sides"][side]["cohort"] for row in packet["declaration"]["rows"])
    assert [(tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"])) for ref in refs] == tree_before
    assert hashlib.sha256(json.dumps({k: v for k, v in result.items() if k != "bundle_sha256"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest() == result["bundle_sha256"]


def test_repeat_and_relocated_artifacts_keep_logical_report_and_packet_identity(tmp_path):
    request, refs = _request(tmp_path / "first")
    first = analyze_artifacts(request)
    moved = tmp_path / "moved"
    moved.mkdir()
    for side, ref in zip(("left", "right"), refs, strict=True):
        source_store = moved / f"{side}-source"
        snapshot_store = moved / f"{side}-snapshot"
        shutil.copytree(ref["source_store"], source_store)
        shutil.copytree(ref["snapshot_store"], snapshot_store)
        req_side = request["sides"][side]
        req_side["source_request"]["source"]["store"] = str(source_store)
        req_side["snapshot_ref"]["store"] = str(snapshot_store)
        req_side["snapshot_ref"]["sources"][0]["store"] = str(source_store)
        req_side["inspection"]["store"] = str(snapshot_store)
    second = analyze_artifacts(request)
    assert first["reports"] == second["reports"]
    assert first["request_sha256"] != second["request_sha256"]
    for side in ("left", "right"):
        assert first["sides"][side]["packet"] == second["sides"][side]["packet"]
    assert first["comparison"]["report"] == second["comparison"]["report"]


def test_empty_snapshot_is_a_complete_computation_with_unknown_support_control(tmp_path):
    ref = build_artifact(tmp_path / "base")
    manifest = copy.deepcopy(ref["snapshot"].manifest)
    manifest["partitions"] = []
    manifest["decisions"] = 0
    manifest["target_statuses"] = {}
    empty_pin = digest(manifest)
    atomic_json(ref["snapshot_store"] / "snapshots" / f"{empty_pin}.json", manifest)
    empty_snapshot = Snapshot(ref["snapshot_store"], empty_pin, expected_schema=ref["schema"])
    empty_ref = {**ref, "snapshot": empty_snapshot, "snapshot_pin": empty_pin}
    request = _request_for_refs(empty_ref, empty_ref, profile="sealed-synthetic", cutoff=CUTOFF)
    result = analyze_artifacts(request)
    declaration = result["sides"]["left"]["packet"]["declaration"]
    assert result["status"] == "complete"
    assert declaration["roster_complete"] is True
    assert declaration["rows"] == []
    assert declaration["declared_counts"] == []
    assert result["comparison"]["report"]["status"] == "unknown"
    assert "no_common_observed_support" in result["comparison"]["report"]["reasons"]


def test_native_status_mapping_preserves_pending_missing_and_observed(tmp_path):
    ref = build_status_artifact(tmp_path / "statuses")
    request = _request_for_refs(ref, ref, profile="sealed-synthetic", cutoff=ref["cutoff_ns"])
    result = analyze_artifacts(request)
    rows = result["sides"]["left"]["packet"]["declaration"]["rows"]
    by_identity = {json.loads(row["decision_id"])[1].rsplit(":", 1)[-1]: row["status"] for row in rows}
    assert by_identity["event-3"] == "observed"
    assert by_identity["event-13"] == "missing"
    assert by_identity["event-45"] == "censored"
    assert result["sides"]["left"]["provenance"]["original_status_counts"] == {
        "missing_future": 1, "observed": 1, "pending": 1,
    }


@pytest.mark.parametrize("profile", PROFILES)
def test_real_candle_profile_roster_masks_and_source_authentication(profile, tmp_path):
    generated = build_candle_artifact(tmp_path / f"{profile}-generated", profile=profile)
    ref = _single_entity_candle(generated, tmp_path / profile)
    before = (tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"]))
    request = _request_for_refs(ref, ref, profile=profile, cutoff=ref["cutoff_ns"])
    result = analyze_artifacts(request)
    inspection = result["reports"]["left.representation_inspection"]["report"]
    assert inspection["profile"]["status"] == "authenticated"
    assert inspection["lineage"]["source_truth"] == "declared_unverified"
    schema = inspection["schema_contract"]
    packet = result["sides"]["left"]["packet"]["declaration"]
    targets = schema.get("targets")
    if schema["schema"] == "brain-experience-v2":
        assert packet["axes"]["targets"] == [
            {"id": item["name"], "definition_sha256": hashlib.sha256(
                json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                    allow_nan=False).encode()).hexdigest(), "horizon_ns": int(item["kind"].rsplit("@", 1)[1][:-2])}
            for item in targets
        ]
        native_rows = result["reports"]["left.snapshot_evidence"]["report"]["rows"]
        assert len(packet["rows"]) == len(native_rows) * len(targets)
        assert {row["status"] for row in packet["rows"]} == {"observed"}
    assert result["sides"]["left"]["provenance"]["roster_semantics"] == "complete_finite_supplied_snapshot_roster"
    assert (tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"])) == before


def test_expected_reports_replay_complete_native_outputs_and_corruption_is_global(tmp_path):
    request, _ = _request(tmp_path)
    first = analyze_artifacts(request)
    replay = copy.deepcopy(request)
    replay["expected_reports"] = {key: item["report"] for key, item in first["reports"].items()}
    result = analyze_artifacts(replay)
    assert all(item["verification"] == "verified_replay" for item in result["reports"].values())
    corrupted = copy.deepcopy(replay)
    corrupted["expected_reports"]["left.snapshot_evidence"]["limitations"].append("tampered")
    corrupted["sides"]["left"]["mandatory"] = False
    with pytest.raises(ValueError, match="^workbench_expected_report_mismatch$"):
        analyze_artifacts(corrupted)
    unknown_id = copy.deepcopy(replay)
    unknown_id["expected_reports"]["not_a_report"] = {}
    with pytest.raises(ValueError, match="^workbench_expected_reports$"):
        analyze_artifacts(unknown_id)


def test_optional_missing_native_side_is_explicit_unknown_without_fabricated_comparison(tmp_path):
    request, _ = _request(tmp_path, mandatory=False)
    request["sides"]["right"]["inspection"] = None
    result = analyze_artifacts(request)
    assert result["status"] == "partial"
    assert result["sides"]["right"] == {
        "status": "unknown", "reason": "workbench_side_missing_inspection",
        "packet": None,
        "provenance": {
            "population_status": "declared", "window_status": "declared", "cohort_status": "declared",
        },
    }
    assert result["comparison"] is None
    assert result["representation_compatibility"] is None
    assert result["claim_review"]["request"]["evidence"] == []
    assert result["claim_review"]["report"]["claims"] == []
    assert "right.representation_inspection" not in result["reports"]


def test_mandatory_missing_native_side_fails_and_optional_identity_mismatch_is_not_swallowed(tmp_path):
    request, _ = _request(tmp_path)
    request["sides"]["left"]["review"] = None
    with pytest.raises(ValueError, match="^workbench_side_missing_review$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path / "optional", mandatory=False)
    request["sides"]["left"]["inspection"]["snapshot_pin"] = "0" * 64
    with pytest.raises(ValueError, match="^workbench_side_snapshot_binding$"):
        analyze_artifacts(request)


def test_source_snapshot_profile_cutoff_and_window_contradictions_fail_closed(tmp_path):
    request, _ = _request(tmp_path)
    request["sides"]["left"]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    with pytest.raises(ValueError, match="^workbench_side_source_binding$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path / "cutoff")
    request["parameters"]["cutoff_ns"] -= 1
    with pytest.raises(ValueError, match="^workbench_side_cutoff_mismatch$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path / "profile")
    request["parameters"]["profile"] = "different-profile"
    request["sides"]["left"]["inspection"]["expected_profile"] = "sealed-synthetic"
    with pytest.raises(ValueError, match="^workbench_side_profile_mismatch$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path / "schema")
    request["sides"]["left"]["inspection"]["expected_schema"]["features"].reverse()
    with pytest.raises(ValueError, match="^workbench_native_reader$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path / "window")
    request["sides"]["left"]["window"] = {"start_ns": 0, "end_ns": 1}
    with pytest.raises(ValueError, match="^workbench_window_roster_mismatch$"):
        analyze_artifacts(request)


def test_reserved_research_evaluation_composite_is_rejected_without_role_coercion(tmp_path):
    request, refs = _request(tmp_path)
    ref = build_artifact(tmp_path / "evaluation", role="research_evaluation")
    request["sides"]["left"] = _side(ref)
    with pytest.raises(ValueError, match="^workbench_composite_role_unsupported$"):
        analyze_artifacts(request)


def test_first_pass_pin_then_explicit_claim_requirements_remain_native(tmp_path):
    request, _ = _request(tmp_path)
    first = analyze_artifacts(request)
    evidence = first["claim_review"]["request"]["evidence"][0]
    requirement = {
        "id": "metadata-requirement", "evidence_id": "comparison",
        "evidence_sha256": evidence["sha256"],
        "evidence_schema": evidence["content"]["schema"],
        "evidence_kind": evidence["content"]["kind"],
        "assertion": "comparable_for_review", "expected_parameters": {},
        "required_input_pins": [], "max_age_ns": None,
    }
    claim = {
        "id": "declared-claim", "subject": "synthetic metadata", "predicate": "arbitrary claim",
        "value": True, "requirements": [requirement],
    }
    second_request = copy.deepcopy(request)
    second_request["claims"] = [claim]
    second = analyze_artifacts(second_request)
    assert second["claim_review"]["request"]["claims"] == [claim]
    assert second["claim_review"]["report"] == claim_review.analyze(second["claim_review"]["request"])
    disposition = second["claim_review"]["report"]["claims"][0]["disposition"]
    assert disposition in {"supported_for_review", "unknown", "blocked"}
    assert "claim definitions remain caller declarations" in " ".join(second["limitations"])
    stale = copy.deepcopy(claim)
    stale["requirements"][0]["evidence_sha256"] = "0" * 64
    second_request["claims"] = [stale]
    stale_result = analyze_artifacts(second_request)
    assert stale_result["claim_review"]["report"]["claims"][0]["disposition"] in {"blocked", "unknown"}
    assert stale_result["claim_review"]["request"]["claims"] == [stale]


def test_missing_comparison_evidence_remains_unknown_under_explicit_requirement(tmp_path):
    request, _ = _request(tmp_path)
    complete = analyze_artifacts(request)
    content = complete["claim_review"]["request"]["evidence"][0]
    claim = {
        "id": "wait-for-evidence", "subject": "declared subject", "predicate": "declared predicate",
        "value": True,
        "requirements": [{
            "id": "missing", "evidence_id": "comparison", "evidence_sha256": content["sha256"],
            "evidence_schema": content["content"]["schema"],
            "evidence_kind": content["content"]["kind"], "assertion": "comparable_for_review",
            "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None,
        }],
    }
    partial = copy.deepcopy(request)
    partial["sides"]["right"]["mandatory"] = False
    partial["sides"]["right"]["inspection"] = None
    partial["claims"] = [claim]
    result = analyze_artifacts(partial)
    reviewed = result["claim_review"]["report"]["claims"][0]
    assert result["claim_review"]["request"]["evidence"] == []
    assert reviewed["disposition"] == "unknown"
    assert "evidence_missing" in reviewed["requirements"][0]["reasons"]


@pytest.mark.parametrize("failed_side", ["left", "right"])
def test_optional_late_snapshot_reader_failure_discards_all_side_reports(tmp_path, failed_side):
    request, refs = _request(tmp_path, mandatory=False)
    before = [(tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"])) for ref in refs]
    complete = analyze_artifacts(request)
    comparison = next(item for item in complete["claim_review"]["request"]["evidence"]
                      if item["id"] == "comparison")
    request["claims"] = [{
        "id": "comparison-required", "subject": "declared subject",
        "predicate": "declared predicate", "value": True,
        "requirements": [{
            "id": "comparison-required", "evidence_id": "comparison",
            "evidence_sha256": comparison["sha256"],
            "evidence_schema": comparison["content"]["schema"],
            "evidence_kind": comparison["content"]["kind"],
            "assertion": "comparable_for_review", "expected_parameters": {},
            "required_input_pins": [], "max_age_ns": None,
        }],
    }]
    broken = request["sides"][failed_side]
    # Source review succeeds, then the real snapshot reader fails on its pin.
    broken["snapshot_ref"]["pin"] = "0" * 64
    broken["inspection"]["snapshot_pin"] = "0" * 64

    result = analyze_artifacts(request)
    assert result["status"] == "partial"
    assert result["sides"][failed_side]["status"] == "unknown"
    assert result["sides"][failed_side]["reason"] == "workbench_native_reader"
    assert result["sides"][failed_side]["packet"] is None
    complete_side = "right" if failed_side == "left" else "left"
    assert set(result["reports"]) == {
        f"{complete_side}.source_review", f"{complete_side}.snapshot_evidence",
        f"{complete_side}.split_snapshot_review", f"{complete_side}.representation_inspection",
        "claim_review",
    }
    assert result["representation_compatibility"] is None and result["comparison"] is None
    # The explicit comparison requirement has no Policy evidence once the
    # optional side fails, so the claim stays honestly unknown.
    assert result["claim_review"]["request"]["evidence"] == []
    assert result["claim_review"]["report"]["claims"][0]["disposition"] == "unknown"
    assert "evidence_missing" in result["claim_review"]["report"]["claims"][0]["requirements"][0]["reasons"]
    from memecoin_experience.workbench_artifact_rendering import render_markdown, validate_bundle
    assert validate_bundle(result) == result
    assert '"status": "partial"' in render_markdown(result)
    repeated = analyze_artifacts(request)
    assert repeated["bundle_sha256"] == result["bundle_sha256"]
    assert [(tree_sha256(ref["source_store"]), tree_sha256(ref["snapshot_store"])) for ref in refs] == before


def test_mandatory_late_snapshot_reader_failure_returns_no_bundle(tmp_path):
    request, _refs = _request(tmp_path, mandatory=True)
    request["sides"]["right"]["snapshot_ref"]["pin"] = "0" * 64
    request["sides"]["right"]["inspection"]["snapshot_pin"] = "0" * 64
    with pytest.raises(ValueError, match="^workbench_native_reader$"):
        analyze_artifacts(request)


def test_malformed_claims_replay_corruption_and_resource_bounds_are_never_optional_success(tmp_path):
    request, _ = _request(tmp_path, mandatory=False)
    request["sides"]["left"]["source_request"] = None
    request["claims"] = [{"id": "broken"}]
    with pytest.raises(ValueError, match="^workbench_claim_request$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path, mandatory=False)
    request["sides"]["left"]["source_request"] = None
    request["expected_reports"] = {"left.source_review": {"schema": "bad"}}
    with pytest.raises(ValueError, match="^workbench_expected_report_missing$"):
        analyze_artifacts(request)
    request, _ = _request(tmp_path)
    request["sides"]["left"]["population"]["id"] = "a" * (2 * 1024 * 1024)
    with pytest.raises(ValueError, match="^workbench_resource_limit$"):
        analyze_artifacts(request)
