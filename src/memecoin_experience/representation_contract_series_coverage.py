"""Bounded, declaration-only directed coverage matrix for representation uses."""

import argparse
import json
import os
from pathlib import Path
import stat
import sys

from . import representation_compatibility
from . import schema as experience_schema
from .storage import digest

_REQUEST_SCHEMA = "representation-contract-series-coverage-request-v1"
_RESULT_SCHEMA = "representation-contract-series-coverage-result-v1"
_MAX_REQUEST_BYTES = 131072
_MAX_OUTPUT_BYTES = 2097152
_MAX_INTEGER_DIGITS = 128
_ENTRY_FIELDS = {"label", "use"}


def _fail(reason):
    raise ValueError("representation_contract_series_coverage_" + reason)


def _reject_constant(_value):
    _fail("nonfinite_number")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail("duplicate_key")
        result[key] = value
    return result


def _parse_integer(text):
    digits = text[1:] if text.startswith("-") else text
    if len(digits) > _MAX_INTEGER_DIGITS:
        _fail("integer_digits")
    return int(text)


def _validate_json_value(value, active=None):
    """Reject non-JSON Python values, cycles, nonfinite numbers and oversized ints."""
    if active is None:
        active = set()
    if value is None or type(value) in (str, bool):
        return
    if type(value) is int:
        if len(str(abs(value))) > _MAX_INTEGER_DIGITS:
            _fail("integer_digits")
        return
    if type(value) is float:
        if value != value or value in (float("inf"), float("-inf")):
            _fail("nonfinite_number")
        return
    if type(value) not in (dict, list):
        _fail("json_value")
    identity = id(value)
    if identity in active:
        _fail("json_cycle")
    active.add(identity)
    try:
        if type(value) is dict:
            for key, item in value.items():
                if type(key) is not str:
                    _fail("json_key")
                _validate_json_value(item, active)
        else:
            for item in value:
                _validate_json_value(item, active)
    finally:
        active.remove(identity)


def _encoded(value, limit, reason):
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError, UnicodeEncodeError):
        _fail("json_value")
    if len(raw) > limit:
        _fail(reason)
    return raw


def _check_use_bounds(use):
    schema = use["schema"]
    context = schema["context"]
    if context > 32:
        _fail("context_limit")
    features = experience_schema.feature_names(schema)
    targets = experience_schema.target_names(schema)
    if len(features) > 32:
        _fail("feature_limit")
    if len(targets) > 16:
        _fail("target_limit")


def _declarations(value, key, limit, *, allow_missing):
    declarations = value[key]
    if not isinstance(declarations, list) or len(declarations) > limit:
        _fail(key + "_limit")
    labels = set()
    validated = []
    seen_use_digests = {}
    for index, item in enumerate(declarations):
        if not isinstance(item, dict) or set(item) != _ENTRY_FIELDS:
            _fail(key + "_fields")
        label = item["label"]
        if not isinstance(label, str) or not label:
            _fail("label")
        try:
            label_size = len(label.encode("utf-8"))
        except UnicodeEncodeError:
            _fail("label_unicode")
        if len(label) > 128 or label_size > 512:
            _fail("label_limit")
        if label in labels:
            _fail("duplicate_label")
        labels.add(label)
        use = item["use"]
        if use is None and not allow_missing:
            _fail("requested_use_required")
        description = None
        use_pin = None
        previous = None
        if use is not None:
            try:
                use_pin = digest(use)
                description = representation_compatibility.describe_use(use)
                _check_use_bounds(description["use"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                reason = str(exc)
                if reason.startswith("representation_contract_series_coverage_"):
                    raise
                _fail("native_use_invalid")
            previous = seen_use_digests.get(use_pin)
            if previous is None:
                seen_use_digests[use_pin] = index
        validated.append({
            "index": index,
            "label": label,
            "use": use,
            "use_description": description,
            "use_request_sha256": use_pin,
            "exact_repeat_of_index": previous,
        })
    return validated


def analyze(payload):
    """Build an ordered entry-by-requested-use matrix using native directed checks."""
    _validate_json_value(payload)
    raw_request = _encoded(payload, _MAX_REQUEST_BYTES, "request_size")
    del raw_request
    if not isinstance(payload, dict) or set(payload) != {"schema", "entries", "uses"}:
        _fail("request_fields")
    if payload["schema"] != _REQUEST_SCHEMA:
        _fail("request_schema")
    entries = _declarations(payload, "entries", 16, allow_missing=True)
    uses = _declarations(payload, "uses", 8, allow_missing=False)
    if len(entries) * len(uses) > 128:
        _fail("cell_limit")

    matrix = []
    seen_results = {}
    for entry in entries:
        cells = []
        for requested in uses:
            if entry["use"] is None:
                cell = {
                    "entry_index": entry["index"],
                    "entry_label": entry["label"],
                    "requested_use_index": requested["index"],
                    "requested_use_label": requested["label"],
                    "left": {"kind": "entry", "use": None},
                    "right": {"kind": "requested_use", "use": requested["use"]},
                    "compatibility_status": "missing",
                    "reasons": ["entry_use_missing"],
                    "checks_not_run": True,
                    "analysis": None,
                    "result_sha256": None,
                    "exact_repeat_of_cell": None,
                }
            else:
                try:
                    result = representation_compatibility.analyze({
                        "left": entry["use"],
                        "right": requested["use"],
                    })
                except (KeyError, TypeError, ValueError, OverflowError):
                    _fail("native_comparison_failed")
                prior = seen_results.get(result["result_sha256"])
                if prior is None:
                    seen_results[result["result_sha256"]] = [entry["index"], requested["index"]]
                cell = {
                    "entry_index": entry["index"],
                    "entry_label": entry["label"],
                    "requested_use_index": requested["index"],
                    "requested_use_label": requested["label"],
                    "left": {"kind": "entry", "use": entry["use"]},
                    "right": {"kind": "requested_use", "use": requested["use"]},
                    "compatibility_status": result["compatibility_status"],
                    "reasons": result["reasons"],
                    "checks_not_run": False,
                    "analysis": result,
                    "result_sha256": result["result_sha256"],
                    "exact_repeat_of_cell": prior,
                }
            cells.append(cell)
        matrix.append({"entry_index": entry["index"], "cells": cells})

    result = {
        "schema": _RESULT_SCHEMA,
        "version": 1,
        "verification_status": "declared_only",
        "request_sha256": digest(payload),
        "entries": [{key: item[key] for key in (
            "index", "label", "use", "use_description", "use_request_sha256", "exact_repeat_of_index"
        )} for item in entries],
        "uses": [{key: item[key] for key in (
            "index", "label", "use", "use_description", "use_request_sha256", "exact_repeat_of_index"
        )} for item in uses],
        "matrix": matrix,
        "limitations": [
            "Each populated cell is the native declaration-only comparison with entry use as left and requested use as right.",
            "A missing entry use is not a native unknown result; its cell checks were not run.",
            "Declarations do not verify snapshot bytes, numerical support, or scientific comparability.",
            "Repeated declarations and equal result pins are provenance; they do not establish independent evidence.",
            "Caller labels and ordering are declarations, not event, availability, or receipt chronology.",
        ],
    }
    result["result_sha256"] = digest(result)
    _encoded(result, _MAX_OUTPUT_BYTES, "output_size")
    return result


def _safe_input(path):
    path = Path(path)
    if ".." in path.parts:
        _fail("unsafe_input_path")
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            _fail("input_not_regular")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_REQUEST_BYTES + 1)
    except OSError:
        _fail("input_unreadable")
    if len(raw) > _MAX_REQUEST_BYTES:
        _fail("request_size")
    try:
        return json.loads(raw.decode("utf-8", errors="strict"),
                          object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant,
                          parse_int=_parse_integer)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
        raise


def _safe_output(path, input_path, result):
    output = Path(path)
    if ".." in output.parts or not output.name or output.name in {".", ".."}:
        _fail("unsafe_output_path")
    parent = output.parent
    cursor = Path(parent.anchor) if parent.is_absolute() else Path(".")
    for part in parent.parts[1:] if parent.is_absolute() else parent.parts:
        cursor = cursor / part
        try:
            info = cursor.lstat()
        except OSError:
            _fail("output_parent_missing")
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _fail("unsafe_output_parent")
    try:
        if output.resolve(strict=False) == input_path.resolve(strict=True):
            _fail("output_aliases_input")
    except OSError:
        _fail("unsafe_output_path")
    raw = _encoded(result, _MAX_OUTPUT_BYTES, "output_size")
    descriptor = None
    created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(output, flags, 0o600)
        created = True
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        if created:
            try:
                output.unlink()
            except OSError:
                pass
        _fail("output_create_failed")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Create a bounded directed declared-use coverage matrix.")
    parser.add_argument("input", help="explicit JSON request path")
    parser.add_argument("--output", required=True, help="fresh explicit JSON output path")
    args = parser.parse_args(argv)
    try:
        input_path = Path(args.input)
        payload = _safe_input(input_path)
        result = analyze(payload)
        _safe_output(args.output, input_path, result)
    except (OSError, json.JSONDecodeError, TypeError, ValueError, OverflowError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "request_unreadable"
        if not reason.startswith("representation_contract_series_coverage_"):
            reason = "representation_contract_series_coverage_request_invalid"
        print(json.dumps({"error": reason}, sort_keys=True, separators=(",", ":")), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
