"""Fixed, offline adapters for existing descriptive research producers."""

from __future__ import annotations

import hashlib
from typing import Any, Callable

from memecoin_experience import availability_profile, expected_slot_coverage, source_value_concordance
from memecoin_experience.research_dossier_rendering import copy_json, dumps_json


_ADAPTERS: dict[str, tuple[Callable[[dict], dict], str, str]] = {
    "availability_profile": (availability_profile.analyze, "memecoin_experience.availability_profile", "availability_profile.v1"),
    "expected_slot_coverage": (expected_slot_coverage.analyze, "memecoin_experience.expected_slot_coverage", "expected_slot_coverage.v1"),
    "source_value_concordance": (source_value_concordance.analyze, "memecoin_experience.source_value_concordance", "source_value_concordance.v1"),
}


def run_adapter(adapter_id: str, payload: Any, parameters: Any) -> dict:
    """Run one allowlisted pure producer and return its full detached report.

    Input hashes are independently checked against canonical JSON of the exact
    supplied payload. Producer errors are converted to stable workbench codes.
    """
    if not isinstance(adapter_id, str) or adapter_id not in _ADAPTERS:
        raise ValueError("workbench_unknown_adapter")
    if not isinstance(parameters, dict) or parameters:
        raise ValueError("workbench_adapter_parameters")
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
