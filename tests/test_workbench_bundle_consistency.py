from __future__ import annotations

import copy
import hashlib

import pytest

from memecoin_experience.research_dossier_rendering import dumps_json
from memecoin_experience.workbench_artifact_rendering import render_markdown, validate_bundle
from memecoin_experience.workbench_journey import analyze_artifacts
from memecoin_runner import claim_review
from memecoin_runner.claim_review_contract import canonical_sha256
from tests.test_workbench_journey import _request


def _hash_report(report: dict, native_field: str) -> None:
    body = {key: value for key, value in report.items() if key != native_field}
    report[native_field] = hashlib.sha256(dumps_json(body).encode("utf-8")).hexdigest()


def _refresh_policy(bundle: dict) -> None:
    """Recompute actual native Policy output and every wrapper pin it changes."""
    request = bundle["claim_review"]["request"]
    evidence = request["evidence"][0]
    evidence["sha256"] = canonical_sha256(evidence["content"])
    report = claim_review.analyze(request)
    bundle["claim_review"]["report"] = report
    item = bundle["reports"]["claim_review"]
    item["report"] = report
    item["report_sha256"] = hashlib.sha256(dumps_json(report).encode("utf-8")).hexdigest()
    _refresh_bundle_hash(bundle)


def _refresh_bundle_hash(bundle: dict) -> None:
    unhashed = {key: value for key, value in bundle.items() if key != "bundle_sha256"}
    bundle["bundle_sha256"] = hashlib.sha256(dumps_json(unhashed).encode("utf-8")).hexdigest()


def _actual_bundle(tmp_path, *, mandatory=True) -> dict:
    request, _refs = _request(tmp_path, mandatory=mandatory)
    return analyze_artifacts(request)


def test_actual_incompatible_native_comparison_and_policy_are_consistent(tmp_path):
    bundle = _actual_bundle(tmp_path)
    comparison = bundle["reports"]["evidence_comparability"]["report"]
    compatibility = bundle["reports"]["representation_compatibility"]["report"]
    policy_evidence = bundle["claim_review"]["request"]["evidence"][0]["content"]

    # Derive these independently from the native reports' contracts, not from
    # the renderer's validation result.
    assert comparison["status"] == "incompatible"
    assert compatibility["compatibility_status"] == "unknown"
    assert policy_evidence["native"] == {
        "comparison": comparison, "representation_compatibility": compatibility,
    }
    assert policy_evidence["support"] == comparison["support"]
    assert policy_evidence["assertions"] == [{
        "key": "comparable_for_review", "status": "contradicted",
        "verification": "verified_from_supplied_bytes",
    }]
    assert validate_bundle(bundle) == bundle


@pytest.mark.parametrize("defect", ["assertion", "support"])
def test_fully_recomputed_policy_evidence_cannot_disagree_with_native_comparison(tmp_path, defect):
    bundle = _actual_bundle(tmp_path)
    evidence = bundle["claim_review"]["request"]["evidence"][0]
    if defect == "assertion":
        content = evidence["content"]
        content["assertions"][0]["status"] = "supported"
        # A real native claim result demonstrates the mismatch is substantive.
        bundle["claim_review"]["request"]["claims"] = [{
            "id": "comparison-claim", "subject": "comparison", "predicate": "comparable",
            "value": True, "requirements": [{
                "id": "comparison-requirement", "evidence_id": evidence["id"],
                "evidence_sha256": canonical_sha256(content), "evidence_schema": content["schema"],
                "evidence_kind": content["kind"], "assertion": "comparable_for_review",
                "expected_parameters": {}, "required_input_pins": [], "max_age_ns": None,
            }],
        }]
    else:
        evidence["content"]["support"] = {"fabricated_denominator": 999999}

    _refresh_policy(bundle)
    if defect == "assertion":
        assert bundle["claim_review"]["report"]["claims"][0]["disposition"] == "supported_for_review"
    with pytest.raises(ValueError, match="^workbench_policy_evidence_mismatch$"):
        validate_bundle(bundle)


def test_recomputed_invalid_comparison_cutoff_is_rejected_as_native_request_shape(tmp_path):
    bundle = _actual_bundle(tmp_path)
    compare_request = bundle["comparison"]["request"]
    compare_request["parameters"]["cutoff_ns"] = "invalid"
    # The producer itself correctly refuses this malformed request. Create the
    # challenge candidate from its actual report, updating only the native
    # request echoes and content digest so the outer pins do not mask renderer
    # validation of the bad schema.
    report = copy.deepcopy(bundle["comparison"]["report"])
    report["parameters"] = copy.deepcopy(compare_request["parameters"])
    report["input_sha256"] = hashlib.sha256(dumps_json(compare_request).encode("utf-8")).hexdigest()
    _hash_report(report, "content_sha256")
    bundle["comparison"]["report"] = report
    bundle["reports"]["evidence_comparability"]["report"] = report
    item = bundle["reports"]["evidence_comparability"]
    item["report_sha256"] = hashlib.sha256(dumps_json(report).encode("utf-8")).hexdigest()
    policy_content = bundle["claim_review"]["request"]["evidence"][0]["content"]
    policy_content["native"]["comparison"] = report
    pins = policy_content["input_pins"]
    for pin in pins:
        if pin["id"] == "evidence_comparability":
            pin["sha256"] = report["content_sha256"]
        elif pin["id"] == "evidence_comparability.report":
            pin["sha256"] = item["report_sha256"]
    pins.sort(key=lambda pin: pin["id"])
    _refresh_policy(bundle)

    with pytest.raises(ValueError, match="^workbench_comparison_request$"):
        validate_bundle(bundle)


def test_native_comparison_report_parameters_must_echo_the_request(tmp_path):
    bundle = _actual_bundle(tmp_path)
    report = copy.deepcopy(bundle["comparison"]["report"])
    report["parameters"]["role"] = "different_native_role"
    _hash_report(report, "content_sha256")
    bundle["comparison"]["report"] = report
    report_item = bundle["reports"]["evidence_comparability"]
    report_item["report"] = report
    report_item["report_sha256"] = hashlib.sha256(dumps_json(report).encode("utf-8")).hexdigest()

    policy_content = bundle["claim_review"]["request"]["evidence"][0]["content"]
    policy_content["native"]["comparison"] = report
    for pin in policy_content["input_pins"]:
        if pin["id"] == "evidence_comparability":
            pin["sha256"] = report["content_sha256"]
        elif pin["id"] == "evidence_comparability.report":
            pin["sha256"] = report_item["report_sha256"]
    _refresh_policy(bundle)

    with pytest.raises(ValueError, match="^workbench_comparison_request$"):
        validate_bundle(bundle)


@pytest.mark.parametrize("mutation", [
    lambda request: request["parameters"].update(cutoff_ns=True),
    lambda request: request["parameters"].update(extra="unexpected"),
    lambda request: request.update(schema=None),
])
def test_comparison_request_shape_variants_fail_even_when_partially_resigned(tmp_path, mutation):
    bundle = _actual_bundle(tmp_path)
    mutation(bundle["comparison"]["request"])
    _refresh_bundle_hash(bundle)
    with pytest.raises(ValueError, match="^workbench_comparison_request$"):
        validate_bundle(bundle)


def test_partial_bundle_keeps_native_and_policy_consistency_checks(tmp_path):
    request, _refs = _request(tmp_path, mandatory=False)
    request["sides"]["right"]["source_request"]["source"]["pin"] = "0" * 64
    request["sides"]["right"]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    bundle = analyze_artifacts(request)
    # The fixture remains a genuine partial native journey, but one completed
    # side still supplies comparison evidence to the Policy request.
    assert bundle["status"] == "partial"
    assert validate_bundle(bundle) == bundle

    broken = copy.deepcopy(bundle)
    broken["claim_review"]["request"]["parameters"]["cutoff_ns"] = True
    _refresh_bundle_hash(broken)
    with pytest.raises(ValueError, match="^workbench_policy_request$"):
        validate_bundle(broken)


def test_partial_bundle_without_policy_evidence_still_validates_policy_request(tmp_path):
    request, _refs = _request(tmp_path, mandatory=False)
    for side in ("left", "right"):
        request["sides"][side]["source_request"]["source"]["pin"] = "0" * 64
        request["sides"][side]["snapshot_ref"]["sources"][0]["pin"] = "0" * 64
    bundle = analyze_artifacts(request)
    assert bundle["status"] == "partial"
    assert not bundle["claim_review"]["request"]["evidence"]
    assert validate_bundle(bundle) == bundle

    broken = copy.deepcopy(bundle)
    broken["claim_review"]["request"]["parameters"]["cutoff_ns"] = True
    _refresh_bundle_hash(broken)
    with pytest.raises(ValueError, match="^workbench_policy_request$"):
        validate_bundle(broken)


def test_safe_markdown_preserves_native_limitations_and_fences_hostile_text(tmp_path):
    bundle = _actual_bundle(tmp_path)
    hostile = "private-looking\n# injected heading ````````"
    bundle["limitations"].append(hostile)
    _refresh_bundle_hash(bundle)

    rendered = render_markdown(bundle)
    headings = [line for line in rendered.splitlines() if line.startswith("#")]
    assert "# injected heading" not in headings
    assert "### Side left" in headings
    assert "Byte pins provide content integrity only." in rendered
    assert "private-looking\\n# injected heading" in rendered
    assert "Complete exact bundle appendix" in rendered
