"""Bounded, pure analysis of explicitly supplied offline diagnostic inputs.

``analyze(request)`` accepts the ``brain-offline-workbench-request.v1`` object
and returns a detached ``brain-offline-workbench-bundle.v1``. Hashes are
SHA-256 over UTF-8 canonical JSON from ``research_dossier_rendering.dumps_json``
(sorted keys, compact separators, Unicode retained, finite numbers only, no
trailing newline). Input hashes cover each input payload, including unused
inputs; request hashes cover the complete request. A stage with
``expected_report`` is verified only when the complete canonical native report
matches. Computed output and verified replay do not establish the truth,
provenance, completeness, or scientific support of caller declarations.

Limits: 1 MiB canonical request; 256 KiB per input payload and expected
report; 16 inputs and stages; nesting depth 32; 100,000 JSON nodes; 2 MiB
bundle. Validation walks values iteratively before copying or serialization.
The API has no IO, registry customization, callable injection, or discovery.

Example::

    from hashlib import sha256
    from memecoin_experience.research_dossier_rendering import dumps_json
    from memecoin_experience.offline_workbench import analyze
    payload = {"decision_ns": 0, "rows": []}
    digest = sha256(dumps_json(payload).encode("utf-8")).hexdigest()
    request = {"schema": "brain-offline-workbench-request.v1",
               "inputs": [{"id": "observations", "payload": payload,
                           "input_sha256": digest}],
               "stages": [{"id": "availability", "adapter": "availability_profile",
                           "input_id": "observations", "parameters": {},
                           "mandatory": True}]}
    bundle = analyze(request)
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any

from memecoin_experience.research_dossier_rendering import copy_json, dumps_json


_REQUEST_SCHEMA = "brain-offline-workbench-request.v1"
_BUNDLE_SCHEMA = "brain-offline-workbench-bundle.v1"
_PRODUCER_VERSION = "offline-workbench.v1"
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_REQUEST = 1 << 20
_MAX_INPUT = 1 << 18
_MAX_OUTPUT = 2 << 20
_MAX_ITEMS = 16
_MAX_DEPTH = 32
_MAX_NODES = 100_000
_ADAPTERS = frozenset({
    "availability_profile", "expected_slot_coverage", "source_value_concordance",
    "evidence_comparability", "claim_review",
})


def _fail(code: str) -> None:
    raise ValueError(code)


def _walk_json(value: Any, *, byte_limit: int, code: str) -> None:
    """Bound exact compact-JSON size without recursion, copying, or wide queues."""
    stack: list[tuple[str, Any, int]] = [("value", value, 0)]
    active: set[int] = set()
    nodes = 0
    size = 0
    decimal_thresholds: dict[int, int] = {}

    def add(amount: int) -> None:
        nonlocal size
        size += amount
        if size > byte_limit:
            _fail(f"{code}_size")

    def string_size(text: str) -> int:
        if len(text) > byte_limit:
            _fail(f"{code}_size")
        total = 2  # JSON quotes.
        for char in text:
            scalar = ord(char)
            if scalar < 0x20:
                total += 2 if char in "\b\f\n\r\t" else 6
            elif char in {'"', "\\"}:
                total += 2
            elif scalar < 0x80:
                total += 1
            elif scalar < 0x800:
                total += 2
            elif 0xD800 <= scalar <= 0xDFFF:
                _fail(f"{code}_unicode")
            elif scalar < 0x10000:
                total += 3
            else:
                total += 4
            if total > byte_limit:
                _fail(f"{code}_size")
        return total

    def integer_digits(value: int) -> int:
        magnitude = abs(value)
        bits = magnitude.bit_length()
        if bits <= 14_000:  # Safely below CPython's default decimal digit cap.
            return len(str(magnitude))
        # The approximation is a safe upper bound. Compare against one power
        # of ten to distinguish the only two possible digit counts.
        upper = (bits * 30103 + 99999) // 100000
        power = decimal_thresholds.get(upper)
        if power is None:
            power = 10 ** (upper - 1)
            if len(decimal_thresholds) >= 4:
                decimal_thresholds.pop(next(iter(decimal_thresholds)))
            decimal_thresholds[upper] = power
        return upper - 1 if magnitude < power else upper

    while stack:
        action, item, depth = stack.pop()
        if action == "leave":
            active.remove(id(item))
            add(1)
            continue
        if action == "container":
            container, iterator = item
            try:
                child = next(iterator)
            except StopIteration:
                stack.append(("leave", container, depth))
                continue
            stack.append(("container", (container, iterator), depth))
            if type(container) is dict:
                key, child = child
                if type(key) is not str:
                    _fail(f"{code}_key")
                nodes += 1
                if nodes > _MAX_NODES:
                    _fail(f"{code}_nodes")
                add(string_size(key))
                add(1)  # Colon.
            stack.append(("value", child, depth + 1))
            continue
        nodes += 1
        if nodes > _MAX_NODES:
            _fail(f"{code}_nodes")
        if depth > _MAX_DEPTH:
            _fail(f"{code}_depth")
        kind = type(item)
        if item is None or kind is bool:
            add(4 if item is None else (4 if item else 5))
            continue
        if kind is int:
            # Reject a number that cannot fit the remaining byte budget
            # before abs(), decimal conversion, or constructing a power of 10.
            if item.bit_length() > (byte_limit - size) * 4:
                _fail(f"{code}_size")
            digits = integer_digits(item)
            add(digits + (1 if item < 0 else 0))
            continue
        if kind is float:
            if not math.isfinite(item):
                _fail(f"{code}_nonfinite")
            add(len(repr(item)))
            continue
        if kind is str:
            add(string_size(item))
            continue
        if kind is list or kind is dict:
            marker = id(item)
            if marker in active:
                _fail(f"{code}_cycle")
            active.add(marker)
            add(1)  # Opening delimiter; closing delimiter is added on leave.
            if kind is list:
                if len(item) > _MAX_NODES:
                    _fail(f"{code}_nodes")
                if len(item) > 1:
                    add(len(item) - 1)
                stack.append(("container", (item, iter(item)), depth))
            else:
                if len(item) > _MAX_NODES:
                    _fail(f"{code}_nodes")
                if len(item) > 1:
                    add(len(item) - 1)
                stack.append(("container", (item, iter(item.items())), depth))
            continue
        _fail(f"{code}_type")


def _canonical(value: Any, *, limit: int, code: str) -> tuple[Any, str]:
    _walk_json(value, byte_limit=limit, code=code)
    try:
        detached = copy_json(value)
        encoded = dumps_json(detached)
    except (ValueError, TypeError, OverflowError, RecursionError):
        _fail(f"{code}_json")
    try:
        size = len(encoded.encode("utf-8"))
    except UnicodeError:
        _fail(f"{code}_unicode")
    if size > limit:
        _fail(f"{code}_size")
    return detached, encoded


def _id(value: Any, code: str) -> str:
    if type(value) is not str or not value or len(value) > 128:
        _fail(code)
    try:
        value.encode("utf-8", "strict")
    except UnicodeError:
        _fail(code)
    return value


def _digest(value: Any, code: str) -> str:
    if type(value) is not str or not _SHA256.fullmatch(value):
        _fail(code)
    return value


def _sha(encoded: str) -> str:
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _native_stage(stage: dict[str, Any], payload: Any) -> dict[str, Any]:
    # Local import keeps validation and request-building usable before sibling
    # integration, while the fixed adapter remains the only execution seam.
    try:
        from memecoin_experience.workbench_adapters import run_adapter
    except ImportError as exc:
        raise ValueError("workbench_adapter_unavailable") from exc
    try:
        result = run_adapter(stage["adapter"], payload, stage["parameters"])
    except Exception as exc:
        message = str(exc)
        if message.startswith("workbench_") and re.fullmatch(r"workbench_[a-z0-9_]+", message):
            raise ValueError(message) from None
        raise ValueError("workbench_adapter_failure") from None
    copied, _ = _canonical(result, limit=_MAX_OUTPUT, code="workbench_adapter_result")
    if type(copied) is not dict or set(copied) != {"adapter", "producer", "producer_version", "report"}:
        _fail("workbench_adapter_contract")
    if copied["adapter"] != stage["adapter"] or type(copied["producer"]) is not str or not copied["producer"]:
        _fail("workbench_adapter_contract")
    if type(copied["producer_version"]) is not str or not copied["producer_version"]:
        _fail("workbench_adapter_contract")
    if type(copied["report"]) is not dict:
        _fail("workbench_adapter_report")
    return copied


def analyze(request: Any) -> dict[str, Any]:
    """Validate, compute, and optionally replay an exact offline request."""
    _walk_json(request, byte_limit=_MAX_REQUEST, code="workbench_request")
    if type(request) is not dict or set(request) != {"schema", "inputs", "stages"}:
        _fail("workbench_request_schema")
    if request["schema"] != _REQUEST_SCHEMA:
        _fail("workbench_request_schema")
    raw_inputs, raw_stages = request["inputs"], request["stages"]
    if type(raw_inputs) is not list or len(raw_inputs) > _MAX_ITEMS:
        _fail("workbench_inputs")
    if type(raw_stages) is not list or len(raw_stages) > _MAX_ITEMS:
        _fail("workbench_stages")

    # Apply narrower leaf limits before the general request is copied or
    # serialized. This also makes the bound effective for repeated large
    # numeric values, not merely for a single large token.
    raw_input_ids: set[str] = set()
    for item in raw_inputs:
        if type(item) is not dict or set(item) != {"id", "payload", "input_sha256"}:
            _fail("workbench_input_schema")
        identity = _id(item["id"], "workbench_input_id")
        if identity in raw_input_ids:
            _fail("workbench_duplicate_input_id")
        raw_input_ids.add(identity)
        _digest(item["input_sha256"], "workbench_input_sha256")
        _walk_json(item["payload"], byte_limit=_MAX_INPUT, code="workbench_input")
    raw_stage_ids: set[str] = set()
    for stage in raw_stages:
        fields = {"id", "adapter", "input_id", "parameters", "mandatory"}
        if type(stage) is not dict or not fields.issubset(stage) or set(stage) - fields - {"expected_report"}:
            _fail("workbench_stage_schema")
        identity = _id(stage["id"], "workbench_stage_id")
        if identity in raw_stage_ids:
            _fail("workbench_duplicate_stage_id")
        raw_stage_ids.add(identity)
        _id(stage["adapter"], "workbench_adapter_id")
        if _id(stage["input_id"], "workbench_input_reference") not in raw_input_ids:
            _fail("workbench_unknown_input_reference")
        if type(stage["parameters"]) is not dict or stage["parameters"]:
            _fail("workbench_parameters")
        if type(stage["mandatory"]) is not bool:
            _fail("workbench_mandatory")
        if "expected_report" in stage:
            _walk_json(stage["expected_report"], byte_limit=_MAX_INPUT, code="workbench_expected_report")

    detached, request_json = _canonical(request, limit=_MAX_REQUEST, code="workbench_request")
    if type(detached) is not dict or set(detached) != {"schema", "inputs", "stages"}:
        _fail("workbench_request_schema")
    if detached["schema"] != _REQUEST_SCHEMA:
        _fail("workbench_request_schema")
    inputs, stages = detached["inputs"], detached["stages"]
    if type(inputs) is not list or len(inputs) > _MAX_ITEMS:
        _fail("workbench_inputs")
    if type(stages) is not list or len(stages) > _MAX_ITEMS:
        _fail("workbench_stages")

    input_map: dict[str, Any] = {}
    input_hashes: dict[str, str] = {}
    for item in inputs:
        if type(item) is not dict or set(item) != {"id", "payload", "input_sha256"}:
            _fail("workbench_input_schema")
        identity = _id(item["id"], "workbench_input_id")
        if identity in input_map:
            _fail("workbench_duplicate_input_id")
        payload, payload_json = _canonical(item["payload"], limit=_MAX_INPUT, code="workbench_input")
        claimed = _digest(item["input_sha256"], "workbench_input_sha256")
        actual = _sha(payload_json)
        if claimed != actual:
            _fail("workbench_input_hash_mismatch")
        input_map[identity] = payload
        input_hashes[identity] = claimed

    stage_ids: set[str] = set()
    parsed_stages: list[dict[str, Any]] = []
    for stage in stages:
        fields = {"id", "adapter", "input_id", "parameters", "mandatory"}
        if type(stage) is not dict or not fields.issubset(stage) or set(stage) - fields - {"expected_report"}:
            _fail("workbench_stage_schema")
        identity = _id(stage["id"], "workbench_stage_id")
        if identity in stage_ids:
            _fail("workbench_duplicate_stage_id")
        stage_ids.add(identity)
        adapter = _id(stage["adapter"], "workbench_adapter_id")
        input_id = _id(stage["input_id"], "workbench_input_reference")
        if input_id not in input_map:
            _fail("workbench_unknown_input_reference")
        if type(stage["parameters"]) is not dict or stage["parameters"]:
            _fail("workbench_parameters")
        if type(stage["mandatory"]) is not bool:
            _fail("workbench_mandatory")
        copied_stage = {key: copy_json(stage[key]) for key in fields}
        if "expected_report" in stage:
            expected, _ = _canonical(stage["expected_report"], limit=_MAX_INPUT, code="workbench_expected_report")
            copied_stage["expected_report"] = expected
        parsed_stages.append(copied_stage)

    # All hashes and references are checked before any producer is called.
    bundle_stages: list[dict[str, Any]] = []
    mandatory_failed = False
    for stage in parsed_stages:
        common = {key: stage[key] for key in ("id", "adapter", "input_id", "parameters", "mandatory")}
        if stage["adapter"] not in _ADAPTERS:
            error = "workbench_unknown_adapter"
            result = None
        else:
            try:
                result = _native_stage(stage, input_map[stage["input_id"]])
                error = ""
            except ValueError as exc:
                candidate = str(exc)
                error = candidate if re.fullmatch(r"workbench_[a-z0-9_]+", candidate) else "workbench_adapter_failure"
                result = None
        if result is None:
            if stage["mandatory"]:
                mandatory_failed = True
                continue
            bundle_stages.append({**common, "status": "unknown", "verification": "unknown", "reason": error})
            continue
        report_json = dumps_json(result["report"])
        verified = False
        if "expected_report" in stage:
            expected_json = dumps_json(stage["expected_report"])
            if expected_json != report_json:
                if stage["mandatory"]:
                    mandatory_failed = True
                    continue
                bundle_stages.append({**common, "status": "unknown", "verification": "unknown", "reason": "workbench_report_mismatch"})
                continue
            verified = True
        bundle_stages.append({
            **common,
            "status": "complete",
            "verification": "verified_replay" if verified else "computed",
            "producer": result["producer"],
            "producer_version": result["producer_version"],
            "report": result["report"],
            "report_sha256": _sha(report_json),
        })
    if mandatory_failed:
        _fail("workbench_mandatory_stage_failed")

    bundle: dict[str, Any] = {
        "schema": _BUNDLE_SCHEMA,
        "producer_version": _PRODUCER_VERSION,
        "status": "partial" if any(s["status"] == "unknown" for s in bundle_stages) else "complete",
        "request_sha256": _sha(request_json),
        "inputs": [
            {"id": identity, "input_sha256": input_hashes[identity], "verification": "verified"}
            for identity in sorted(input_map)
        ],
        "stages": sorted(bundle_stages, key=lambda item: item["id"]),
        "limitations": [
            "Input hashes verify canonical supplied payload bytes; they do not establish source provenance or declared truth.",
            "Computed results and exact report replay do not establish source completeness, scientific support, or comparability.",
            "Only the explicitly supplied inputs and fixed offline adapters are represented; no undisclosed artifacts are verified.",
        ],
    }
    encoded = dumps_json(bundle)
    if len(encoded.encode("utf-8")) > _MAX_OUTPUT:
        _fail("workbench_output_size")
    bundle["bundle_sha256"] = _sha(encoded)
    if len(dumps_json(bundle).encode("utf-8")) > _MAX_OUTPUT:
        _fail("workbench_output_size")
    return bundle
