"""Read-only review of sealed observation Sources and caller-declared evidence.

Public API
==========

``inspect(request)`` authenticates an explicitly named immutable Source. The
request is exactly ``{"schema":"senses-source-review-request-v1",
"source":{"store": PATH, "pin": SHA256, "role": ROLE}, "parameters": P}``
with optional ``expectations``. Parameters are exactly ``cutoff_ns``,
``profile``, ``entities``, ``streams``, ``start_ns`` and ``end_ns``. Entity and
stream lists use null for all and an empty list for none. Time bounds are
half-open event-time nanoseconds. A requested candle profile must match the
sealed adapter producer/source record.

``analyze(payload)`` accepts schema ``senses-source-review-declared-v1``, an
observation ``contract``, caller ``records`` and the same parameters. This path
is declaration-only and never reports authentication.

Expectations are explicit intervals accepted by
``expected_observation_timeliness``: each has ``id``, ``stream``, ``start_ns``,
``end_ns``, ``slot_width_ns`` and ``deadline_ns``. Selected event facts are
mapped to those intervals; their receipt time remains null because Source does
not carry an independent receipt clock. No schedule or absent row is inferred.

The result's ``support.streams`` entries contain ``event_count``,
``available_by_cutoff_count``, ``late_count``, ``missing_value_count``,
``value_count``, ``missing_value_fraction``, ``available_fraction`` and explicit
cell/event denominators. ``support.support_assertions.counts_by_status`` gives
``interval_count``, ``available_by_cutoff_count``, ``late_count`` and
``duration_ns`` for each of complete/unknown/failed/stopped/unsupported. The
``reasons`` map contains support_unknown, support_complete_by_cutoff,
support_unknown_status, support_failed_status, support_stopped_status,
support_unsupported_status, profile_context_eligibility_unknown and
unsupported_coordinate_kind. The ``support.context_eligibility`` and
``support.volume_eligibility`` objects give counts, reasons and denominators.
Support status counts are over selected support interval rows; available and
late are separate dimensions. Support durations sum interval exposure and can
overlap across entities. Event/value missingness counts are separate; null
fractions mean a zero or unknown denominator. Context/volume eligibility is
unknown when no profile is authenticated. No support rows means unknown
support, never complete support or true zero activity.

The report preserves selected original observation facts, values, missingness,
IDs, revisions, clocks and evidence, plus source/shard logical pins and raw
manifest/shard hashes. Paths are omitted from the result identity. Historical
replay does not establish wall-clock point-in-time truth, reconstruct unseen
revisions, or independently verify receipt claims. The CLI reads one explicit
inspect request and writes to stdout unless a safe external ``--output`` path
is requested; output aliases of request/source files are rejected before write.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from . import observations, sparse, volume_eligibility
from .storage import digest, file_hash, object_path

REQUEST_SCHEMA = "senses-source-review-request-v1"
DECLARED_SCHEMA = "senses-source-review-declared-v1"
RESULT_SCHEMA = "senses-source-review-v1"
_EXPECTED_STATUSES = ("complete", "unknown", "failed", "stopped", "unsupported")
_PATH_KEYS = {"path", "store", "root", "directory", "filename"}
_LIMITATIONS = [
    "Historical replay does not establish wall-clock point-in-time truth.",
    "No missing rows or schedule slots are inferred; zero observations do not prove zero activity.",
    "Receipt claims and caller expectations remain declarations.",
    "Null profile means shared-context and volume eligibility are unknown.",
]


def _canonical_hash(value: dict[str, Any]) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _time(value: Any, label: str, *, nullable: bool = False) -> None:
    if nullable and value is None:
        return
    if type(value) is not int or value < 0:
        raise ValueError(f"source_review_{label}")


def _parameters(parameters: Any) -> dict[str, Any]:
    keys = {"cutoff_ns", "profile", "entities", "streams", "start_ns", "end_ns"}
    if type(parameters) is not dict or set(parameters) != keys:
        raise ValueError("source_review_parameters")
    _time(parameters["cutoff_ns"], "cutoff")
    _time(parameters["start_ns"], "start", nullable=True)
    _time(parameters["end_ns"], "end", nullable=True)
    if parameters["cutoff_ns"] >= observations.MAX_TIME:
        raise ValueError("source_review_cutoff")
    for label in ("start_ns", "end_ns"):
        if parameters[label] is not None and parameters[label] > observations.MAX_TIME:
            raise ValueError(f"source_review_{label.removesuffix('_ns')}")
    if (
        parameters["start_ns"] is not None
        and parameters["end_ns"] is not None
        and parameters["start_ns"] >= parameters["end_ns"]
    ):
        raise ValueError("source_review_bounds")
    profile = parameters["profile"]
    if profile is not None and (type(profile) is not str or not profile):
        raise ValueError("source_review_profile")
    for key in ("entities", "streams"):
        values = parameters[key]
        if values is not None and (
            type(values) is not list
            or any(type(value) is not str or not value for value in values)
            or len(set(values)) != len(values)
        ):
            raise ValueError(f"source_review_{key}")
    return dict(parameters)


def _strip_paths(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _strip_paths(item) for key, item in value.items() if key not in _PATH_KEYS}
    if isinstance(value, list):
        return [_strip_paths(item) for item in value]
    return value


def _event_time(row: dict[str, Any]) -> int | None:
    return row.get("event_ns", row.get("coordinate"))


def _entity_stream_selected(row: dict[str, Any], parameters: dict[str, Any]) -> bool:
    entities, streams = parameters["entities"], parameters["streams"]
    if entities is not None and row["entity"] not in entities:
        return False
    if row["kind"] in {"event", "support"} and streams is not None and row["stream"] not in streams:
        return False
    return True


def _selected_rows(
    rows: list[tuple[dict[str, Any], str | None]], parameters: dict[str, Any]
) -> list[tuple[dict[str, Any], str | None]]:
    start, end = parameters["start_ns"], parameters["end_ns"]
    selected = []
    for row, shard in rows:
        if not _entity_stream_selected(row, parameters):
            continue
        if start is None and end is None:
            selected.append((row, shard))
            continue
        low = row.get("event_ns", row.get("coordinate"))
        high = None
        if row["kind"] in {"enrollment", "support"}:
            low, high = row["start_ns"], row["end_ns"]
        elif row["kind"] == "lifecycle":
            low = row["event_ns"]
        if high is None:
            if (start is None or (low is not None and low >= start)) and (
                end is None or (low is not None and low < end)
            ):
                selected.append((row, shard))
        elif (end is None or low < end) and (start is None or high > start):
            selected.append((row, shard))
    return selected


def _expectation_report(
    expectations: Any, event_rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    if expectations is None:
        return None
    if type(expectations) is not list:
        raise ValueError("source_review_expectations")
    from .expected_observation_timeliness import analyze

    observations_for_intervals = [
        {
            "id": f"{row['entity']}|{row['stream']}|{row['id']}",
            "stream": row["stream"],
            "event_ns": _event_time(row),
            "available_ns": row["available_ns"],
            # Observation Source availability is not an independent receipt clock.
            "receipt_ns": None,
        }
        for row in event_rows
    ]
    return analyze({"intervals": expectations, "observations": observations_for_intervals})


def _support_summary(rows: list[dict[str, Any]], cutoff_ns: int) -> dict[str, Any]:
    counts = {
        status: {
            "interval_count": 0,
            "available_by_cutoff_count": 0,
            "late_count": 0,
            "duration_ns": 0,
        }
        for status in _EXPECTED_STATUSES
    }
    total_duration = 0
    for row in rows:
        status = row["status"]
        item = counts[status]
        duration = row["end_ns"] - row["start_ns"]
        item["interval_count"] += 1
        item["available_by_cutoff_count"] += row["available_ns"] <= cutoff_ns
        item["late_count"] += row["available_ns"] > cutoff_ns
        item["duration_ns"] += duration
        total_duration += duration
    total = len(rows)
    available_total = sum(item["available_by_cutoff_count"] for item in counts.values())
    late_total = sum(item["late_count"] for item in counts.values())
    return {
        "status": (
            "available_assertions" if available_total else "late_only" if late_total else "unknown"
        ),
        "interval_count": total,
        "duration_ns": total_duration,
        "available_by_cutoff_count": available_total,
        "late_count": late_total,
        "available_fraction": (
            sum(item["available_by_cutoff_count"] for item in counts.values()) / total
            if total
            else None
        ),
        "complete_by_cutoff_count": counts["complete"]["available_by_cutoff_count"],
        "complete_fraction": (
            counts["complete"]["available_by_cutoff_count"] / total if total else None
        ),
        "counts_by_status": counts,
        "denominators": {
            "status_interval_count": total,
            "duration_ns": total_duration,
            "available_fraction": total,
            "complete_fraction": total,
        },
        "limitations": [
            "Intervals count producer support assertions, not inferred event slots.",
            (
                "Status counts partition assertions; availability and late counts are separate "
                "dimensions."
            ),
            "Durations sum entity/stream interval exposure and may overlap across entities.",
            "No assertion means support is unknown, not complete.",
        ],
    }


def _profile_counts(
    event_rows: list[dict[str, Any]], schema: dict[str, Any], profile: str | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    context_events = [row for row in event_rows if row.get("stream") == "qualified_price_bar"]
    if profile is None:
        context = {
            "status": "unknown", "denominator_event_count": len(context_events),
            "eligible_count": None, "ineligible_count": None,
            "unknown_count": len(context_events),
            "eligible_fraction": None, "reason": "profile_not_authenticated",
        }
    elif profile in {"candle-context-v1", "candle-volume-context-v1"}:
        context = {
            "status": "no_selected_events" if not context_events else "asserted",
            "denominator_event_count": len(context_events), "eligible_count": 0,
            "ineligible_count": 0, "unknown_count": 0, "eligible_fraction": None,
            "reason_counts": {"context_not_ready": 0, "context_state_unknown": 0},
        }
    else:
        context = {
            "status": "not_applicable", "denominator_event_count": 0,
            "eligible_count": 0, "ineligible_count": 0, "unknown_count": 0,
            "eligible_fraction": None, "reason": "profile_has_no_shared_context_features",
        }
    if profile is None:
        volume = {
            "status": "unknown", "denominator_event_count": len(event_rows),
            "counts": {
                "eligible": None,
                "insufficient_prior": None,
                "gapped_history": None,
                "unknown": len(event_rows),
            },
            "eligible_fraction": None, "reason": "profile_not_authenticated",
        }
    else:
        volume = {
            "status": "not_applicable", "denominator_event_count": 0,
            "counts": {"eligible": 0, "insufficient_prior": 0, "gapped_history": 0, "unknown": 0},
            "eligible_fraction": None, "reason": "profile_has_no_volume_eligibility",
        }
    if profile not in {"candle-context-v1", "candle-volume-context-v1"}:
        return context, volume
    stream = schema["streams"].get("qualified_price_bar")
    if stream is None:
        return context, volume
    names = [feature["name"] for feature in stream["features"]]
    context_indices = {name: names.index(name) for name in (
        "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
        "context_ready", "recent_close_position", "context_zero_range",
    )}
    context_rows = context_events
    counts = Counter()
    for row in context_rows:
        ready = row["values"][context_indices["context_ready"]]
        if ready == 1:
            counts["eligible"] += 1
        elif ready == 0:
            counts["ineligible"] += 1
        else:
            counts["unknown"] += 1
    denominator = len(context_rows)
    context = {
        "status": "no_selected_events" if denominator == 0 else "asserted",
        "denominator_event_count": denominator,
        "eligible_count": counts["eligible"],
        "ineligible_count": counts["ineligible"],
        "unknown_count": counts["unknown"],
        "eligible_fraction": counts["eligible"] / denominator if denominator else None,
        "reason_counts": {
            "context_not_ready": counts["ineligible"],
            "context_state_unknown": counts["unknown"],
        },
    }
    if profile == "candle-volume-context-v1":
        volume_indices = {name: names.index(name) for name in (
            "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
            "context_ready", "recent_close_position", "context_zero_range",
            "prior_volume_count", "volume_log1p_delta",
        )}
        volume_counts = Counter()
        for row in context_rows:
            volume_counts[volume_eligibility._validate_row(row, volume_indices)] += 1
        denominator = len(context_rows)
        volume = {
            "status": "no_selected_events" if denominator == 0 else "asserted",
            "denominator_event_count": denominator,
            "counts": {
                key: volume_counts[key]
                for key in ("eligible", "insufficient_prior", "gapped_history")
            },
            "eligible_fraction": volume_counts["eligible"] / denominator if denominator else None,
            "reason_counts": {
                "insufficient_prior": volume_counts["insufficient_prior"],
                "gapped_history": volume_counts["gapped_history"],
            },
        }
    return context, volume


def _support_coverage(
    db: Any, enrollments: list[dict[str, Any]], schema: dict[str, Any], parameters: dict[str, Any]
) -> dict[str, Any]:
    if db is None:
        return {
            "status": "declared_only",
            "denominator_enrollment_stream_count": None,
            "complete_count": None,
            "coverage": [],
        }
    coverage = []
    stream_names = sorted(schema["streams"])
    if parameters["streams"] is not None:
        stream_names = [name for name in stream_names if name in parameters["streams"]]
    for enrollment in enrollments:
        start = enrollment["start_ns"]
        end = enrollment["end_ns"]
        if parameters["start_ns"] is not None:
            start = max(start, parameters["start_ns"])
        if parameters["end_ns"] is not None:
            end = min(end, parameters["end_ns"])
        for stream in stream_names:
            fact = sparse.support(
                db, enrollment["entity"], stream, start, end, parameters["cutoff_ns"]
            )
            coverage.append({
                "entity": enrollment["entity"], "stream": stream,
                "start_ns": start, "end_ns": end, **fact,
            })
    total = len(coverage)
    complete = sum(item["complete"] for item in coverage)
    return {
        "status": "unknown" if total == 0 else "complete" if complete == total else "incomplete",
        "denominator_enrollment_stream_count": total,
        "complete_count": complete,
        "incomplete_count": total - complete,
        "complete_fraction": complete / total if total else None,
        "coverage": coverage,
        "limitations": [
            "Coverage reuses sparse.support over selected enrollment intervals and support facts.",
            "Incomplete or absent support never implies inactivity.",
        ],
    }


def _source_identity(source: observations.Source) -> tuple[list[str], dict[str, Any]]:
    manifest_path = source.store / "observation-sources" / f"{source.pin}.json"
    raw_manifest_hash = file_hash(manifest_path)
    shards = []
    pins = {source.pin}
    for part in source.parts:
        pin = part["pin"]
        pins.add(pin)
        facts_path = object_path(source.store, pin) / "facts.jsonl"
        shards.append({
            "logical_shard_pin": pin,
            "facts_jsonl_raw_sha256": file_hash(facts_path),
            "record_count": part["count"],
        })
    return sorted(pins), {
        "logical_source_pin": source.pin,
        "manifest_logical_pin": digest(source.manifest),
        "manifest_raw_sha256": raw_manifest_hash,
        "shards": shards,
    }


def _report(
    rows: list[tuple[dict[str, Any], str | None]],
    schema: dict[str, Any],
    parameters: dict[str, Any],
    verification: dict[str, Any],
    input_pins: list[str],
    *,
    expectations: Any = None,
    source: observations.Source | None = None,
    db: Any = None,
    profile_evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    selected = _selected_rows(rows, parameters)
    selected_rows = [row for row, _ in selected]
    event_rows = [row for row in selected_rows if row["kind"] == "event"]
    unsupported = schema["version"] == "market-observations-v2" and any(
        stream["coordinate_domain"]["kind"] != "utc_unix_ns"
        or stream["coordinate_domain"]["unit"] != "ns"
        for stream in schema["streams"].values()
    )
    if unsupported and (parameters["start_ns"] is not None or parameters["end_ns"] is not None):
        raise ValueError("source_review_unsupported_coordinate_filter")

    stream_summaries = {}
    for name in sorted(schema["streams"]):
        events = [row for row in event_rows if row["stream"] == name]
        available = sum(row["available_ns"] <= parameters["cutoff_ns"] for row in events)
        missing = sum(value is None for row in events for value in row["values"])
        value_count = sum(len(row["values"]) for row in events)
        stream_summaries[name] = {
            "event_count": len(events),
            "available_by_cutoff_count": available,
            "late_count": len(events) - available,
            "missing_value_count": missing,
            "value_count": value_count,
            "missing_value_fraction": missing / value_count if value_count else None,
            "available_fraction": available / len(events) if events else None,
            "denominators": {
                "availability_event_count": len(events),
                "feature_cell_count": value_count,
            },
        }

    support_rows = [row for row in selected_rows if row["kind"] == "support"]
    enrollments = [row for row in selected_rows if row["kind"] == "enrollment"]
    lifecycle = [row for row in selected_rows if row["kind"] == "lifecycle"]
    expectation_result = _expectation_report(expectations, event_rows)
    context_result, volume_result = _profile_counts(event_rows, schema, parameters["profile"])
    if parameters["profile"] is not None and verification["status"] == "declared":
        if context_result["status"] == "asserted":
            context_result["status"] = "declared"
        if volume_result["status"] == "asserted":
            volume_result["status"] = "declared"
        context_result["profile_binding"] = "caller_declared_unverified"
        volume_result["profile_binding"] = "caller_declared_unverified"
    support_result = _support_summary(support_rows, parameters["cutoff_ns"])
    support_result["enrollment_interval_count"] = len(enrollments)
    support_result["coverage_by_enrollment_stream"] = _support_coverage(
        db, enrollments, schema, parameters
    )
    support_result["lifecycle_event_count"] = len(lifecycle)
    support_result["event_support_absence"] = (
        "no_support_assertions_declared"
        if not support_rows
        else "not_inferred_from_partial_assertions"
    )

    detail_records = []
    for row, shard in selected:
        fact = dict(row)
        if shard is not None:
            fact["_source_shard_pin"] = shard
        detail_records.append(fact)
    details: dict[str, Any] = {
        "contract": _strip_paths(schema),
        "role": schema["role"],
        "availability": schema["availability"],
        "event_clock": "event_ns for v1; typed coordinate for v2",
        "available_clock": "available_ns",
        "receipt_clock": None,
        "profile": parameters["profile"],
        "authenticated_profile": _strip_paths(profile_evidence),
        "revision_policy": (
            "Original selected Source rows are retained; no unseen history is reconstructed."
        ),
        "records": detail_records,
        "source_record_counts": dict(sorted(Counter(row["kind"] for row in selected_rows).items())),
        "source_pins": input_pins,
    }
    if source is not None:
        manifest_path = source.store / "observation-sources" / f"{source.pin}.json"
        _, identity = _source_identity(source)
        details["manifest"] = _strip_paths(source.manifest)
        details["source_identity"] = identity
        details["producer_sources"] = _strip_paths(source.manifest["binding"].get("sources", []))
        details["manifest_raw_sha256"] = file_hash(manifest_path)

    result = {
        "schema": RESULT_SCHEMA,
        "parameters": parameters,
        "verification": verification,
        "input_pins": input_pins,
        "support": {
            "selected_event_count": len(event_rows),
            "selected_fact_count": len(selected_rows),
            "streams": stream_summaries,
            "support_assertions": support_result,
            "context_eligibility": context_result,
            "volume_eligibility": volume_result,
            "expectations": expectation_result,
        },
        "reasons": {
            "support_unknown": int(not support_rows),
            "support_complete_by_cutoff": support_result["complete_by_cutoff_count"],
            "support_unknown_status": support_result["counts_by_status"]["unknown"][
                "interval_count"
            ],
            "support_failed_status": support_result["counts_by_status"]["failed"][
                "interval_count"
            ],
            "support_stopped_status": support_result["counts_by_status"]["stopped"][
                "interval_count"
            ],
            "support_unsupported_status": support_result["counts_by_status"]["unsupported"][
                "interval_count"
            ],
            "profile_context_eligibility_unknown": int(
                parameters["profile"] is None or verification["status"] != "verified"
            ),
            "unsupported_coordinate_kind": int(unsupported),
        },
        "limitations": list(_LIMITATIONS) + (
            [
                "Coordinate domain is not UTC nanoseconds; temporal availability/gap claims "
                "are unsupported."
            ]
            if unsupported else []
        ),
        "details": details,
    }
    result["content_sha256"] = _canonical_hash(result)
    return result


def _validate_payload(
    payload: Any, expected_schema: str, allowed: set[str], required: set[str]
) -> None:
    if type(payload) is not dict or set(payload) - allowed or not required <= set(payload):
        raise ValueError("source_review_payload")
    if payload["schema"] != expected_schema:
        raise ValueError("source_review_schema")


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Analyze declared observation records without authenticating their origin."""
    _validate_payload(
        payload, DECLARED_SCHEMA,
        {"schema", "contract", "records", "parameters", "expectations"},
        {"schema", "contract", "records", "parameters"},
    )
    parameters = _parameters(payload["parameters"])
    try:
        schema = observations.contract(payload["contract"])
    except (TypeError, KeyError, AttributeError) as error:
        raise ValueError("source_review_contract") from error
    rows = payload["records"]
    if type(rows) is not list:
        raise ValueError("source_review_records")
    checked_rows = []
    for row in rows:
        if (
            type(row) is not dict
            or type(row.get("available_ns")) is not int
            or row["available_ns"] < 0
        ):
            raise ValueError("source_review_record")
        try:
            observations.checked(row, schema, observations.MAX_TIME - 1)
        except (TypeError, KeyError, AttributeError) as error:
            raise ValueError("source_review_record") from error
        checked_rows.append((dict(row), None))
    return _report(
        checked_rows, schema, parameters,
        {"status": "declared", "reason": "caller_supplied_records"}, [],
        expectations=payload.get("expectations"),
    )


def inspect(payload: dict[str, Any]) -> dict[str, Any]:
    """Authenticate a sealed Source completely before selection or reporting."""
    _validate_payload(
        payload, REQUEST_SCHEMA,
        {"schema", "source", "parameters", "expectations"},
        {"schema", "source", "parameters"},
    )
    source_request = payload["source"]
    parameters = _parameters(payload["parameters"])
    if type(source_request) is not dict or set(source_request) != {"store", "pin", "role"}:
        raise ValueError("source_review_source")
    if type(source_request["store"]) is not str or not source_request["store"]:
        raise ValueError("source_review_store")
    if type(source_request["role"]) is not str or source_request["role"] not in {
        "train",
        "research_evaluation",
    }:
        raise ValueError("source_review_role")
    source = observations.Source(
        source_request["store"], source_request["pin"], role=source_request["role"]
    )
    if parameters["cutoff_ns"] > source.manifest["binding"]["cutoff_ns"]:
        raise ValueError("source_review_cutoff_after_binding")
    # Validate declarations before building the disposable index or selecting rows.
    expectations = payload.get("expectations")
    if expectations is not None and type(expectations) is not list:
        raise ValueError("source_review_expectations")
    with tempfile.TemporaryDirectory(prefix="source-review-index-") as directory:
        try:
            db = source.index(Path(directory) / "index.sqlite")
        except sqlite3.Error as error:
            raise ValueError("source_review_index_validation") from error
        try:
            source_rows = list(source.rows(with_provenance=True))
            profile_evidence = None
            if parameters["profile"] is not None:
                profile_evidence = sparse._observation_profile(
                    source,
                    parameters["profile"],
                    {"stream": "qualified_price_bar", "relative_features": []},
                )
                if parameters["profile"] == "candle-volume-context-v1":
                    volume_eligibility.validate_source_rows(source)
                elif parameters["profile"] == "candle-context-v1":
                    volume_eligibility.validate_context_source_rows(source)
            input_pins, _ = _source_identity(source)
            input_pins = sorted(
                set(input_pins) | {pin for row, _ in source_rows for pin in row["evidence"]}
            )
            return _report(
                source_rows, source.schema, parameters,
                {
                    "status": "verified",
                    "source_pin": source.pin,
                    "manifest_binding": _strip_paths(source.manifest["binding"]),
                },
                input_pins,
                expectations=expectations,
                source=source,
                db=db,
                profile_evidence=profile_evidence,
            )
        finally:
            db.close()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("source_review_duplicate_json_key")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise ValueError("source_review_nonfinite_json")


def _same_file(left: Path, right: Path) -> bool:
    try:
        a, b = left.stat(), right.stat()
    except OSError:
        return False
    return a.st_dev == b.st_dev and a.st_ino == b.st_ino


def _source_input_files(store: Path) -> list[Path]:
    if not store.exists():
        return []
    files = []

    def fail_walk(error: OSError) -> None:
        raise error

    for root, directories, names in os.walk(store, followlinks=False, onerror=fail_walk):
        directories[:] = [name for name in directories if not (Path(root) / name).is_symlink()]
        files.extend(Path(root) / name for name in names)
    return files


def _check_output_path(output: Path, input_path: Path, payload: dict[str, Any]) -> Path:
    target = output.expanduser().resolve()
    if target.exists() and target.is_dir():
        raise ValueError("source_review_output_is_directory")
    try:
        source_store = Path(payload["source"]["store"]).expanduser().resolve()
        target.relative_to(source_store)
    except ValueError:
        pass
    else:
        raise ValueError("source_review_output_inside_source_store")
    if _same_file(target, input_path):
        raise ValueError("source_review_output_aliases_request")
    for protected in _source_input_files(Path(payload["source"]["store"]).expanduser()):
        if _same_file(target, protected):
            raise ValueError("source_review_output_aliases_source_file")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--input", required=True, help="one explicit sealed inspect request JSON file"
    )
    parser.add_argument(
        "--output", help="optional output JSON file outside the request and sealed source store"
    )
    args = parser.parse_args(argv)
    try:
        input_path = Path(args.input).expanduser()
        raw = input_path.read_text(encoding="utf-8")
        payload = json.loads(raw, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
        output_path = (
            _check_output_path(Path(args.output), input_path, payload) if args.output else None
        )
        report = inspect(payload)
        encoded = json.dumps(
            report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ) + "\n"
        if output_path is None:
            sys.stdout.write(encoded)
        else:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            # Recheck after parent creation to catch directory/symlink aliases before replacing.
            checked = _check_output_path(Path(args.output), input_path, payload)
            if checked != output_path:
                raise ValueError("source_review_output_path_changed")
            fd, temporary = tempfile.mkstemp(prefix=".source-review-", dir=output_path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, output_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    except (
        ValueError, OSError, KeyError, TypeError, sqlite3.Error, RecursionError, OverflowError
    ) as error:
        message = str(error) or "source_review_invalid_input"
        sys.stderr.write(message + "\n")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
