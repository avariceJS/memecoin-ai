"""Fixed, bounded bindings to the published immutable Snapshot readers.

This module deliberately does not validate artifact contents itself.  It checks
the request/resource envelope, calls the accepted readers, and verifies their
complete native result pins before exposing the reports.
"""

from __future__ import annotations

import json
from pathlib import Path
from copy import deepcopy
from .workbench_rendering import _bounded as _core_bounded


_MAX_REQUEST_BYTES = 1 * 1024 * 1024
_MAX_REPORT_BYTES = 2 * 1024 * 1024
_MAX_DEPTH = 32
_MAX_NODES = 100_000
_MAX_ROWS = 100_000
_MAX_PARTITIONS = 4096


def _fail(code: str) -> None:
    raise ValueError(f"workbench_{code}")


def _measure(value, *, code):
    """Require finite JSON and enforce structural bounds without changing it."""
    try:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError, UnicodeError) as exc:
        raise ValueError(f"workbench_{code}") from exc
    nodes = 0
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if nodes > _MAX_NODES or depth > _MAX_DEPTH:
            _fail("resource_limit")
        if type(item) is dict:
            stack.extend((key, depth + 1) for key in item)
            stack.extend((child, depth + 1) for child in item.values())
        elif type(item) is list:
            stack.extend((child, depth + 1) for child in item)
    return encoded


def _manifest(store, pin, kind):
    """Read only bounded metadata for count preflight before native traversal."""
    if type(store) is not str or not store or type(pin) is not str or len(pin) != 64:
        _fail("request_schema")
    if any(ch not in "0123456789abcdef" for ch in pin):
        _fail("request_schema")
    if kind == "snapshot":
        path = Path(store) / "snapshots" / f"{pin}.json"
    else:
        path = Path(store) / "observation-sources" / f"{pin}.json"
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_REPORT_BYTES + 1)
        if len(raw) > _MAX_REPORT_BYTES:
            _fail("resource_limit")
        manifest = json.loads(raw)
    except ValueError as exc:
        if str(exc).startswith("workbench_"):
            raise
        _fail("native_reader")
    except (OSError, TypeError, RecursionError) as exc:
        raise ValueError("workbench_native_reader") from exc
    _measure(manifest, code="native_report")
    count_key = "decisions" if kind == "snapshot" else "records"
    count = manifest.get(count_key) if type(manifest) is dict else None
    parts = manifest.get("partitions") if type(manifest) is dict else None
    if type(count) is not int or not 0 <= count <= _MAX_ROWS:
        _fail("resource_limit")
    if type(parts) is not list or len(parts) > _MAX_PARTITIONS:
        _fail("resource_limit")
    if any(type(part) is not dict or type(part.get("count")) is not int
           or part["count"] < 0 for part in parts):
        _fail("native_manifest")
    if sum(part["count"] for part in parts) != count:
        _fail("native_manifest")
    return manifest


def _preflight_snapshot(reference):
    from .storage import Snapshot

    _manifest(reference["store"], reference["pin"], "snapshot")
    snapshot = Snapshot(reference["store"], reference["pin"])
    if type(snapshot.manifest.get("decisions")) is not int or not 0 <= snapshot.manifest["decisions"] <= _MAX_ROWS:
        _fail("resource_limit")
    if len(snapshot.parts) > _MAX_PARTITIONS:
        _fail("resource_limit")
    return snapshot


def _preflight_source(store, pin, role):
    from .observations import Source

    _manifest(store, pin, "source")
    source = Source(store, pin, role=role)
    if type(source.manifest.get("records")) is not int or not 0 <= source.manifest["records"] <= _MAX_ROWS:
        _fail("resource_limit")
    if len(source.parts) > _MAX_PARTITIONS:
        _fail("resource_limit")
    return source


def _verify_hash(report, *, field, schema, digest):
    if type(report) is not dict or report.get("schema") != schema:
        _fail("native_schema")
    value = report.get(field)
    if type(value) is not str or len(value) != 64 or any(ch not in "0123456789abcdef" for ch in value):
        _fail("native_hash")
    body = {key: item for key, item in report.items() if key != field}
    if digest(body) != value:
        _fail("native_hash")


def _validate_payload(adapter_id, payload):
    if type(payload) is not dict:
        _fail("request_schema")
    if adapter_id == "snapshot_evidence":
        if set(payload) not in (
            {"store", "pin", "role", "sources"},
            {"store", "pin", "role", "sources", "max_rows"},
            {"store", "pin", "role", "sources", "max_partitions"},
            {"store", "pin", "role", "sources", "max_rows", "max_partitions"},
        ):
            _fail("request_schema")
        if type(payload.get("sources")) is not list:
            _fail("request_schema")
        return payload
    if adapter_id == "split_snapshot_review":
        if set(payload) != {"snapshot_ref", "review"} or type(payload.get("snapshot_ref")) is not dict or type(payload.get("review")) is not dict:
            _fail("request_schema")
        return payload
    if adapter_id == "source_review":
        if set(payload) not in (
            {"schema", "source", "parameters"},
            {"schema", "source", "parameters", "expectations"},
        ) or payload.get("schema") != "senses-source-review-request-v1":
            _fail("request_schema")
        if type(payload.get("source")) is not dict or type(payload.get("parameters")) is not dict:
            _fail("request_schema")
        return payload
    if adapter_id == "representation_inspection":
        required = {"store", "snapshot_pin", "expected_schema"}
        allowed = required | {"expected_profile", "source_store", "row_chunk"}
        if not required <= set(payload) or set(payload) - allowed:
            _fail("request_schema")
        if type(payload["store"]) is not str or type(payload["snapshot_pin"]) is not str or type(payload["expected_schema"]) is not dict:
            _fail("request_schema")
        if "source_store" in payload and type(payload["source_store"]) is not str:
            _fail("request_schema")
        if "expected_profile" in payload and type(payload["expected_profile"]) is not str:
            _fail("request_schema")
        if "row_chunk" in payload and (type(payload["row_chunk"]) is not int or not 1 <= payload["row_chunk"] <= 4096):
            _fail("request_schema")
        return payload
    _fail("unknown_adapter")


def run_reader(adapter_id, payload, parameters):
    """Run one fixed published strict reader on detached finite JSON input."""
    if type(adapter_id) is not str or adapter_id not in {"snapshot_evidence", "split_snapshot_review", "representation_inspection", "source_review"}:
        _fail("unknown_adapter")
    if type(parameters) is not dict or parameters != {}:
        _fail("parameters")
    try:
        _core_bounded(payload)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        if "nonfinite" in str(exc):
            _fail("request_schema")
        raise ValueError("workbench_resource_limit") from exc
    request_bytes = _measure(payload, code="request_schema")
    if len(request_bytes) > _MAX_REQUEST_BYTES:
        _fail("resource_limit")
    detached = json.loads(request_bytes)
    request = _validate_payload(adapter_id, detached)
    request_before = deepcopy(request)

    try:
        if adapter_id == "snapshot_evidence":
            _preflight_snapshot(request)
            declared = _manifest(request["store"], request["pin"], "snapshot").get("binding", {}).get("sources", [])
            if type(declared) is list:
                supplied = {ref.get("pin"): ref for ref in request["sources"] if type(ref) is dict}
                for source in declared:
                    if type(source) is dict and source.get("kind") == "observations" and source.get("pin") in supplied:
                        _preflight_source(supplied[source["pin"]].get("store"), source["pin"], supplied[source["pin"]].get("role"))
            from .snapshot_evidence import read
            producer, version = "memecoin_experience.snapshot_evidence.read", "1"
            report = read(request)
            schema = "brain-snapshot-evidence.v1"
            hash_field = "content_sha256"
            from .snapshot_evidence import _content_hash
            expected = lambda body: _content_hash(body)
        elif adapter_id == "split_snapshot_review":
            _preflight_snapshot(request["snapshot_ref"])
            declared = _manifest(request["snapshot_ref"]["store"], request["snapshot_ref"]["pin"], "snapshot").get("binding", {}).get("sources", [])
            supplied = {ref.get("pin"): ref for ref in request["snapshot_ref"].get("sources", []) if type(ref) is dict}
            if type(declared) is list:
                for source in declared:
                    if type(source) is dict and source.get("kind") == "observations" and source.get("pin") in supplied:
                        _preflight_source(supplied[source["pin"]].get("store"), source["pin"], supplied[source["pin"]].get("role"))
            from .split_review import analyze_artifacts
            producer, version = "memecoin_experience.split_review.analyze_artifacts", "1"
            report = analyze_artifacts(request)
            schema = "brain-snapshot-split-review.v1"
            hash_field = "content_sha256"
            from .split_snapshot_binding import _digest
            expected = _digest
        elif adapter_id == "representation_inspection":
            _preflight_snapshot({"store": request["store"], "pin": request["snapshot_pin"]})
            if "source_store" in request:
                snapshot_manifest = _manifest(request["store"], request["snapshot_pin"], "snapshot")
                refs = snapshot_manifest.get("binding", {}).get("sources", [])
                for source in refs if type(refs) is list else []:
                    if type(source) is dict and source.get("kind") == "observations":
                        _preflight_source(request["source_store"], source.get("pin"), "train")
            from .representation_inspection import SCHEMA, inspect_snapshot
            producer, version = "memecoin_experience.representation_inspection.inspect_snapshot", "1"
            kwargs = {key: request[key] for key in ("expected_profile", "source_store", "row_chunk") if key in request}
            report = inspect_snapshot(request["store"], request["snapshot_pin"], expected_schema=request["expected_schema"], **kwargs)
            schema = SCHEMA
            hash_field = "result_sha256"
            from .storage import digest as expected
        else:
            from .source_review import inspect, RESULT_SCHEMA, _canonical_hash
            producer, version = "memecoin_experience.source_review.inspect", "1"
            report = inspect(request)
            schema = RESULT_SCHEMA
            hash_field = "content_sha256"
            expected = _canonical_hash
        if request != request_before:
            _fail("native_mutation")
        try:
            _core_bounded(report)
        except (ValueError, TypeError, RecursionError, OverflowError) as exc:
            raise ValueError("workbench_native_report") from exc
        _measure(report, code="native_report")
        if len(json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")) > _MAX_REPORT_BYTES:
            _fail("resource_limit")
        _verify_hash(report, field=hash_field, schema=schema, digest=expected)
    except ValueError as exc:
        if str(exc).startswith("workbench_"):
            raise
        raise ValueError("workbench_native_reader") from exc
    except (OSError, KeyError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("workbench_native_reader") from exc
    # The report remains the complete native object; no normalization/coercion.
    return {"adapter": adapter_id, "producer": producer, "producer_version": version, "report": report}
