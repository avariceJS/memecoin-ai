"""Safe presentation for bounded offline-workbench bundles.

Example request construction: encode a synthetic payload with
``research_dossier_rendering.dumps_json(payload)`` and hash its UTF-8 bytes
with SHA-256; place that digest in ``input_sha256`` and reference its id from
an allowlisted stage. The digest checks supplied input integrity. A computed
stage means the local producer ran; verified replay means its complete report
matched ``expected_report``. None establishes declared observation truth or
scientific support.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from .research_dossier_rendering import copy_json, dumps_json


_HEX = re.compile(r"[0-9a-f]{64}\Z")
_BUNDLE_KEYS = {
    "schema", "producer_version", "status", "request_sha256", "inputs",
    "stages", "limitations", "bundle_sha256",
}
_ADAPTERS = frozenset({
    "availability_profile", "expected_slot_coverage", "source_value_concordance",
    "evidence_comparability", "claim_review",
})
_NATIVE_ADAPTERS = frozenset({"evidence_comparability", "claim_review"})


def _string_size(value: str) -> int:
    """Return UTF-8 JSON string size without allocating an encoded copy."""
    size = 2
    for char in value:
        point = ord(char)
        if 0xD800 <= point <= 0xDFFF:
            raise ValueError("workbench_bundle_unicode")
        if char in {'"', "\\", "\b", "\f", "\n", "\r", "\t"}:
            size += 2
        elif point < 0x20:
            size += 6
        elif point < 0x80:
            size += 1
        elif point < 0x800:
            size += 2
        elif point < 0x10000:
            size += 3
        else:
            size += 4
        if size > 2 * 1024 * 1024:
            raise ValueError("workbench_output_limit")
    return size


def _bounded(value: Any) -> None:
    """Validate JSON types, cycles, node count and encoded size before copying."""
    stack = [(value, 0, False)]
    active: set[int] = set()
    scheduled = 1
    encoded_size = 0
    while stack:
        current, depth, leaving = stack.pop()
        if leaving:
            active.remove(id(current))
            continue
        if depth > 32:
            raise ValueError("workbench_output_limit")
        kind = type(current)
        if current is None:
            encoded_size += 4
        elif kind is bool:
            encoded_size += 4 if current else 5
        elif kind is int:
            bits = current.bit_length()
            digits = (bits * 30_103 + 99_999) // 100_000
            encoded_size += max(1, digits) + (1 if current < 0 else 0)
        elif kind is float:
            if not math.isfinite(current):
                raise ValueError("workbench_bundle_nonfinite")
            encoded_size += len(repr(current))
        elif kind is str:
            encoded_size += _string_size(current)
        elif kind is list or kind is dict:
            marker = id(current)
            if marker in active:
                raise ValueError("workbench_bundle_cycle")
            active.add(marker)
            stack.append((current, depth, True))
            count = len(current)
            if scheduled + count > 100_000:
                raise ValueError("workbench_output_limit")
            scheduled += count
            encoded_size += 2 + max(0, count - 1)
            if kind is list:
                stack.extend((child, depth + 1, False) for child in reversed(current))
            else:
                for key in reversed(current):
                    if type(key) is not str:
                        raise ValueError("workbench_bundle_shape")
                    encoded_size += _string_size(key) + 1
                    if encoded_size > 2 * 1024 * 1024:
                        raise ValueError("workbench_output_limit")
                    stack.append((current[key], depth + 1, False))
        else:
            raise ValueError("workbench_bundle_type")
        if encoded_size > 2 * 1024 * 1024:
            raise ValueError("workbench_output_limit")


def _shape(bundle: Any) -> dict[str, Any]:
    _bounded(bundle)
    try:
        detached = copy_json(bundle)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_bundle_shape") from exc
    if not isinstance(detached, dict) or set(detached) != _BUNDLE_KEYS:
        raise ValueError("workbench_bundle_shape")
    if (detached.get("schema") != "brain-offline-workbench-bundle.v1"
            or detached.get("producer_version") != "offline-workbench.v1"
            or not isinstance(detached.get("status"), str)
            or detached["status"] not in {"complete", "partial"}
            or not isinstance(detached.get("request_sha256"), str)
            or not _HEX.fullmatch(detached["request_sha256"])
            or not isinstance(detached.get("bundle_sha256"), str)
            or not _HEX.fullmatch(detached["bundle_sha256"])):
        raise ValueError("workbench_bundle_shape")
    if not isinstance(detached.get("limitations"), list) or any(
        not isinstance(item, str) for item in detached["limitations"]
    ):
        raise ValueError("workbench_bundle_shape")
    inputs = detached.get("inputs")
    stages = detached.get("stages")
    if (not isinstance(inputs, list) or len(inputs) > 16
            or not isinstance(stages, list) or len(stages) > 16):
        raise ValueError("workbench_bundle_shape")
    input_ids: list[str] = []
    for item in inputs:
        if (not isinstance(item, dict) or set(item) != {"id", "input_sha256", "verification"}
                or not isinstance(item.get("id"), str) or not item["id"] or len(item["id"]) > 128
                or not isinstance(item.get("input_sha256"), str)
                or not _HEX.fullmatch(item["input_sha256"])
                or item.get("verification") != "verified"):
            raise ValueError("workbench_bundle_shape")
        input_ids.append(item["id"])
    if len(set(input_ids)) != len(input_ids) or input_ids != sorted(input_ids):
        raise ValueError("workbench_bundle_shape")
    stage_ids: list[str] = []
    for item in stages:
        if not isinstance(item, dict):
            raise ValueError("workbench_bundle_shape")
        stage_ids.append(item.get("id"))
        base = {"id", "adapter", "input_id", "parameters", "mandatory", "status", "verification"}
        if (not isinstance(item.get("id"), str) or not item["id"] or len(item["id"]) > 128
                or not isinstance(item.get("adapter"), str) or not item["adapter"] or len(item["adapter"]) > 128
                or item.get("input_id") not in input_ids
                or item.get("parameters") != {}
                or type(item.get("mandatory")) is not bool):
            raise ValueError("workbench_bundle_shape")
        if item.get("status") == "complete":
            if (set(item) != base | {"producer", "producer_version", "report", "report_sha256"}
                    or item["adapter"] not in _ADAPTERS
                    or not isinstance(item.get("verification"), str)
                    or item["verification"] not in {"computed", "verified_replay"}
                    or not isinstance(item.get("producer"), str)
                    or not isinstance(item.get("producer_version"), str)
                    or not isinstance(item.get("report"), dict)
                    or not isinstance(item.get("report_sha256"), str)
                    or not _HEX.fullmatch(item["report_sha256"])):
                raise ValueError("workbench_bundle_shape")
        elif item.get("status") == "unknown":
            if (set(item) != base | {"reason"} or item.get("verification") != "unknown"
                    or item.get("mandatory") is True or not isinstance(item.get("reason"), str)):
                raise ValueError("workbench_bundle_shape")
        else:
            raise ValueError("workbench_bundle_shape")
    if (any(not isinstance(stage_id, str) for stage_id in stage_ids)
            or len(set(stage_ids)) != len(stage_ids) or stage_ids != sorted(stage_ids)):
        raise ValueError("workbench_bundle_shape")
    has_unknown = any(stage["status"] == "unknown" for stage in stages)
    if (detached["status"] == "complete") == has_unknown:
        raise ValueError("workbench_bundle_shape")
    try:
        encoded = dumps_json(detached).encode("utf-8")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_bundle_shape") from exc
    if len(encoded) > 2 * 1024 * 1024:
        raise ValueError("workbench_output_limit")
    for stage in detached["stages"]:
        if stage["status"] == "complete":
            report_digest = hashlib.sha256(dumps_json(stage["report"]).encode("utf-8")).hexdigest()
            if stage["report_sha256"] != report_digest:
                raise ValueError("workbench_report_hash_mismatch")
    unhashed = dict(detached)
    unhashed.pop("bundle_sha256")
    bundle_digest = hashlib.sha256(dumps_json(unhashed).encode("utf-8")).hexdigest()
    if detached["bundle_sha256"] != bundle_digest:
        raise ValueError("workbench_bundle_hash_mismatch")
    return detached


def _fence(value: Any) -> str:
    encoded = dumps_json(value, indent=2)
    longest = max((len(run) for run in re.findall(r"`+", encoded)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}json\n{encoded}\n{fence}"


def render_markdown(bundle: dict) -> str:
    """Render a validated bundle as readable Markdown with a complete data appendix."""
    detached = _shape(bundle)
    sections = [
        "# Offline workbench result", "",
        "This view presents supplied values as data. Input hashes check byte-independent canonical input integrity; computed means the local producer ran, and verified replay means the full native report matched the supplied expectation. Neither proves declared observation truth, provenance, completeness, comparability, or scientific support.",
        "", "Bundle state:", _fence(detached["status"]), "",
        "", "## Bundle pins", "", "Request SHA-256 (full value):", _fence(detached["request_sha256"]), "",
        "Bundle SHA-256 (full value):", _fence(detached["bundle_sha256"]), "",
        "## Inputs", "",
    ]
    for index, item in enumerate(detached["inputs"], start=1):
        sections.extend([f"### Input {index}", "", "Input id:", _fence(item["id"]), "",
                         "Verification:", _fence(item["verification"]), "",
                         "Input SHA-256 (full value):", _fence(item["input_sha256"]), ""])
    sections.extend(["## Stages", ""])
    for index, item in enumerate(detached["stages"], start=1):
        sections.extend([f"### Stage {index}", "", "Stage id:", _fence(item["id"]), "",
                         "State:", _fence(item["status"]), "",
                         "Verification:", _fence(item["verification"]), "",
                         "Adapter:", _fence(item["adapter"]), "",
                         "Input id:", _fence(item["input_id"]), "",
                         "Parameters:", _fence(item["parameters"]), "",
                         "Mandatory:", _fence(item["mandatory"]), ""])
        if item["status"] == "complete":
            report = item["report"]
            sections.extend(["Producer:", _fence(item["producer"]), "",
                             "Producer version:", _fence(item["producer_version"]), "",
                             "Report SHA-256 (full value):", _fence(item["report_sha256"]), ""])
            if item["adapter"] in _NATIVE_ADAPTERS:
                # Native producer reports intentionally keep their own schema.
                # Render real fields and never imply a missing synthesized summary.
                for label, key in (("Native status:", "status"), ("Native reasons:", "reasons"),
                                   ("Native parameters:", "parameters"), ("Native support:", "support"),
                                   ("Native summary:", "summary"), ("Native claim outcomes / reasons:", "claims"),
                                   ("Native limitations:", "limitations")):
                    if key in report:
                        sections.extend([label, _fence(report[key]), ""])
            else:
                sections.extend(["Native summary:", _fence(report.get("summary")), "",
                                 "Native support / details:", _fence(report.get("details", report.get("support"))), "",
                                 "Native limitations:", _fence(report.get("limitations", [])), ""])
            sections.extend(["Complete native report:", _fence(report), ""])
        else:
            sections.extend(["Reason:", _fence(item["reason"]), ""])
    sections.extend(["## Bundle limitations", "", _fence(detached["limitations"]), "",
                     "## Complete exact bundle", "", _fence(detached), ""])
    result = "\n".join(sections)
    if len(result.encode("utf-8")) > 2 * 1024 * 1024:
        raise ValueError("workbench_output_limit")
    return result
