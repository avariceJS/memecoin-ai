"""Fixed, offline adapters for existing descriptive research producers."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from memecoin_experience import availability_profile, expected_slot_coverage, source_value_concordance
from memecoin_experience.research_dossier_rendering import copy_json, dumps_json
from memecoin_runner import claim_linked_review, claim_review, evidence_comparability


_ADAPTERS: dict[str, tuple[Callable[[dict], dict], str, str]] = {
    "availability_profile": (availability_profile.analyze, "memecoin_experience.availability_profile", "availability_profile.v1"),
    "expected_slot_coverage": (expected_slot_coverage.analyze, "memecoin_experience.expected_slot_coverage", "expected_slot_coverage.v1"),
    "source_value_concordance": (source_value_concordance.analyze, "memecoin_experience.source_value_concordance", "source_value_concordance.v1"),
}

_NATIVE_ADAPTERS: dict[str, tuple[Callable[[dict], dict], str, str, str, str]] = {
    "evidence_comparability": (
        evidence_comparability.analyze,
        "memecoin_runner.evidence_comparability",
        "evidence-comparability.v1",
        "brain-evidence-comparability.v1",
        "evidence_comparability",
    ),
    "claim_review": (
        claim_review.analyze,
        "memecoin_runner.claim_review",
        "claim-review.v1",
        "brain-claim-review.v1",
        "claim_review",
    ),
    "claim_linked_review": (
        claim_linked_review.analyze,
        "memecoin_runner.claim_linked_review",
        "claim-linked-review.v1",
        "brain-claim-linked-review.v1",
        "claim_linked_review",
    ),
}


def _native_canonical(value: Any) -> bytes:
    """Use the published producers' sorted, compact, finite UTF-8 JSON form."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def _run_native_adapter(adapter_id: str, payload: Any, producer_info: tuple) -> dict:
    producer, producer_name, version, schema, kind = producer_info
    try:
        detached = copy_json(payload)
        before = _native_canonical(detached)
    except (ValueError, TypeError, RecursionError, OverflowError, UnicodeError) as exc:
        raise ValueError("workbench_adapter_payload") from exc
    if not isinstance(detached, dict):
        raise ValueError("workbench_adapter_payload")
    try:
        native_report = producer(detached)
        after = _native_canonical(detached)
        report = copy_json(native_report)
    except Exception as exc:
        raise ValueError("workbench_adapter_producer_invalid") from exc
    if before != after:
        raise ValueError("workbench_adapter_input_mutated")
    if (type(report) is not dict or report.get("schema") != schema
            or report.get("kind") != kind):
        raise ValueError("workbench_adapter_report")
    try:
        input_hash = hashlib.sha256(before).hexdigest()
        if type(report.get("input_sha256")) is not str or report["input_sha256"] != input_hash:
            raise ValueError("workbench_adapter_input_hash_mismatch")
        content = dict(report)
        supplied_content_hash = content.pop("content_sha256", None)
        actual_content_hash = hashlib.sha256(_native_canonical(content)).hexdigest()
    except (ValueError, TypeError, RecursionError, OverflowError, UnicodeError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("workbench_"):
            raise
        raise ValueError("workbench_adapter_report") from exc
    if type(supplied_content_hash) is not str or supplied_content_hash != actual_content_hash:
        raise ValueError("workbench_adapter_content_hash_mismatch")
    return {
        "adapter": adapter_id,
        "producer": producer_name,
        "producer_version": version,
        "report": report,
    }


def run_adapter(adapter_id: str, payload: Any, parameters: Any) -> dict:
    """Run one allowlisted pure producer and return its full detached report.

    Input hashes are independently checked against canonical JSON of the exact
    supplied payload. Producer errors are converted to stable workbench codes.
    """
    if not isinstance(adapter_id, str) or adapter_id not in _ADAPTERS:
        if not isinstance(adapter_id, str) or adapter_id not in _NATIVE_ADAPTERS:
            raise ValueError("workbench_unknown_adapter")
    if not isinstance(parameters, dict) or parameters:
        raise ValueError("workbench_adapter_parameters")
    if adapter_id in _NATIVE_ADAPTERS:
        return _run_native_adapter(adapter_id, payload, _NATIVE_ADAPTERS[adapter_id])
    try:
        detached = copy_json(payload)
        before = dumps_json(detached)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_adapter_payload") from exc
    if not isinstance(detached, dict):
        raise ValueError("workbench_adapter_payload")
    producer, producer_name, version = _ADAPTERS[adapter_id]
    try:
        native_report = producer(detached)
        after = dumps_json(detached)
        report = copy_json(native_report)
    except Exception as exc:
        raise ValueError("workbench_adapter_producer_invalid") from exc
    if before != after:
        raise ValueError("workbench_adapter_input_mutated")
    if (not isinstance(report, dict)
            or set(report) != {"schema", "kind", "input_sha256", "summary", "details", "limitations"}
            or report.get("schema") != "brain-research-diagnostic.v1"
            or report.get("kind") != adapter_id
            or not isinstance(report.get("summary"), dict)
            or not isinstance(report.get("details"), (dict, list))
            or not isinstance(report.get("limitations"), list)
            or any(not isinstance(item, str) for item in report["limitations"])):
        raise ValueError("workbench_adapter_report")
    try:
        native_hash = report.get("input_sha256")
        actual_hash = hashlib.sha256(before.encode("utf-8")).hexdigest()
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_adapter_report") from exc
    if not isinstance(native_hash, str) or native_hash != actual_hash:
        raise ValueError("workbench_adapter_input_hash_mismatch")
    return {
        "adapter": adapter_id,
        "producer": producer_name,
        "producer_version": version,
        "report": report,
    }
