"""Bounded history of explicit native representation inspections and use declarations."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

from . import representation_compatibility, representation_inspection
from .storage import canonical, digest, object_path, safe_path

_REQUEST = "representation-contract-series-request-v1"
_RESULT = "representation-contract-series-result-v1"
_MAX_INPUT = 131072
_MAX_OUTPUT = 2097152
_MAX_METADATA = 262144
_MAX_ARTIFACTS = 2097152
_INT_DIGITS = 128
_PIN = re.compile(r"[0-9a-f]{64}\Z")
_INSPECTION_KEYS = {"store", "snapshot_pin", "expected_schema", "expected_profile", "source_store", "row_chunk"}


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("representation_series_duplicate_key")
        result[key] = value
    return result


def _parse_int(value):
    if len(value.lstrip("-")) > _INT_DIGITS:
        raise ValueError("representation_series_integer_limit")
    return int(value)


def _reject_constant(_value):
    raise ValueError("representation_series_nonfinite")


def _validate_json(value, seen=None):
    if seen is None:
        seen = set()
    if value is None or type(value) in (str, bool, int):
        if type(value) is int and len(str(abs(value))) > _INT_DIGITS:
            raise ValueError("representation_series_integer_limit")
        return
    if type(value) is float:
        if value != value or abs(value) == float("inf"):
            raise ValueError("representation_series_nonfinite")
        return
    if type(value) not in (dict, list):
        raise ValueError("representation_series_json_type")
    ident = id(value)
    if ident in seen:
        raise ValueError("representation_series_cycle")
    seen.add(ident)
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("representation_series_json_key")
            _validate_json(item, seen)
    else:
        for item in value:
            _validate_json(item, seen)
    seen.remove(ident)


def _encoded(value):
    try:
        _validate_json(value)
        raw = canonical(value)
    except ValueError as exc:
        if str(exc).startswith("representation_series_"):
            raise
        raise ValueError("representation_series_json_encoding") from None
    except (TypeError, RecursionError):
        raise ValueError("representation_series_json_encoding") from None
    if len(raw) > _MAX_INPUT:
        raise ValueError("representation_series_input_bytes")
    return raw


def _label(value, labels):
    if type(value) is not str or not value or len(value) > 128 or len(value.encode("utf-8")) > 512:
        raise ValueError("representation_series_label")
    if value in labels:
        raise ValueError("representation_series_duplicate_label")
    labels.add(value)


def _preflight(job):
    """Stat and parse only explicit native references before invoking the authenticating reader."""
    store = safe_path(job["store"])
    pin = job["snapshot_pin"]
    if not isinstance(pin, str) or not _PIN.fullmatch(pin):
        raise ValueError("representation_series_snapshot_pin")
    manifest_path = safe_path(store / "snapshots" / (pin + ".json"))
    if manifest_path.stat().st_size > _MAX_METADATA:
        raise ValueError("representation_series_metadata_budget")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"), object_pairs_hook=_pairs,
                              parse_int=_parse_int, parse_constant=_reject_constant)
    except (OSError, json.JSONDecodeError, ValueError, RecursionError):
        raise ValueError("representation_series_snapshot_metadata") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("partitions"), list):
        # Catalog-backed shapes are not safely bounded by the v1 direct-reference preflight.
        raise ValueError("representation_series_catalog_preflight_unsupported")
    parts = manifest["partitions"]
    if len(parts) > 8 or type(manifest.get("decisions")) is not int or manifest["decisions"] > 256:
        raise ValueError("representation_series_snapshot_budget")
    if any(not isinstance(item, dict) or type(item.get("count")) is not int or item["count"] < 0
           for item in parts) or sum(item["count"] for item in parts) > 256:
        raise ValueError("representation_series_snapshot_budget")
    schema = job["expected_schema"]
    if (not isinstance(schema, dict) or not isinstance(schema.get("features"), list)
            or not isinstance(schema.get("targets"), list) or type(schema.get("context")) is not int
            or len(schema["features"]) > 32 or len(schema["targets"]) > 16 or schema["context"] > 32):
        raise ValueError("representation_series_schema_budget")
    if type(job.get("row_chunk", 256)) is not int or not 1 <= job.get("row_chunk", 256) <= 256:
        raise ValueError("representation_series_row_chunk")
    if job.get("source_store") is not None:
        raise ValueError("representation_series_source_store_preflight_unsupported")
    artifact_bytes = 0
    for item in parts:
        part_pin = item.get("pin")
        if not isinstance(part_pin, str) or not _PIN.fullmatch(part_pin):
            raise ValueError("representation_series_partition_pin")
        root = object_path(store, part_pin)
        inventory_path = safe_path(root / "manifest.json")
        if inventory_path.stat().st_size > _MAX_METADATA:
            raise ValueError("representation_series_metadata_budget")
        try:
            inventory = json.loads(inventory_path.read_text(encoding="utf-8"), object_pairs_hook=_pairs,
                                   parse_int=_parse_int, parse_constant=_reject_constant)
        except (OSError, json.JSONDecodeError, ValueError, RecursionError):
            raise ValueError("representation_series_partition_metadata") from None
        if not isinstance(inventory, dict):
            raise ValueError("representation_series_partition_metadata")
        artifact_bytes += inventory_path.stat().st_size
        for name, size in inventory.items():
            if name not in {"partition.json", "rows.jsonl", "x.f64", "y.f64"}:
                raise ValueError("representation_series_partition_inventory")
            if type(size) is not str or not _PIN.fullmatch(size):
                raise ValueError("representation_series_partition_inventory")
            artifact = safe_path(root / name)
            if artifact.stat().st_size > _MAX_ARTIFACTS:
                raise ValueError("representation_series_artifact_budget")
            artifact_bytes += artifact.stat().st_size
            if artifact_bytes > _MAX_ARTIFACTS:
                raise ValueError("representation_series_artifact_budget")
            if name in {"partition.json", "rows.jsonl"}:
                with artifact.open("rb") as stream:
                    for line in stream:
                        if len(line) > _MAX_METADATA:
                            raise ValueError("representation_series_metadata_budget")
    if len(manifest_path.read_bytes()) + artifact_bytes > _MAX_ARTIFACTS:
        raise ValueError("representation_series_artifact_budget")


def _inspection_fingerprint(report):
    return digest({
        "kind": "inspection", "native_schema": report["schema"], "native_version": report["version"],
        "schema_contract": report["schema_contract"], "profile": report["profile"],
        "role": report["role"], "availability": report["availability"],
        "dependency_semantics": report["dependency_semantics"],
    })


def _use_fingerprint(description):
    use = description["use"]
    return digest({
        "kind": "declared_use", "native_schema": description["schema"],
        "schema_contract": use["schema"], "profile": description["profile"],
        "profile_status": description["profile_status"], "role": use["role"],
        "dependency_semantics": use["dependency_semantics"],
        "verification_status": description["verification_status"],
        "availability_status": description["availability_status"],
        "representation_identity_status": description["representation_identity_status"],
    })


def _segments(entries, channel, fingerprints):
    segments, previous = [], None
    occurrences = {}
    for index, entry in enumerate(entries):
        fp = fingerprints[index]
        if fp is None:
            previous = None
            continue
        if fp not in occurrences:
            occurrences[fp] = index
        if previous is not None and previous["fingerprint"] == fp:
            previous["end_index"] = index
            previous["end_label"] = entry["label"]
            previous["labels"].append(entry["label"])
        else:
            prior = next((s for s in reversed(segments) if s["fingerprint"] == fp), None)
            between = fingerprints[prior["end_index"] + 1:index] if prior else []
            previous = {
                "fingerprint": fp, "start_index": index, "end_index": index,
                "start_label": entry["label"], "end_label": entry["label"],
                "labels": [entry["label"]], "first_occurrence_index": occurrences[fp],
                "prior_occurrence_index": prior["start_index"] if prior else None,
                "recurs_after_change": prior is not None and any(item is not None for item in between),
                "recurs_after_missing": prior is not None and any(item is None for item in between),
            }
            segments.append(previous)
    return {"channel": channel, "segments": segments}


def analyze(payload):
    """Analyze declared ordered entries without mutating input or writing artifacts."""
    raw = _encoded(payload)
    if not isinstance(payload, dict) or set(payload) != {"schema", "entries"} or payload["schema"] != _REQUEST:
        raise ValueError("representation_series_request_fields")
    entries = payload["entries"]
    if not isinstance(entries, list) or len(entries) > 16:
        raise ValueError("representation_series_entry_limit")
    labels, results, inspection_fps, use_fps = set(), [], [], []
    total_rows = 0
    for item in entries:
        if isinstance(item, dict) and item.get("inspection") is not None:
            if (set(item) != {"label", "inspection", "use"}
                    or not isinstance(item["inspection"], dict)
                    or set(item["inspection"]) - _INSPECTION_KEYS
                    or not {"store", "snapshot_pin", "expected_schema"} <= set(item["inspection"])):
                raise ValueError("representation_series_inspection_fields")
            _preflight(item["inspection"])
            manifest = json.loads((safe_path(item["inspection"]["store"]) / "snapshots" /
                                   (item["inspection"]["snapshot_pin"] + ".json")).read_text())
            if type(manifest.get("decisions")) is int:
                total_rows += manifest["decisions"]
    if total_rows > 4096:
        raise ValueError("representation_series_total_row_budget")
    total_rows = 0
    for index, item in enumerate(entries):
        if not isinstance(item, dict) or set(item) != {"label", "inspection", "use"}:
            raise ValueError("representation_series_entry_fields")
        _label(item["label"], labels)
        inspection_job, use = item["inspection"], item["use"]
        if inspection_job is None and use is None:
            results.append({"index": index, "label": item["label"], "status": "missing", "inspection_request": None, "use_request": None})
            inspection_fps.append(None); use_fps.append(None); continue
        record = {"index": index, "label": item["label"], "status": "observed",
                  "inspection_request": inspection_job, "use_request": use}
        if inspection_job is not None:
            if not isinstance(inspection_job, dict) or set(inspection_job) - _INSPECTION_KEYS or not {"store", "snapshot_pin", "expected_schema"} <= set(inspection_job):
                raise ValueError("representation_series_inspection_fields")
            report = representation_inspection.inspect_snapshot(
                inspection_job["store"], inspection_job["snapshot_pin"],
                expected_schema=inspection_job["expected_schema"],
                expected_profile=inspection_job.get("expected_profile"),
                source_store=inspection_job.get("source_store"), row_chunk=inspection_job.get("row_chunk", 256),
            )
            total_rows += report["rows"]
            if total_rows > 4096:
                raise ValueError("representation_series_total_row_budget")
            record["inspection"] = report
            record["inspection_fingerprint"] = _inspection_fingerprint(report)
            inspection_fps.append(record["inspection_fingerprint"])
        else:
            inspection_fps.append(None)
        if use is not None:
            description = representation_compatibility.describe_use(use)
            record["declared_use"] = description
            record["declared_use_fingerprint"] = _use_fingerprint(description)
            use_fps.append(record["declared_use_fingerprint"])
        else:
            use_fps.append(None)
        results.append(record)
    repeats = []
    seen = {}
    for record in results:
        if record["status"] == "missing":
            continue
        signature = digest({"inspection_request": record["inspection_request"], "use_request": record["use_request"]})
        native_pins = []
        result_pins = []
        if "inspection" in record:
            native_pins.append(record["inspection"]["snapshot_pin"])
            native_pins.extend(part["pin"] for part in record["inspection"]["partition_pins"])
            result_pins.append(record["inspection"]["result_sha256"])
        if "declared_use" in record:
            result_pins.append(digest(record["declared_use"]))
        if signature in seen:
            repeats.append({"index": record["index"], "label": record["label"], "prior_index": seen[signature][0],
                           "request_digest": signature, "snapshot_pins": native_pins,
                           "result_pins": result_pins, "repeat": True})
        else:
            seen[signature] = (record["index"], native_pins)
    result = {
        "schema": _RESULT, "version": 1, "request": payload, "request_digest": digest(payload),
        "ordering_semantics": "Caller declaration order and labels only; no event, availability, receipt, or chronology is inferred.",
        "entries": results,
        "channels": [_segments(results, "inspection", inspection_fps), _segments(results, "declared_use", use_fps)],
        "repeats": repeats,
        "limitations": ["Inspection and declared-use contracts are separate channels.",
                        "Support counts and denominators remain per entry; no pooling or missing-as-zero inference is performed.",
                        "Equal contract fingerprints do not establish equal support, provenance, cutoff, or independent evidence.",
                        "Native declared-use descriptions remain declared_only; no trend or scientific-validity claim is made."],
    }
    result["result_digest"] = digest(result)
    encoded = canonical(result)
    if len(encoded) > _MAX_OUTPUT:
        raise ValueError("representation_series_output_bytes")
    return result


def _read_input(path):
    if ".." in Path(path).parts:
        raise ValueError("representation_series_path_traversal")
    path = safe_path(path)
    if path.stat().st_size > _MAX_INPUT:
        raise ValueError("representation_series_input_bytes")
    raw = path.read_bytes()
    if len(raw) > _MAX_INPUT:
        raise ValueError("representation_series_input_bytes")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                          parse_int=_parse_int, parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise ValueError("representation_series_input_json") from None


def _write_output(path, input_path, payload, result):
    if ".." in Path(path).parts or ".." in Path(input_path).parts:
        raise ValueError("representation_series_path_traversal")
    target = safe_path(path)
    source = safe_path(input_path)
    if target == source or (target.exists() and os.path.samefile(target, source)):
        raise ValueError("representation_series_output_alias")
    for entry in payload["entries"]:
        job = entry["inspection"]
        if job is not None:
            store = safe_path(job["store"])
            if target == store or store in target.parents:
                raise ValueError("representation_series_output_native_custody")
            if job.get("source_store") is not None:
                source_store = safe_path(job["source_store"])
                if target == source_store or source_store in target.parents:
                    raise ValueError("representation_series_output_native_custody")
    data = canonical(result)
    if len(data) > _MAX_OUTPUT:
        raise ValueError("representation_series_output_bytes")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(target, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="Build a bounded history from explicit native representation references.")
    parser.add_argument("input")
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        payload = _read_input(args.input)
        result = analyze(payload)
        _write_output(args.output, args.input, payload, result)
        return 0
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        reason = str(exc)[:160] or "representation_series_invalid_input"
        print(json.dumps({"error": reason}, separators=(",", ":")), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
