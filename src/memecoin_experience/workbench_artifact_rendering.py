"""Bounded, data-only validation and presentation for sealed artifact bundles."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .research_dossier_rendering import copy_json, dumps_json
from .workbench_rendering import _bounded

_HEX = re.compile(r"[0-9a-f]{64}\Z")
_REPORT_IDS = frozenset(
    f"{side}.{kind}"
    for side in ("left", "right")
    for kind in ("source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")
) | frozenset({"representation_compatibility", "evidence_comparability", "claim_review"})
_BUNDLE_KEYS = frozenset({
    "schema", "producer_version", "status", "request_sha256", "sides",
    "representation_compatibility", "comparison", "claim_review", "reports",
    "limitations", "bundle_sha256",
})


def _canonical(value: Any) -> bytes:
    try:
        return dumps_json(value).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_bundle_shape") from exc


def _pin(value: Any) -> bool:
    return type(value) is str and _HEX.fullmatch(value) is not None


_NATIVE = {
    "source_review": ("memecoin_experience.source_review.inspect", "1", "senses-source-review-v1", "content_sha256", "canonical"),
    "snapshot_evidence": ("memecoin_experience.snapshot_evidence.read", "1", "brain-snapshot-evidence.v1", "content_sha256", "canonical"),
    "split_snapshot_review": ("memecoin_experience.split_review.analyze_artifacts", "1", "brain-snapshot-split-review.v1", "content_sha256", "canonical"),
    "representation_inspection": ("memecoin_experience.representation_inspection.inspect_snapshot", "1", "memecoin-representation-inspection-v1", "result_sha256", "storage"),
    "representation_compatibility": ("memecoin_experience.representation_compatibility.analyze", "1", "experience-representation-compatibility-v1", "result_sha256", "storage"),
    "evidence_comparability": ("memecoin_runner.evidence_comparability", "evidence-comparability.v1", "brain-evidence-comparability.v1", "content_sha256", "canonical"),
    "claim_review": ("memecoin_runner.claim_review", "claim-review.v1", "brain-claim-review.v1", "content_sha256", "canonical"),
}


def _native_digest(value: dict, convention: str) -> str:
    if convention == "storage":
        from .storage import digest
        return digest(value)
    return hashlib.sha256(dumps_json(value).encode("utf-8")).hexdigest()


def _validate_native(report_id: str, item: dict) -> None:
    family = report_id.rsplit(".", 1)[-1]
    producer, version, schema, hash_field, convention = _NATIVE[family]
    report = item["report"]
    if item["producer"] != producer or item["producer_version"] != version:
        raise ValueError("workbench_report_identity")
    if report.get("schema") != schema:
        raise ValueError("workbench_native_schema")
    expected_kind = {"evidence_comparability": "evidence_comparability", "claim_review": "claim_review"}.get(family)
    if expected_kind is not None and report.get("kind") != expected_kind:
        raise ValueError("workbench_native_schema")
    pin = report.get(hash_field)
    if not _pin(pin):
        raise ValueError("workbench_native_hash")
    body = {key: value for key, value in report.items() if key != hash_field}
    if _native_digest(body, convention) != pin:
        raise ValueError("workbench_native_hash_mismatch")


def _canonical_hash(value: Any) -> str:
    return hashlib.sha256(dumps_json(value).encode("utf-8")).hexdigest()


def _check_packet(name: str, side: dict, reports: dict) -> None:
    from memecoin_runner.evidence_packet import validate_packet

    packet = side["packet"]
    try:
        cutoff = side["provenance"].get("cutoff_ns")
        if type(cutoff) is not int or cutoff < 0:
            raise ValueError("cutoff")
        validated = validate_packet(packet, cutoff_ns=cutoff)
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_packet_invalid") from exc
    if validated["packet_id"] != name:
        raise ValueError("workbench_packet_identity")
    native = {kind: reports[f"{name}.{kind}"]["report"] for kind in (
        "source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")}
    input_value = {key: native[key] for key in native}
    input_text = json.dumps(input_value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    input_sha = hashlib.sha256(input_text.encode("utf-8")).hexdigest()
    declaration = validated["declaration"]
    if packet["input"] != {"sha256": input_sha, "json_text": input_text}:
        raise ValueError("workbench_packet_input_mismatch")
    artifact_text = packet["artifact"]["json_text"]
    expected_artifact = {"schema": "brain-evidence-packet.v1", "input_sha256": input_sha, "declaration": packet["declaration"]}
    if type(artifact_text) is not str or artifact_text != json.dumps(
            expected_artifact, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False):
        raise ValueError("workbench_packet_artifact_mismatch")
    provenance = side["provenance"]
    details = native["source_review"].get("details")
    source_identity = details.get("source_identity") if type(details) is dict else None
    snapshot = native["snapshot_evidence"].get("snapshot")
    inspection = native["representation_inspection"]
    if (type(source_identity) is not dict or type(snapshot) is not dict
            or type(inspection) is not dict
            or not _pin(source_identity.get("logical_source_pin"))
            or not _pin(snapshot.get("snapshot_id"))):
        raise ValueError("workbench_packet_native_shape")
    if (provenance.get("source_pin") != source_identity.get("logical_source_pin")
            or provenance.get("snapshot_pin") != snapshot.get("snapshot_id")
            or provenance.get("cutoff_ns") != inspection.get("cutoff_ns")
            or provenance.get("source_role") != inspection.get("role")):
        raise ValueError("workbench_side_provenance_mismatch")
    axes = declaration["axes"]
    if axes["population"] != provenance.get("declared_population") or axes["window"] != provenance.get("declared_window"):
        raise ValueError("workbench_packet_declaration_mismatch")
    cohort = provenance.get("declared_cohort")
    if type(cohort) is not str or any(row["cohort"] != cohort for row in declaration["rows"]):
        raise ValueError("workbench_packet_declaration_mismatch")


def _validate_policy_request(request: Any, reports: dict) -> None:
    from memecoin_runner import claim_review_contract

    try:
        claim_review_contract.prepare(request)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_policy_request") from exc
    try:
        evidence = request["evidence"]
        policy_parameters = request["parameters"]
        claim_report = reports["claim_review"]["report"]
        if (type(claim_report) is not dict or set(claim_report) != {
                "schema", "kind", "parameters", "input_sha256", "evidence", "claims",
                "summary", "limitations", "content_sha256"}
                or claim_report["schema"] != "brain-claim-review.v1"
                or claim_report["kind"] != "claim_review"
                or type(claim_report["parameters"]) is not dict
                or claim_report["parameters"] != policy_parameters
                or policy_parameters["role"] != "offline_review"):
            raise ValueError("workbench_policy_report_mismatch")

        # Policy echoes the request definitions, then adds only its fixed
        # descriptive disposition fields. Compare canonical JSON to keep bool
        # and integer values distinct.
        expected_evidence = [{
            "id": packet["id"], "sha256": packet["sha256"],
            "computed_sha256": claim_review_contract.canonical_sha256(packet["content"]),
            "hash_verified": claim_review_contract.canonical_sha256(packet["content"]) == packet["sha256"],
            "content": packet["content"], "verification_basis": "producer_declared_verification",
        } for packet in sorted(evidence, key=lambda item: item["id"])]
        if _canonical(claim_report["evidence"]) != _canonical(expected_evidence):
            raise ValueError("workbench_policy_report_mismatch")
        claims = claim_report["claims"]
        if type(claims) is not list or len(claims) != len(request["claims"]):
            raise ValueError("workbench_policy_report_mismatch")
        definitions = {item["id"]: item for item in request["claims"]}
        if len(definitions) != len(claims):
            raise ValueError("workbench_policy_report_mismatch")
        echoed_claim_ids: set[str] = set()
        for claim in claims:
            if type(claim) is not dict or set(claim) != {
                    "id", "subject", "predicate", "value", "requirements", "disposition", "reasons"}:
                raise ValueError("workbench_policy_report_mismatch")
            definition = definitions.get(claim["id"])
            if (definition is None or claim["id"] in echoed_claim_ids
                    or any(_canonical(claim[key]) != _canonical(definition[key])
                           for key in ("id", "subject", "predicate", "value"))):
                raise ValueError("workbench_policy_report_mismatch")
            echoed_claim_ids.add(claim["id"])
            if (type(claim["disposition"]) is not str or claim["disposition"] not in {
                    "supported_for_review", "blocked", "unknown"}
                    or type(claim["reasons"]) is not list
                    or any(type(reason) is not str for reason in claim["reasons"])):
                raise ValueError("workbench_policy_report_mismatch")
            requirements = claim["requirements"]
            request_requirements = definition["requirements"]
            if type(requirements) is not list or len(requirements) != len(request_requirements):
                raise ValueError("workbench_policy_report_mismatch")
            request_by_id = {item["id"]: item for item in request_requirements}
            echoed_requirement_ids: set[str] = set()
            for requirement in requirements:
                if type(requirement) is not dict or set(requirement) != {
                        "id", "evidence_id", "evidence_sha256", "evidence_schema", "evidence_kind",
                        "assertion", "expected_parameters", "required_input_pins", "max_age_ns",
                        "disposition", "reasons"}:
                    raise ValueError("workbench_policy_report_mismatch")
                original = request_by_id.get(requirement["id"])
                if (original is None or requirement["id"] in echoed_requirement_ids
                        or any(_canonical(requirement[key]) != _canonical(original[key])
                               for key in original)):
                    raise ValueError("workbench_policy_report_mismatch")
                echoed_requirement_ids.add(requirement["id"])
                if (type(requirement["disposition"]) is not str or requirement["disposition"] not in {
                        "supported_for_review", "blocked", "unknown"}
                        or type(requirement["reasons"]) is not list
                        or any(type(reason) is not str for reason in requirement["reasons"])):
                    raise ValueError("workbench_policy_report_mismatch")

        summary = claim_report["summary"]
        if (type(summary) is not dict or set(summary) != {
                "evidence_count", "claim_count", "requirement_count", "supported_for_review_count",
                "blocked_count", "unknown_count"}
                or summary["evidence_count"] != len(expected_evidence)
                or summary["claim_count"] != len(claims)
                or summary["requirement_count"] != sum(len(item["requirements"]) for item in claims)
                or summary["supported_for_review_count"] != sum(item["disposition"] == "supported_for_review" for item in claims)
                or summary["blocked_count"] != sum(item["disposition"] == "blocked" for item in claims)
                or summary["unknown_count"] != sum(item["disposition"] == "unknown" for item in claims)
                or any(type(value) is not int for value in summary.values())):
            raise ValueError("workbench_policy_report_mismatch")
        if (type(claim_report["limitations"]) is not list
                or any(type(value) is not str for value in claim_report["limitations"])):
            raise ValueError("workbench_policy_report_mismatch")

        if not evidence:
            if "evidence_comparability" in reports or claim_report["evidence"] != []:
                raise ValueError("workbench_policy_evidence_mismatch")
            return
        if len(evidence) != 1 or evidence[0]["id"] != "comparison":
            raise ValueError("workbench_policy_evidence_mismatch")
        content = evidence[0]["content"]
        comparison = reports["evidence_comparability"]["report"]
        compatibility = reports["representation_compatibility"]["report"]
        if (type(policy_parameters["cutoff_ns"]) is not int
                or type(comparison) is not dict or type(comparison.get("parameters")) is not dict
                or policy_parameters["cutoff_ns"] != comparison["parameters"].get("cutoff_ns")):
            raise ValueError("workbench_policy_parameters_mismatch")
        if (content.get("schema") != "brain-workbench-comparison-evidence.v1"
                or content.get("kind") != "workbench_comparison"
                or content.get("native") != {"comparison": comparison, "representation_compatibility": compatibility}
                or evidence[0]["sha256"] != claim_review_contract.canonical_sha256(content)):
            raise ValueError("workbench_policy_evidence_mismatch")
        expected_content_parameters = {
            "role": "offline_review", "profile": policy_parameters["profile"],
            "as_of_ns": policy_parameters["cutoff_ns"],
        }
        expected_assertion_status = (
            "supported" if comparison["status"] == "comparable_for_review"
            and compatibility["compatibility_status"] == "declared_compatible"
            else "contradicted" if comparison["status"] == "incompatible"
            or compatibility["compatibility_status"] == "declared_incompatible"
            else "unknown"
        )
        if (content.get("parameters") != expected_content_parameters
                or content.get("support") != comparison.get("support")
                or content.get("assertions") != [{
                    "key": "comparable_for_review", "status": expected_assertion_status,
                    "verification": "verified_from_supplied_bytes",
                }]):
            raise ValueError("workbench_policy_evidence_mismatch")
        pins = content.get("input_pins")
        expected = [
            {"id": f"{rid}.report", "sha256": item["report_sha256"]}
            for rid, item in reports.items() if rid != "claim_review"
        ]
        for side in ("left", "right"):
            source_pin = reports[f"{side}.source_review"]["report"].get("details", {}).get("source_identity", {}).get("logical_source_pin")
            snapshot_pin = reports[f"{side}.snapshot_evidence"]["report"].get("snapshot", {}).get("snapshot_id")
            if _pin(source_pin):
                expected.append({"id": f"{side}.source", "sha256": source_pin})
            if _pin(snapshot_pin):
                expected.append({"id": f"{side}.snapshot", "sha256": snapshot_pin})
        expected.append({"id": "evidence_comparability", "sha256": comparison["content_sha256"]})
        expected.sort(key=lambda item: item["id"])
        if pins != expected:
            raise ValueError("workbench_policy_pins_mismatch")
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError("workbench_policy_report_mismatch") from exc


def _validate_bundle(bundle: Any) -> dict:
    """Validate bounds, fixed shapes, every report pin and the outer bundle pin."""
    try:
        _bounded(bundle)
        detached = copy_json(bundle)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("workbench_"):
            raise
        raise ValueError("workbench_bundle_shape") from exc
    if type(detached) is not dict or set(detached) != _BUNDLE_KEYS:
        raise ValueError("workbench_bundle_shape")
    if (detached["schema"] != "brain-offline-workbench-artifact-bundle.v1"
            or detached["producer_version"] != "offline-workbench-artifacts.v1"
            or type(detached["status"]) is not str or detached["status"] not in {"complete", "partial"}
            or not _pin(detached["request_sha256"]) or not _pin(detached["bundle_sha256"])
            or type(detached["limitations"]) is not list
            or any(type(item) is not str for item in detached["limitations"])):
        raise ValueError("workbench_bundle_shape")
    reports = detached["reports"]
    if type(reports) is not dict or not set(reports) <= _REPORT_IDS or "claim_review" not in reports:
        raise ValueError("workbench_bundle_shape")
    for report_id, item in reports.items():
        if (type(item) is not dict or set(item) != {"producer", "producer_version", "report", "report_sha256", "verification"}
                or type(item["producer"]) is not str or type(item["producer_version"]) is not str
                or type(item["report"]) is not dict or not _pin(item["report_sha256"])
                or type(item["verification"]) is not str
                or item["verification"] not in {"computed", "verified_replay"}
                or hashlib.sha256(_canonical(item["report"])).hexdigest() != item["report_sha256"]):
            raise ValueError("workbench_report_hash_mismatch")
        _validate_native(report_id, item)
    sides = detached["sides"]
    if type(sides) is not dict or set(sides) != {"left", "right"}:
        raise ValueError("workbench_bundle_shape")
    complete = True
    for side_name, side in sides.items():
        if (type(side) is not dict or set(side) != {"status", "reason", "packet", "provenance"}
                or type(side["status"]) is not str or side["status"] not in {"complete", "unknown"}
                or type(side["provenance"]) is not dict):
            raise ValueError("workbench_bundle_shape")
        if side["status"] == "complete":
            if side["reason"] is not None or type(side["packet"]) is not dict:
                raise ValueError("workbench_bundle_shape")
            required = {f"{side_name}.{name}" for name in (
                "source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")}
            if not required <= set(reports):
                raise ValueError("workbench_bundle_shape")
            _check_packet(side_name, side, reports)
        else:
            complete = False
            if (type(side["reason"]) is not str or not re.fullmatch(r"workbench_[a-z0-9_]+", side["reason"])
                    or side["packet"] is not None):
                raise ValueError("workbench_bundle_shape")
    if detached["status"] != ("complete" if complete else "partial"):
        raise ValueError("workbench_bundle_shape")
    expected_report_ids = {"claim_review"}
    if complete:
        expected_report_ids |= _REPORT_IDS - {"claim_review"}
    else:
        for name, side in sides.items():
            if side["status"] == "complete":
                expected_report_ids |= {f"{name}.{kind}" for kind in (
                    "source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")}
    if set(reports) != expected_report_ids:
        raise ValueError("workbench_bundle_shape")
    compatibility = detached["representation_compatibility"]
    comparison = detached["comparison"]
    if complete:
        if (type(compatibility) is not dict or "representation_compatibility" not in reports
                or compatibility != reports["representation_compatibility"]["report"]
                or type(comparison) is not dict or set(comparison) != {"request", "report"}
                or "evidence_comparability" not in reports
                or comparison["report"] != reports["evidence_comparability"]["report"]):
            raise ValueError("workbench_bundle_shape")
        from memecoin_runner import evidence_comparability
        try:
            compare_request = comparison["request"]
            evidence_comparability._object(compare_request, {"schema", "parameters", "left", "right"}, "input_keys")
            compare_parameters = evidence_comparability._object(
                compare_request["parameters"], {"role", "cutoff_ns"}, "parameters_keys")
            cutoff = compare_parameters["cutoff_ns"]
            if (type(compare_request["schema"]) is not str
                    or compare_request["schema"] != "brain-evidence-comparison-input.v1"
                    or type(compare_parameters["role"]) is not str
                    or compare_parameters["role"] != "offline_review"
                    or (cutoff is not None and (type(cutoff) is not int or cutoff < 0))
                    or type(cutoff) is not int
                    or any(side["provenance"].get("cutoff_ns") != cutoff for side in sides.values())):
                raise ValueError("request_shape")
            for name in ("left", "right"):
                if compare_request[name] != sides[name]["packet"]:
                    raise ValueError("packet_binding")
            compare_report = reports["evidence_comparability"]["report"]
            if (compare_report.get("parameters") != compare_parameters
                    or compare_report.get("input_sha256") != _canonical_hash(compare_request)):
                raise ValueError("input_hash")
            if reports["evidence_comparability"]["report"].get("status") not in {
                    "comparable_for_review", "incompatible", "unknown"}:
                raise ValueError("report_status")
            compatibility_report = reports["representation_compatibility"]["report"]
            if (compatibility_report.get("compatibility_status") not in {
                    "declared_compatible", "declared_incompatible", "unknown"}
                    or compatibility_report.get("compatible") is not (
                        compatibility_report["compatibility_status"] == "declared_compatible")):
                raise ValueError("compatibility_status")
            for name in ("left", "right"):
                validated = evidence_comparability.validate_packet(compare_request[name], cutoff_ns=cutoff)
                if compare_report.get("packets", {}).get(name) != validated:
                    raise ValueError("packet_echo")
            if type(compare_report.get("packets")) is not dict or set(compare_report["packets"]) != {"left", "right"}:
                raise ValueError("packet_echo")
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise ValueError("workbench_comparison_request") from exc
    elif compatibility is not None or comparison is not None:
        raise ValueError("workbench_bundle_shape")
    claim_review = detached["claim_review"]
    if (type(claim_review) is not dict or set(claim_review) != {"request", "report"}
            or claim_review["report"] != reports["claim_review"]["report"]):
        raise ValueError("workbench_bundle_shape")
    _validate_policy_request(claim_review["request"], reports)
    if reports["claim_review"]["report"].get("input_sha256") != _canonical_hash(claim_review["request"]):
        raise ValueError("workbench_policy_input_hash")
    raw = _canonical(detached)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("workbench_output_limit")
    unhashed = dict(detached)
    unhashed.pop("bundle_sha256")
    if hashlib.sha256(_canonical(unhashed)).hexdigest() != detached["bundle_sha256"]:
        raise ValueError("workbench_bundle_hash_mismatch")
    return detached


def validate_bundle(bundle: Any) -> dict:
    """Normalize malformed bounded JSON access failures at the validator edge."""
    try:
        return _validate_bundle(bundle)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError) as exc:
        raise ValueError("workbench_bundle_shape") from exc


def _fence(value: Any) -> str:
    encoded = dumps_json(value, indent=2)
    longest = max((len(run) for run in re.findall(r"`+", encoded)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{encoded}\n{fence}"


def render_markdown(bundle: Any) -> str:
    """Render every supplied native result as fenced data under fixed headings."""
    value = validate_bundle(bundle)
    sections = [
        "# Sealed artifact workbench result", "",
        "This is bounded local computation over explicitly supplied artifacts. `computed` means the local producer ran; `verified_replay` means the complete native report matched the supplied expected report. Byte pins provide content integrity only. They do not authenticate producer truth, declared population/window/cohort/review/claim facts, scientific validity, significance, promotion or operational approval.",
        "", "## Bundle status", "", _fence(value["status"]), "",
        "## Request and bundle pins", "", "Request SHA-256:", _fence(value["request_sha256"]), "",
        "Bundle SHA-256:", _fence(value["bundle_sha256"]), "",
        "## Sides", "",
    ]
    for name in ("left", "right"):
        side = value["sides"][name]
        sections.extend([f"### Side {name}", "", "State:", _fence(side["status"]), ""])
        if side["status"] == "unknown":
            sections.extend(["Unknown reason:", _fence(side["reason"]), ""])
        else:
            provenance = side["provenance"]
            sections.extend(["Provenance and declared-versus-reader-derived details:", _fence(provenance), "",
                             "Derived comparison packet:", _fence(side["packet"]), ""])
    sections.extend(["## Representation compatibility", "", _fence(value["representation_compatibility"]), "",
                     "## Evidence comparison", "", _fence(value["comparison"]), "",
                     "## Policy claim review", "", "Full Policy request:", _fence(value["claim_review"]["request"]), "",
                     "Full native Policy report:", _fence(value["claim_review"]["report"]), "",
                     "## Complete native reports", ""])
    for index, report_id in enumerate(sorted(value["reports"]), 1):
        item = value["reports"][report_id]
        sections.extend([f"### Native report {index}", "", "Report id:", _fence(report_id), "",
                         "Producer and version:", _fence({"producer": item["producer"], "producer_version": item["producer_version"]}), "",
                         "Verification and SHA-256:", _fence({"verification": item["verification"], "report_sha256": item["report_sha256"]}), "",
                         "Full native report:", _fence(item["report"]), ""])
    sections.extend(["## Limitations", "", _fence(value["limitations"]), "",
                     "## Complete exact bundle appendix", "", _fence(value), ""])
    result = "\n".join(sections)
    if len(result.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("workbench_output_limit")
    return result
