from __future__ import annotations

import json
import copy
import subprocess
import sys

import pytest

from memecoin_experience.workbench_artifact_rendering import render_markdown, validate_bundle
from memecoin_experience.workbench_journey import analyze_artifacts
from tests.test_workbench_journey import _request


def _run(request, *args):
    return subprocess.run(
        [sys.executable, *args], input=json.dumps(request, ensure_ascii=False),
        text=True, capture_output=True,
    )


@pytest.mark.parametrize("entry", [
    ("-m", "memecoin_experience.workbench_cli"),
    ("-m", "memecoin_experience", "offline-workbench"),
])
def test_both_entrypoints_emit_exact_real_artifact_bundle_and_markdown(tmp_path, entry):
    request, _refs = _request(tmp_path)
    args = (*entry, "--artifacts")
    first = _run(request, *args)
    again = _run(request, *args)
    assert first.returncode == 0 and first.stderr == ""
    assert again.returncode == 0 and again.stdout == first.stdout
    bundle = json.loads(first.stdout)
    assert bundle["status"] == "complete"
    assert validate_bundle(bundle) == bundle

    markdown = _run(request, *args, "--markdown")
    assert markdown.returncode == 0 and markdown.stderr == ""
    assert "Complete exact bundle appendix" in markdown.stdout
    assert "Full native report" in markdown.stdout


@pytest.mark.parametrize("raw", [b"{", b'{"x":NaN}', b'{"x":1,"x":2}'])
def test_artifact_cli_rejects_bad_json_without_partial_stdout(raw):
    result = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.workbench_cli", "--artifacts"],
        input=raw, capture_output=True,
    )
    assert result.returncode == 2 and result.stdout == b""
    assert result.stderr.startswith(b"workbench_") and len(result.stderr) <= 96


@pytest.mark.parametrize("entry", [
    ("-m", "memecoin_experience.workbench_cli"),
    ("-m", "memecoin_experience", "offline-workbench"),
])
@pytest.mark.parametrize("failure", ["source", "snapshot", "report_replay"])
@pytest.mark.parametrize("markdown", [False, True])
def test_both_entrypoints_fail_closed_for_mandatory_artifact_and_replay_errors(
    tmp_path, entry, failure, markdown,
):
    request, _refs = _request(tmp_path)
    if failure == "source":
        request["sides"]["left"]["source_request"]["source"]["pin"] = "0" * 64
    elif failure == "snapshot":
        request["sides"]["left"]["inspection"]["snapshot_pin"] = "0" * 64
    else:
        baseline = analyze_artifacts(request)
        report = copy.deepcopy(baseline["reports"]["left.source_review"]["report"])
        report["tampered_replay"] = True
        request["expected_reports"] = {"left.source_review": report}
    args = (*entry, "--artifacts", *( ("--markdown",) if markdown else ()))
    result = _run(request, *args)
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.startswith("workbench_") and len(result.stderr.encode()) <= 96


@pytest.mark.parametrize("entry", [
    ("-m", "memecoin_experience.workbench_cli"),
    ("-m", "memecoin_experience", "offline-workbench"),
])
def test_both_entrypoints_emit_valid_optional_partial_after_late_reader_failure(tmp_path, entry):
    request, _refs = _request(tmp_path, mandatory=False)
    right = request["sides"]["right"]
    right["snapshot_ref"]["pin"] = "0" * 64
    right["inspection"]["snapshot_pin"] = "0" * 64
    args = (*entry, "--artifacts")
    result = _run(request, *args)
    assert result.returncode == 0 and result.stderr == ""
    bundle = json.loads(result.stdout)
    assert bundle["status"] == "partial"
    assert bundle["sides"]["right"]["status"] == "unknown"
    assert set(bundle["reports"]) == {
        "left.source_review", "left.snapshot_evidence", "left.split_snapshot_review",
        "left.representation_inspection", "claim_review",
    }
    assert validate_bundle(bundle) == bundle
    rendered = _run(request, *args, "--markdown")
    assert rendered.returncode == 0 and rendered.stderr == ""
    assert '"status": "partial"' in rendered.stdout and "right" in rendered.stdout

    request["sides"]["right"]["mandatory"] = True
    failed = _run(request, *args)
    assert failed.returncode == 2 and failed.stdout == ""
    assert failed.stderr.startswith("workbench_") and len(failed.stderr.encode()) <= 96


def test_renderer_rejects_report_or_bundle_corruption_and_fences_untrusted_data(tmp_path):
    request, _refs = _request(tmp_path)
    result = _run(request, "-m", "memecoin_experience.workbench_cli", "--artifacts")
    bundle = json.loads(result.stdout)
    hostile = "hostile\n# injected heading ````````"
    bundle["sides"]["left"]["provenance"]["hostile"] = hostile
    # Rehash the outer content to isolate presentation safety.
    from hashlib import sha256
    from memecoin_experience.research_dossier_rendering import dumps_json

    unhashed = dict(bundle)
    unhashed.pop("bundle_sha256")
    bundle["bundle_sha256"] = sha256(dumps_json(unhashed).encode()).hexdigest()
    rendered = render_markdown(bundle)
    headings = [line for line in rendered.splitlines() if line.startswith("#")]
    assert "### Side left" in headings and "# injected heading" not in headings
    assert "hostile\\n# injected heading" in rendered

    broken = json.loads(result.stdout)
    broken["reports"]["claim_review"]["report"]["status"] = "tampered"
    with pytest.raises(ValueError, match="workbench_report_hash_mismatch"):
        validate_bundle(broken)


def _resign(bundle):
    from hashlib import sha256
    from memecoin_experience.research_dossier_rendering import dumps_json

    unhashed = dict(bundle)
    unhashed.pop("bundle_sha256", None)
    bundle["bundle_sha256"] = sha256(dumps_json(unhashed).encode("utf-8")).hexdigest()


def _resign_policy_after_evidence_change(bundle):
    from hashlib import sha256
    from memecoin_runner import claim_review
    from memecoin_runner.claim_review_contract import canonical_sha256
    from memecoin_experience.research_dossier_rendering import dumps_json

    policy_request = bundle["claim_review"]["request"]
    evidence = policy_request["evidence"][0]
    evidence["sha256"] = canonical_sha256(evidence["content"])
    report = claim_review.analyze(policy_request)
    bundle["claim_review"]["report"] = report
    bundle["reports"]["claim_review"]["report"] = report
    bundle["reports"]["claim_review"]["report_sha256"] = sha256(
        dumps_json(report).encode("utf-8")).hexdigest()
    _resign(bundle)


def _resign_policy_native(bundle):
    from hashlib import sha256
    from memecoin_runner.claim_review_contract import canonical_sha256
    from memecoin_experience.research_dossier_rendering import dumps_json

    report = bundle["claim_review"]["report"]
    report.pop("content_sha256", None)
    report["content_sha256"] = canonical_sha256(report)
    bundle["reports"]["claim_review"]["report"] = report
    bundle["reports"]["claim_review"]["report_sha256"] = sha256(
        dumps_json(report).encode("utf-8")).hexdigest()
    _resign(bundle)


def _resign_side_packet(bundle, side_name):
    """Keep synthetic candidate packet bytes bound after native shape changes."""
    import hashlib
    from memecoin_experience.research_dossier_rendering import dumps_json

    packet = bundle["sides"][side_name]["packet"]
    native = {
        kind: bundle["reports"][f"{side_name}.{kind}"]["report"]
        for kind in ("source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")
    }
    input_text = json.dumps(native, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    input_sha = hashlib.sha256(input_text.encode("utf-8")).hexdigest()
    packet["input"] = {"sha256": input_sha, "json_text": input_text}
    artifact = {
        "schema": "brain-evidence-packet.v1", "input_sha256": input_sha,
        "declaration": packet["declaration"],
    }
    packet["artifact"] = {
        "json_text": json.dumps(artifact, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        "sha256": hashlib.sha256(dumps_json(artifact).encode("utf-8")).hexdigest(),
    }
    _resign(bundle)


def _resign_native_report(bundle, report_id):
    import hashlib
    from memecoin_experience.research_dossier_rendering import dumps_json

    item = bundle["reports"][report_id]
    report = item["report"]
    hash_field = "result_sha256" if report_id.endswith(("representation_inspection", "representation_compatibility")) else "content_sha256"
    report.pop(hash_field, None)
    report[hash_field] = hashlib.sha256(dumps_json(report).encode("utf-8")).hexdigest()
    item["report_sha256"] = hashlib.sha256(dumps_json(report).encode("utf-8")).hexdigest()
    _resign(bundle)


def test_recomputed_outer_pins_do_not_hide_native_report_or_bundle_defects(tmp_path):
    from hashlib import sha256
    from memecoin_experience.research_dossier_rendering import dumps_json

    request, _refs = _request(tmp_path)
    valid = analyze_artifacts(request)
    assert validate_bundle(valid) == valid

    # Original reproduced defects: recompute both outer report and bundle pins.
    broken = copy.deepcopy(valid)
    item = broken["reports"]["left.source_review"]
    item["report"]["content_sha256"] = "0" * 64
    item["report_sha256"] = sha256(dumps_json(item["report"]).encode("utf-8")).hexdigest()
    _resign(broken)
    with pytest.raises(ValueError, match="^workbench_"):
        validate_bundle(broken)

    broken = copy.deepcopy(valid)
    broken["sides"]["left"]["packet"] = {}
    _resign(broken)
    with pytest.raises(ValueError, match="^workbench_"):
        validate_bundle(broken)

    # Exercise each of the seven native report contracts independently.
    hash_fields = {
        "source_review": "content_sha256", "snapshot_evidence": "content_sha256",
        "split_snapshot_review": "content_sha256", "representation_inspection": "result_sha256",
        "representation_compatibility": "result_sha256", "evidence_comparability": "content_sha256",
        "claim_review": "content_sha256",
    }
    report_ids = {
        "source_review": "left.source_review", "snapshot_evidence": "left.snapshot_evidence",
        "split_snapshot_review": "left.split_snapshot_review", "representation_inspection": "left.representation_inspection",
        "representation_compatibility": "representation_compatibility", "evidence_comparability": "evidence_comparability",
        "claim_review": "claim_review",
    }
    for family, report_id in report_ids.items():
        for field, value in ((hash_fields[family], "0" * 64), ("schema", "wrong-schema")):
            broken = copy.deepcopy(valid)
            target = broken["reports"][report_id]
            target["report"][field] = value
            target["report_sha256"] = sha256(dumps_json(target["report"]).encode("utf-8")).hexdigest()
            _resign(broken)
            with pytest.raises(ValueError, match="^workbench_"):
                validate_bundle(broken)
        broken = copy.deepcopy(valid)
        target = broken["reports"][report_id]
        target["producer_version"] = "wrong-version"
        target["report_sha256"] = sha256(dumps_json(target["report"]).encode("utf-8")).hexdigest()
        _resign(broken)
        with pytest.raises(ValueError, match="^workbench_"):
            validate_bundle(broken)

    for mutate in (
        lambda packet: packet["artifact"].update(json_text="{}"),
        lambda packet: packet["input"].update(json_text="{}"),
        lambda packet: packet["declaration"].update(roster_complete=not packet["declaration"]["roster_complete"]),
    ):
        broken = copy.deepcopy(valid)
        mutate(broken["sides"]["left"]["packet"])
        _resign(broken)
        with pytest.raises(ValueError, match="^workbench_"):
            validate_bundle(broken)

    broken = copy.deepcopy(valid)
    broken["comparison"]["request"]["left"] = {}
    _resign(broken)
    with pytest.raises(ValueError, match="^workbench_"):
        validate_bundle(broken)


@pytest.mark.parametrize("mutation", [
    lambda request: request["parameters"].update(cutoff_ns="invalid"),
    lambda request: request["parameters"].update(extra=True),
    lambda request: request["parameters"].update(cutoff_ns=True),
    lambda request: request.update(extra=True),
])
def test_complete_comparison_request_requires_exact_native_shape(tmp_path, mutation):
    request, _refs = _request(tmp_path)
    bundle = analyze_artifacts(request)
    mutation(bundle["comparison"]["request"])
    with pytest.raises(ValueError, match="^workbench_comparison_request$"):
        validate_bundle(bundle)


def test_policy_computed_assertion_cannot_contradict_native_comparison(tmp_path):
    from memecoin_runner.claim_review_contract import canonical_sha256

    request, _refs = _request(tmp_path)
    bundle = analyze_artifacts(request)
    evidence = bundle["claim_review"]["request"]["evidence"][0]
    content = evidence["content"]
    content["assertions"][0]["status"] = "supported"
    # Make this a meaningful native Policy result: the claim requires the now
    # supported assertion and the actual analyzer returns supported_for_review.
    bundle["claim_review"]["request"]["claims"] = [{
        "id": "comparison-claim", "subject": "comparison", "predicate": "comparable",
        "value": True, "requirements": [{
            "id": "comparison-requirement", "evidence_id": evidence["id"],
            "evidence_sha256": canonical_sha256(content), "evidence_schema": content["schema"],
            "evidence_kind": content["kind"], "assertion": "comparable_for_review",
            "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None,
        }],
    }]
    _resign_policy_after_evidence_change(bundle)
    assert bundle["claim_review"]["report"]["claims"][0]["disposition"] == "supported_for_review"
    with pytest.raises(ValueError, match="^workbench_policy_evidence_mismatch$"):
        validate_bundle(bundle)


def test_policy_support_must_equal_preserved_comparison_support(tmp_path):
    request, _refs = _request(tmp_path)
    bundle = analyze_artifacts(request)
    bundle["claim_review"]["request"]["evidence"][0]["content"]["support"] = {
        "fabricated_denominator": 999999,
    }
    _resign_policy_after_evidence_change(bundle)
    with pytest.raises(ValueError, match="^workbench_policy_evidence_mismatch$"):
        validate_bundle(bundle)


def test_partial_bundle_does_not_skip_claim_policy_shape_checks(tmp_path):
    request, _refs = _request(tmp_path, mandatory=False)
    request["sides"]["right"]["source_request"]["source"]["pin"] = "0" * 64
    request["sides"]["right"]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    bundle = analyze_artifacts(request)
    assert bundle["status"] == "partial"
    assert validate_bundle(bundle) == bundle
    broken = copy.deepcopy(bundle)
    broken["claim_review"]["request"]["parameters"]["cutoff_ns"] = True
    _resign(broken)
    with pytest.raises(ValueError, match="^workbench_policy_request$"):
        validate_bundle(broken)


def test_no_evidence_partial_policy_report_echoes_and_counts_are_validated(tmp_path):
    request, _refs = _request(tmp_path, mandatory=False)
    request["claims"] = [{
        "id": "missing-evidence-claim", "subject": "offline", "predicate": "has_evidence", "value": True,
        "requirements": [{
            "id": "missing-evidence-requirement", "evidence_id": "missing", "evidence_sha256": "0" * 64,
            "evidence_schema": "brain-workbench-comparison-evidence.v1", "evidence_kind": "workbench_comparison",
            "assertion": "comparable_for_review", "expected_parameters": {},
            "required_input_pins": [], "max_age_ns": None,
        }],
    }]
    for side in ("left", "right"):
        request["sides"][side]["source_request"]["source"]["pin"] = "0" * 64
        request["sides"][side]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    bundle = analyze_artifacts(request)
    assert bundle["status"] == "partial"
    assert all(side["status"] == "unknown" for side in bundle["sides"].values())
    assert bundle["claim_review"]["request"]["evidence"] == []
    assert bundle["claim_review"]["report"]["claims"][0]["disposition"] == "unknown"
    assert validate_bundle(bundle) == bundle

    # These reproduce the supplied defects with both native and outer pins
    # synchronized, so rejection must come from the Policy contract checks.
    exact_request, _exact_refs = _request(tmp_path / "exact", mandatory=False)
    for side in ("left", "right"):
        exact_request["sides"][side]["source_request"]["source"]["pin"] = "0" * 64
        exact_request["sides"][side]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    exact = analyze_artifacts(exact_request)
    assert exact["claim_review"]["request"]["claims"] == []
    assert validate_bundle(exact) == exact

    broken = copy.deepcopy(exact)
    broken["claim_review"]["report"]["summary"]["claim_count"] = 100
    _resign_policy_native(broken)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        validate_bundle(broken)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        render_markdown(broken)

    broken = copy.deepcopy(exact)
    broken["claim_review"]["report"]["evidence"] = [{"fabricated": "evidence"}]
    _resign_policy_native(broken)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        validate_bundle(broken)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        render_markdown(broken)


@pytest.mark.parametrize("mutation", [
    lambda report, request: report["claims"].append({
        "id": "fabricated", "subject": "x", "predicate": "y", "value": True,
        "requirements": [], "disposition": "unknown", "reasons": [],
    }),
    lambda report, request: report["claims"][0].update(subject="changed"),
    lambda report, request: report["claims"][0]["requirements"].append({"id": "extra"}),
    lambda report, request: report["summary"].update(requirement_count=100),
])
def test_policy_claim_definition_and_neighboring_echo_mutations_rejected_after_resigning(tmp_path, mutation):
    request, _refs = _request(tmp_path)
    request["claims"] = [{
        "id": "claim-one", "subject": "subject", "predicate": "predicate", "value": True,
        "requirements": [],
    }]
    bundle = analyze_artifacts(request)
    mutation(bundle["claim_review"]["report"], bundle["claim_review"]["request"])
    _resign_policy_native(bundle)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        validate_bundle(bundle)


def test_policy_report_cannot_duplicate_claim_or_requirement_echoes(tmp_path):
    request, _refs = _request(tmp_path)
    request["claims"] = [
        {"id": "claim-a", "subject": "fixture", "predicate": "valid", "value": True, "requirements": []},
        {"id": "claim-b", "subject": "fixture", "predicate": "valid", "value": True, "requirements": []},
    ]
    bundle = analyze_artifacts(request)
    bundle["claim_review"]["report"]["claims"][1] = copy.deepcopy(
        bundle["claim_review"]["report"]["claims"][0])
    _resign_policy_native(bundle)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        validate_bundle(bundle)

    request["claims"] = [{
        "id": "claim-one", "subject": "fixture", "predicate": "valid", "value": True,
        "requirements": [{
            "id": f"requirement-{suffix}", "evidence_id": "missing", "evidence_sha256": "0" * 64,
            "evidence_schema": "brain-workbench-comparison-evidence.v1", "evidence_kind": "workbench_comparison",
            "assertion": "comparable_for_review", "expected_parameters": {},
            "required_input_pins": [], "max_age_ns": None,
        } for suffix in ("a", "b")],
    }]
    bundle = analyze_artifacts(request)
    requirements = bundle["claim_review"]["report"]["claims"][0]["requirements"]
    requirements[1] = copy.deepcopy(requirements[0])
    _resign_policy_native(bundle)
    with pytest.raises(ValueError, match="^workbench_policy_report_mismatch$"):
        validate_bundle(bundle)


def test_malformed_nested_json_shapes_raise_stable_errors_in_validator_and_renderer(tmp_path):
    request, _refs = _request(tmp_path)
    request["claims"] = [{
        "id": "shape-claim", "subject": "fixture", "predicate": "valid", "value": True,
        "requirements": [{
            "id": "shape-requirement", "evidence_id": "missing", "evidence_sha256": "0" * 64,
            "evidence_schema": "brain-workbench-comparison-evidence.v1", "evidence_kind": "workbench_comparison",
            "assertion": "comparable_for_review", "expected_parameters": {},
            "required_input_pins": [], "max_age_ns": None,
        }],
    }]
    bundle = analyze_artifacts(request)
    malformed = ([], {}, None, True, "wrong-scalar")
    mutations = [
        lambda value, candidate: candidate.update(status=value),
        lambda value, candidate: candidate["sides"]["left"].update(status=value),
        lambda value, candidate: candidate["reports"]["claim_review"].update(verification=value),
        lambda value, candidate: candidate["claim_review"]["report"].update(summary=value),
        lambda value, candidate: candidate["claim_review"]["report"].update(parameters=value),
        lambda value, candidate: candidate["claim_review"]["request"].update(parameters=value),
        lambda value, candidate: candidate["claim_review"]["report"].update(claims=value),
        lambda value, candidate: candidate["claim_review"]["report"]["claims"].__setitem__(0, value),
        lambda value, candidate: candidate["claim_review"]["report"]["claims"][0].update(disposition=value),
        lambda value, candidate: candidate["claim_review"]["report"]["claims"][0]["requirements"].__setitem__(0, value),
    ]
    for mutation in mutations:
        for invalid_value in malformed:
            candidate = copy.deepcopy(bundle)
            mutation(invalid_value, candidate)
            _resign_policy_native(candidate)
            for check in (validate_bundle, render_markdown):
                with pytest.raises(ValueError, match="^workbench_"):
                    check(candidate)


@pytest.mark.parametrize("path", [
    ("source_review", "details"),
    ("source_review", "details", "source_identity"),
    ("snapshot_evidence", "snapshot"),
    ("representation_inspection", "role"),
])
@pytest.mark.parametrize("invalid", [[], {}, None, True, "wrong-scalar"])
def test_malformed_native_side_containers_reject_after_all_bindings_are_resigned(tmp_path, path, invalid):
    request, _refs = _request(tmp_path)
    valid = analyze_artifacts(request)
    assert validate_bundle(valid) == valid

    candidate = copy.deepcopy(valid)
    family, *nested = path
    report_id = f"left.{family}"
    report = candidate["reports"][report_id]["report"]
    if len(nested) == 1:
        report[nested[0]] = copy.deepcopy(invalid)
    elif len(nested) == 2:
        report.setdefault(nested[0], {})[nested[1]] = copy.deepcopy(invalid)
    _resign_native_report(candidate, report_id)
    _resign_side_packet(candidate, "left")

    for check in (validate_bundle, render_markdown):
        with pytest.raises(ValueError, match="^workbench_(packet_native_shape|side_provenance_mismatch|bundle_shape)$"):
            check(candidate)


@pytest.mark.parametrize("field,invalid", [
    ("provenance", []), ("provenance", {}), ("provenance", None), ("provenance", True),
    ("provenance", "wrong-scalar"), ("packet", []), ("packet", {}), ("packet", None),
    ("packet", True), ("packet", "wrong-scalar"),
])
def test_malformed_side_packet_and_provenance_are_normalized_in_validator_and_renderer(tmp_path, field, invalid):
    request, _refs = _request(tmp_path)
    candidate = analyze_artifacts(request)
    candidate["sides"]["left"][field] = copy.deepcopy(invalid)
    _resign(candidate)
    for check in (validate_bundle, render_markdown):
        with pytest.raises(ValueError, match="^workbench_"):
            check(candidate)


def test_valid_native_unknown_packet_and_policy_unknown_states_are_renderable(tmp_path):
    request, _refs = _request(tmp_path)
    request["sides"]["right"]["mandatory"] = False
    request["sides"]["right"]["source_request"]["source"]["pin"] = "0" * 64
    request["sides"]["right"]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    bundle = analyze_artifacts(request)
    assert bundle["status"] == "partial"
    assert bundle["sides"]["right"]["status"] == "unknown"
    assert validate_bundle(bundle) == bundle
    assert "workbench_" in render_markdown(bundle)


def test_renderer_preserves_native_policy_blocked_and_unknown_dispositions(tmp_path):
    request, _refs = _request(tmp_path)
    first = analyze_artifacts(request)
    evidence = first["claim_review"]["request"]["evidence"][0]
    request["claims"] = [
        {"id": "blocked", "subject": "fixture", "predicate": "qualifies", "value": True,
         "requirements": [{
             "id": "missing-assertion", "evidence_id": evidence["id"],
             "evidence_sha256": evidence["sha256"],
             "evidence_schema": evidence["content"]["schema"],
             "evidence_kind": evidence["content"]["kind"],
             "assertion": "comparable_for_review", "expected_parameters": {},
             "required_input_pins": [{"id": evidence["content"]["input_pins"][0]["id"], "sha256": "0" * 64}],
             "max_age_ns": 0,
         }]},
        {"id": "unknown", "subject": "fixture", "predicate": "uncertain", "value": True,
         "requirements": []},
    ]
    bundle = analyze_artifacts(request)
    dispositions = {item["id"]: item["disposition"] for item in bundle["claim_review"]["report"]["claims"]}
    assert dispositions == {"blocked": "blocked", "unknown": "unknown"}
    assert validate_bundle(bundle) == bundle


def test_help_explains_explicit_artifact_contract_and_review_limits():
    result = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.workbench_cli", "--help"],
        text=True, capture_output=True,
    )
    assert result.returncode == 0
    assert "brain-offline-workbench-artifact-request.v1" in result.stdout
    assert "expected_reports" in result.stdout and "scientific validity" in result.stdout
