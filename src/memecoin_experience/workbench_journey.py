"""Compose strict Source-to-claim evidence from explicit immutable artifacts.

This module is deliberately explicit: it reads only caller-named artifacts,
preserves complete native reports, and derives comparison packets from those
reports. Population, window, cohort, split-review, and claim declarations stay
caller supplied. No report establishes provider truth or scientific meaning.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from copy import deepcopy
from typing import Any

from memecoin_experience import representation_compatibility
from memecoin_experience.research_dossier_rendering import copy_json, dumps_json
from memecoin_experience.workbench_artifacts import run_reader
from memecoin_experience.workbench_rendering import _bounded
from memecoin_runner.claim_review_contract import canonical_sha256
from memecoin_runner.evidence_packet import canonical_json
from memecoin_experience.storage import Snapshot, digest as cortex_digest
from memecoin_experience.workbench_adapters import run_adapter
from memecoin_runner import claim_review


_REQUEST_SCHEMA = "brain-offline-workbench-artifact-request.v1"
_BUNDLE_SCHEMA = "brain-offline-workbench-artifact-bundle.v1"
_PRODUCER_VERSION = "offline-workbench-artifacts.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_HORIZON_NS = re.compile(r"@([0-9]+)ns\Z")
_SIDES = ("left", "right")
_SIDE_KEYS = {
    "mandatory", "source_request", "snapshot_ref", "inspection", "review",
    "population", "window", "cohort",
}
_REPORT_IDS = {
    f"{side}.{kind}"
    for side in _SIDES
    for kind in ("source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection")
} | {"representation_compatibility", "evidence_comparability", "claim_review"}
_STATUS_MAP = {
    "brain-experience-v2": {
        "observed": "observed", "pending": "censored", "censored": "censored",
        "missing_future": "missing", "unsupported": "unknown",
    },
    "brain-experience-v3": {
        "exact": "observed", "lower_bound": "censored", "masked": "missing",
        "pending": "censored",
    },
}
_LIMITATIONS = [
    "This bundle records bounded local computation and exact supplied artifact bytes; it does not authenticate provider truth.",
    "Population, window, cohort, split-review choices, and claim definitions remain caller declarations.",
    "A complete roster means the complete finite roster in the supplied snapshot only; it does not establish population completeness.",
    "Byte hashes and metadata comparability do not establish independence, causality, significance, improvement, or promotion eligibility.",
    "supported_for_review is a Policy computation disposition, not verification of an arbitrary scientific predicate.",
    "Historical replay and declared source lineage do not establish online point-in-time truth or provider truth.",
]


def _fail(code: str) -> None:
    raise ValueError(f"workbench_{code}")


def _json_bytes(value: Any) -> bytes:
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_json") from exc


def _sha(value: Any) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _valid_pin(value: Any) -> bool:
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _object(value: Any, keys: set[str], code: str) -> dict:
    if type(value) is not dict or set(value) != keys:
        _fail(code)
    return value


def _validate_request(value: Any) -> dict:
    try:
        _bounded(value)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        if "nonfinite" in str(exc):
            _fail("request_schema")
        _fail("resource_limit")
    raw = _json_bytes(value)
    if len(raw) > 1 * 1024 * 1024:
        _fail("resource_limit")
    request = copy_json(value)
    if type(request) is not dict or set(request) not in (
        {"schema", "parameters", "sides", "claims"},
        {"schema", "parameters", "sides", "claims", "expected_reports"},
    ):
        _fail("request_schema")
    if request.get("schema") != _REQUEST_SCHEMA:
        _fail("request_schema")
    parameters = _object(request.get("parameters"), {"role", "profile", "cutoff_ns"}, "request_schema")
    if parameters["role"] != "offline_review" or type(parameters["role"]) is not str:
        _fail("request_schema")
    if type(parameters["profile"]) is not str or not parameters["profile"].strip():
        _fail("request_schema")
    cutoff = parameters["cutoff_ns"]
    if type(cutoff) is not int or cutoff < 0:
        _fail("request_schema")
    sides = _object(request.get("sides"), set(_SIDES), "request_schema")
    for name in _SIDES:
        side = _object(sides[name], _SIDE_KEYS, "request_schema")
        if type(side["mandatory"]) is not bool:
            _fail("request_schema")
        if type(side["cohort"]) is not str or not side["cohort"].strip():
            _fail("request_schema")
        population = side["population"]
        if population is not None and (
            type(population) is not dict or set(population) != {"id", "definition_sha256"}
            or type(population["id"]) is not str or not population["id"]
            or not _valid_pin(population["definition_sha256"])
        ):
            _fail("request_schema")
        window = side["window"]
        if window is not None and (
            type(window) is not dict or set(window) != {"start_ns", "end_ns"}
            or type(window["start_ns"]) is not int or type(window["end_ns"]) is not int
            or window["start_ns"] < 0 or window["start_ns"] >= window["end_ns"]
        ):
            _fail("request_schema")
        for key in ("source_request", "snapshot_ref", "inspection", "review"):
            if side[key] is not None and type(side[key]) is not dict:
                _fail("request_schema")
    if type(request["claims"]) is not list:
        _fail("request_schema")
    if "expected_reports" in request:
        expected = request["expected_reports"]
        if type(expected) is not dict or set(expected) - _REPORT_IDS:
            _fail("expected_reports")
        for report in expected.values():
            if type(report) is not dict:
                _fail("expected_reports")
            try:
                _bounded(report)
            except (ValueError, TypeError, RecursionError, OverflowError) as exc:
                raise ValueError("workbench_expected_reports") from exc
    # Validate full Policy claim definitions before optional-side errors can be
    # converted to an unknown side.
    try:
        claim_review.prepare({
            "schema": "brain-claim-review-input.v1",
            "parameters": {
                "role": "offline_review", "profile": parameters["profile"],
                "cutoff_ns": cutoff,
            },
            "evidence": [], "claims": request["claims"],
        })
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_claim_request") from exc
    return request


def _canonical_report_hash(report: dict) -> str:
    return hashlib.sha256(_json_bytes(report)).hexdigest()


def _add_report(reports: dict, report_id: str, wrapped: dict, expected: dict) -> dict:
    report = wrapped["report"]
    full_sha = _canonical_report_hash(report)
    verification = "computed"
    if report_id in expected:
        if _json_bytes(report) != _json_bytes(expected[report_id]):
            _fail("expected_report_mismatch")
        verification = "verified_replay"
    item = {
        "producer": wrapped["producer"],
        "producer_version": wrapped["producer_version"],
        "report": report,
        "report_sha256": full_sha,
        "verification": verification,
    }
    reports[report_id] = item
    return report


def _reader(reader_id: str, payload: dict) -> dict:
    return run_reader(reader_id, payload, {})


def _side_prerequisite(side: dict, key: str, side_name: str) -> dict:
    value = side[key]
    if value is None:
        _fail(f"side_missing_{key}")
    return value


def _side_reports(name: str, side: dict, request: dict, reports: dict, expected: dict):
    """Read and cross-bind one side, returning its complete native reports."""
    source_req = _side_prerequisite(side, "source_request", name)
    snapshot_ref = _side_prerequisite(side, "snapshot_ref", name)
    inspection_req = _side_prerequisite(side, "inspection", name)
    review = _side_prerequisite(side, "review", name)
    if (type(source_req.get("source")) is not dict
            or type(snapshot_ref.get("sources")) is not list
            or type(snapshot_ref.get("role")) is not str):
        _fail("side_identity")
    source_identity = source_req["source"]
    if type(source_identity.get("store")) is not str or type(source_identity.get("pin")) is not str:
        _fail("side_identity")
    if source_identity.get("role") != "train" or snapshot_ref.get("role") != "train":
        _fail("composite_role_unsupported")
    matching = [ref for ref in snapshot_ref["sources"] if type(ref) is dict
                and ref.get("kind") == "observations"
                and ref.get("pin") == source_identity.get("pin")]
    if len(matching) != 1:
        _fail("side_source_binding")
    source_ref = matching[0]
    if (source_ref.get("store") != source_identity["store"]
            or source_ref.get("role") != source_identity["role"]):
        _fail("side_source_binding")
    if (inspection_req.get("store") != snapshot_ref.get("store")
            or inspection_req.get("snapshot_pin") != snapshot_ref.get("pin")):
        _fail("side_snapshot_binding")
    if inspection_req.get("expected_profile") is not None and inspection_req["expected_profile"] != request["parameters"]["profile"]:
        _fail("side_profile_mismatch")
    if ("source_store" in inspection_req
            and inspection_req["source_store"] != source_identity["store"]):
        _fail("side_source_binding")
    cutoff = request["parameters"]["cutoff_ns"]
    source_parameters = source_req.get("parameters")
    if type(source_parameters) is not dict or source_parameters.get("cutoff_ns") != cutoff:
        _fail("side_cutoff_mismatch")
    source_profile = source_parameters.get("profile")
    inspection_profile = inspection_req.get("expected_profile")
    if (source_profile is not None and inspection_profile is not None
            and source_profile != inspection_profile):
        _fail("side_profile_mismatch")

    # Preserve each actual full native report before composing derived evidence.
    source_wrapped = _reader("source_review", source_req)
    source_report = _add_report(reports, f"{name}.source_review", source_wrapped, expected)
    source_binding = source_report.get("details", {}).get("manifest", {}).get("binding", {})
    if source_report.get("parameters", {}).get("cutoff_ns") != cutoff or source_binding.get("cutoff_ns", cutoff + 1) < cutoff:
        _fail("side_cutoff_mismatch")

    snapshot_wrapped = _reader("snapshot_evidence", snapshot_ref)
    snapshot_report = _add_report(reports, f"{name}.snapshot_evidence", snapshot_wrapped, expected)
    snapshot_cutoff = snapshot_report.get("binding", {}).get("cutoff_ns")
    if snapshot_cutoff != cutoff:
        _fail("side_cutoff_mismatch")

    split_wrapped = _reader("split_snapshot_review", {"snapshot_ref": snapshot_ref, "review": review})
    split_report = _add_report(reports, f"{name}.split_snapshot_review", split_wrapped, expected)

    inspection_wrapped = _reader("representation_inspection", inspection_req)
    inspection_report = _add_report(reports, f"{name}.representation_inspection", inspection_wrapped, expected)
    if inspection_report.get("cutoff_ns") != cutoff:
        _fail("side_cutoff_mismatch")
    if inspection_report.get("role") != "train":
        _fail("composite_role_unsupported")
    descriptor = inspection_report.get("profile", {}).get("descriptor")
    if descriptor is not None and descriptor.get("name") != request["parameters"]["profile"]:
        _fail("side_profile_mismatch")
    if descriptor is None and inspection_req.get("expected_profile") is not None:
        _fail("side_profile_mismatch")

    # A separate strict Snapshot read exposes the exact persisted roster with
    # the native expected schema already checked by representation inspection.
    snapshot = Snapshot(snapshot_ref["store"], snapshot_ref["pin"], expected_schema=inspection_req["expected_schema"])
    if snapshot.manifest.get("binding", {}).get("cutoff_ns") != cutoff:
        _fail("side_cutoff_mismatch")
    return {
        "source_review": source_report,
        "snapshot_evidence": snapshot_report,
        "split_snapshot_review": split_report,
        "representation_inspection": inspection_report,
        "snapshot": snapshot,
        "source_pin": source_identity["pin"],
        "source_role": source_identity["role"],
    }


def _target_axis(schema: dict) -> list[dict] | None:
    targets = schema.get("targets")
    if type(targets) is not list or not targets:
        return None
    output = []
    for target in targets:
        if type(target) is not dict or type(target.get("name")) is not str:
            return None
        horizon = target.get("horizon_ns")
        if horizon is None and type(target.get("kind")) is str:
            match = _HORIZON_NS.search(target["kind"])
            if match is not None:
                horizon = int(match.group(1))
        if type(horizon) is not int or horizon < 0:
            return None
        output.append({
            "id": target["name"],
            "definition_sha256": hashlib.sha256(canonical_json(target)).hexdigest(),
            "horizon_ns": horizon,
        })
    return output


def _clock_axis(schema: dict) -> dict | None:
    version = schema.get("schema")
    if version == "brain-experience-v2":
        # v2 persists decision_ns and a declared availability basis.
        return {"unit": "ns", "basis": "decision_ns", "availability": schema.get("availability")}
    if version == "brain-experience-v3":
        domain = schema.get("coordinate_domain")
        sample_contract = schema.get("sample_contract")
        if (type(domain) is not dict or domain.get("unit") not in {"ns", "nanoseconds", "unix_ns"}
                or type(sample_contract) is not dict
                or sample_contract.get("decision_rule") != "actual_utc_decision_or_null_only_for_historical_replay_v1"):
            return None
        return {"unit": "ns", "basis": sample_contract["decision_rule"], "availability": schema.get("availability")}
    return None


def _mask_semantics(schema: dict) -> str:
    mapping = _STATUS_MAP.get(schema.get("schema"))
    if mapping is None:
        return "unknown"
    return canonical_json({
        "sample_contract": schema.get("sample_contract"),
        "target_status_mapping": mapping,
    }).decode("utf-8")


def _derive_packet(name: str, side: dict, native: dict, cutoff: int) -> dict:
    inspection = native["representation_inspection"]
    schema = inspection["schema_contract"]
    targets = _target_axis(schema)
    clock = _clock_axis(schema)
    profile_descriptor = inspection.get("profile", {}).get("descriptor")
    representation = {
        "profile": profile_descriptor.get("name") if type(profile_descriptor) is dict else "unknown",
        "schema_sha256": inspection["schema_pin"],
        "mask_semantics": _mask_semantics(schema),
    }
    if representation["mask_semantics"] == "unknown":
        representation_axis = None
    else:
        representation_axis = representation
    axes = {
        "population": side["population"],
        "window": side["window"],
        "targets": targets,
        "representation": representation_axis,
        "clock": clock,
    }
    rows_native = native["snapshot_evidence"].get("rows")
    if type(rows_native) is not list:
        _fail("snapshot_rows")
    window = side["window"]
    for row in rows_native:
        decision = row.get("decision_ns") if type(row) is dict else None
        if type(decision) is not int or decision < 0:
            _fail("snapshot_row_schema")
        if window is not None and not window["start_ns"] <= decision < window["end_ns"]:
            _fail("window_roster_mismatch")
    mapping = _STATUS_MAP.get(schema.get("schema"))
    names = [item["name"] for item in schema.get("targets", [])] if targets is not None else None
    rows = []
    if mapping is not None and names is not None:
        if len(rows_native) * len(names) > 100_000:
            _fail("resource_limit")
        for row in rows_native:
            decision = row.get("decision_ns")
            identity = row.get("id")
            pool = row.get("pool")
            statuses = row.get("target_status")
            if (type(decision) is not int or decision < 0 or type(identity) is not str
                    or type(pool) is not str or type(statuses) is not list or len(statuses) != len(names)):
                _fail("snapshot_row_schema")
            if window is not None and not window["start_ns"] <= decision < window["end_ns"]:
                _fail("window_roster_mismatch")
            for target_name, source_status in zip(names, statuses, strict=True):
                if type(source_status) is not str or source_status not in mapping:
                    _fail("target_status_unknown")
                rows.append({
                    "decision_id": canonical_json([pool, identity]).decode("utf-8"),
                    "cohort": side["cohort"],
                    "target": target_name,
                    "decision_ns": decision,
                    "status": mapping[source_status],
                })
    else:
        # Unsupported legacy targets have no defensible name/horizon mapping.
        # Keep the axis/roster incomplete and do not synthesize rows.
        targets = None
        axes["targets"] = None
    rows.sort(key=lambda row: (row["decision_id"], row["target"]))
    counts: dict[tuple[str, str], dict[str, int]] = {}
    for row in rows:
        key = (row["cohort"], row["target"])
        count = counts.setdefault(key, {"total": 0, "observed": 0, "censored": 0, "missing": 0, "unknown": 0})
        count["total"] += 1
        count[row["status"]] += 1
    declared_counts = [
        {"cohort": cohort, "target": target, **count}
        for (cohort, target), count in sorted(counts.items())
    ] if rows else []
    declaration = {
        "axes": axes,
        "roster_complete": targets is not None and mapping is not None,
        "rows": rows,
        "declared_counts": declared_counts,
    }
    report_inputs = {
        "source_review": native["source_review"],
        "snapshot_evidence": native["snapshot_evidence"],
        "split_snapshot_review": native["split_snapshot_review"],
        "representation_inspection": native["representation_inspection"],
    }
    input_text = canonical_json(report_inputs).decode("utf-8")
    input_sha = hashlib.sha256(input_text.encode("utf-8")).hexdigest()
    artifact_obj = {
        "schema": "brain-evidence-packet.v1",
        "input_sha256": input_sha,
        "declaration": declaration,
    }
    artifact_text = canonical_json(artifact_obj).decode("utf-8")
    packet = {
        "packet_id": name,
        "artifact": {
            "sha256": hashlib.sha256(artifact_text.encode("utf-8")).hexdigest(),
            "json_text": artifact_text,
        },
        "input": {"sha256": input_sha, "json_text": input_text},
        "declaration": declaration,
    }
    status_counts = Counter(
        status for row in rows_native for status in row.get("target_status", [])
        if type(status) is str
    )
    provenance = {
        "source_pin": native["source_pin"],
        "source_role": native["source_role"],
        "snapshot_pin": native["snapshot_evidence"]["snapshot"]["snapshot_id"],
        "profile_status": inspection.get("profile", {}).get("status"),
        "source_truth": inspection.get("lineage", {}).get("source_truth"),
        "roster_semantics": (
            "complete_finite_supplied_snapshot_roster"
            if targets is not None and mapping is not None
            else "finite_snapshot_roster_target_mapping_unknown"
        ),
        "population_status": "declared" if side["population"] is not None else "unknown",
        "window_status": "declared" if side["window"] is not None else "unknown",
        "cohort_status": "declared",
        "review_status": "declared",
        "declared_population": deepcopy(side["population"]),
        "declared_window": deepcopy(side["window"]),
        "declared_cohort": side["cohort"],
        "declared_review": deepcopy(side["review"]),
        "target_status_mapping": deepcopy(mapping) if mapping is not None else None,
        "original_status_counts": dict(sorted(status_counts.items())),
        "decision_clock": "persisted_decision_ns",
        "cutoff_ns": cutoff,
    }
    return {"packet": packet, "provenance": provenance}


def _compatibility(left: dict, right: dict, cutoff: int) -> dict:
    uses = []
    for native in (left, right):
        report = native["representation_inspection"]
        uses.append({
            "schema": report["schema_contract"],
            "role": report["role"],
            "cutoff_ns": report["cutoff_ns"],
            "snapshot_pin": report["snapshot_pin"],
            "profile": report.get("profile", {}).get("descriptor"),
            "dependency_semantics": dumps_json(report["dependency_semantics"]),
        })
    payload = {"left": uses[0], "right": uses[1]}
    before = _json_bytes(payload)
    try:
        _bounded(payload)
        report = representation_compatibility.analyze(payload)
        _bounded(report)
        report = copy_json(report)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_native_compatibility") from exc
    if before != _json_bytes(payload):
        _fail("native_mutation")
    if (report.get("schema") != "experience-representation-compatibility-v1"
            or report.get("result_sha256") != cortex_digest({k: v for k, v in report.items() if k != "result_sha256"})):
        _fail("native_hash")
    return {
        "adapter": "representation_compatibility",
        "producer": "memecoin_experience.representation_compatibility.analyze",
        "producer_version": "1",
        "report": report,
    }


def _policy_payload(request: dict, reports: dict, comparison: dict | None, compatibility: dict | None):
    evidence = []
    if comparison is not None and compatibility is not None:
        assertions = [{
            "key": "comparable_for_review",
            "status": (
                "supported" if comparison["status"] == "comparable_for_review"
                and compatibility["compatibility_status"] == "declared_compatible"
                else "contradicted" if comparison["status"] == "incompatible"
                or compatibility["compatibility_status"] == "declared_incompatible"
                else "unknown"
            ),
            "verification": "verified_from_supplied_bytes",
        }]
        pins = []
        for side in _SIDES:
            for kind in ("source_review", "snapshot_evidence", "split_snapshot_review", "representation_inspection"):
                report_id = f"{side}.{kind}"
                if report_id in reports:
                    pins.append({"id": f"{report_id}.report", "sha256": reports[report_id]["report_sha256"]})
        for report_id in ("representation_compatibility", "evidence_comparability"):
            if report_id in reports:
                pins.append({"id": f"{report_id}.report", "sha256": reports[report_id]["report_sha256"]})
        for side in _SIDES:
            source_identity = reports.get(f"{side}.source_review", {}).get("report", {}).get("details", {}).get("source_identity", {})
            source_pin = source_identity.get("logical_source_pin")
            if _valid_pin(source_pin):
                pins.append({"id": f"{side}.source", "sha256": source_pin})
        for side in _SIDES:
            snap = reports[f"{side}.snapshot_evidence"]["report"].get("snapshot", {})
            pin = snap.get("snapshot_id")
            if _valid_pin(pin):
                pins.append({"id": f"{side}.snapshot", "sha256": pin})
        pins.append({"id": "evidence_comparability", "sha256": comparison["content_sha256"]})
        pins.sort(key=lambda item: item["id"])
        content = {
            "schema": "brain-workbench-comparison-evidence.v1",
            "kind": "workbench_comparison",
            "parameters": {
                "role": "offline_review",
                "profile": request["parameters"]["profile"],
                "as_of_ns": request["parameters"]["cutoff_ns"],
            },
            "input_pins": pins,
            "assertions": assertions,
            "support": comparison["support"],
            "limitations": [
                "The assertion qualifies only the computed comparison and representation metadata.",
                "Population, window, cohort, source truth and claim predicates remain declared or unverified.",
                "Byte identity does not establish producer truth, independence, causality or scientific validity.",
            ],
            "native": {
                "comparison": comparison,
                "representation_compatibility": compatibility,
            },
        }
        evidence.append({"id": "comparison", "sha256": canonical_sha256(content), "content": content})
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {
            "role": "offline_review", "profile": request["parameters"]["profile"],
            "cutoff_ns": request["parameters"]["cutoff_ns"],
        },
        "evidence": evidence,
        "claims": deepcopy(request["claims"]),
    }


def analyze_artifacts(request: Any) -> dict:
    """Read, derive and compare an explicit pair of sealed artifact sides.

    Replaying a prior result means supplying complete native reports in
    ``expected_reports``. A first request with ``claims: []`` exposes the
    computed Policy evidence pin for explicit requirements in a later request.
    """
    request = _validate_request(request)
    reports: dict[str, dict] = {}
    expected = request.get("expected_reports", {})
    side_results: dict[str, dict] = {}
    side_native: dict[str, dict] = {}
    sides_complete = True
    for name in _SIDES:
        side = request["sides"][name]
        # Keep a side's native reports private until its reads and derived
        # packet have all succeeded. Optional failures must not expose a
        # prefix of an otherwise incomplete side in the bundle or Policy pins.
        staged_reports: dict[str, dict] = {}
        try:
            native = _side_reports(name, side, request, staged_reports, expected)
            derived = _derive_packet(name, side, native, request["parameters"]["cutoff_ns"])
            reports.update(staged_reports)
            side_native[name] = native
            side_results[name] = {
                "status": "complete", "reason": None,
                "packet": derived["packet"], "provenance": derived["provenance"],
            }
        except (ValueError, OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
            reason = str(exc).split(":", 1)[0]
            if reason in {
                "workbench_expected_report_mismatch", "workbench_expected_report_missing",
                "workbench_side_identity", "workbench_side_source_binding",
                "workbench_side_snapshot_binding", "workbench_side_cutoff_mismatch",
                "workbench_side_profile_mismatch", "workbench_composite_role_unsupported",
                "workbench_window_roster_mismatch", "workbench_resource_limit",
            }:
                raise
            if side["mandatory"]:
                if isinstance(exc, ValueError) and str(exc).startswith("workbench_"):
                    raise
                raise ValueError("workbench_native_reader") from exc
            if not reason.startswith("workbench_"):
                reason = "workbench_native_reader"
            side_results[name] = {
                "status": "unknown", "reason": reason,
                "packet": None,
                "provenance": {
                    "population_status": "declared" if side["population"] is not None else "unknown",
                    "window_status": "declared" if side["window"] is not None else "unknown",
                    "cohort_status": "declared",
                },
            }
            sides_complete = False
    compatibility_wrapped = None
    comparison_wrapped = None
    if sides_complete:
        compatibility_wrapped = _compatibility(side_native["left"], side_native["right"], request["parameters"]["cutoff_ns"])
        compatibility = _add_report(reports, "representation_compatibility", compatibility_wrapped, expected)
        packets = {name: side_results[name]["packet"] for name in _SIDES}
        comparison_request = {
            "schema": "brain-evidence-comparison-input.v1",
            "parameters": {
                "role": "offline_review", "cutoff_ns": request["parameters"]["cutoff_ns"],
            },
            "left": packets["left"], "right": packets["right"],
        }
        comparison_wrapped = run_adapter("evidence_comparability", comparison_request, {})
        comparison = _add_report(reports, "evidence_comparability", comparison_wrapped, expected)
        comparison_value = {"request": comparison_request, "report": comparison}
    else:
        compatibility = None
        comparison_value = None

    claim_request = _policy_payload(request, reports, comparison if sides_complete else None,
                                    compatibility if sides_complete else None)
    claim_wrapped = run_adapter("claim_review", claim_request, {})
    claim_report = _add_report(reports, "claim_review", claim_wrapped, expected)

    if expected and set(expected) - set(reports):
        _fail("expected_report_missing")
    status = "complete" if sides_complete else "partial"
    result = {
        "schema": _BUNDLE_SCHEMA,
        "producer_version": _PRODUCER_VERSION,
        "status": status,
        "request_sha256": hashlib.sha256(_json_bytes(request)).hexdigest(),
        "sides": side_results,
        "representation_compatibility": compatibility,
        "comparison": comparison_value,
        "claim_review": {"request": claim_request, "report": claim_report},
        "reports": {key: reports[key] for key in sorted(reports)},
        "limitations": list(_LIMITATIONS),
    }
    try:
        _bounded(result)
        result["bundle_sha256"] = hashlib.sha256(_json_bytes(result)).hexdigest()
        _bounded(result)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_output_limit") from exc
    if len(_json_bytes(result)) > 2 * 1024 * 1024:
        _fail("output_limit")
    return result
