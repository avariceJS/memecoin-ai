"""Read-only, bounded inspection of persisted experience tensors and masks."""

import argparse
import json
import math
import struct
import sys
from collections import Counter

from .schema import feature_names, target_names
from .sparse import _observation_profile, schema as sparse_schema
from .storage import Snapshot, digest

SCHEMA = "memecoin-representation-inspection-v1"
_MAX_ROW_BYTES = 16 * 1024 * 1024
_STATUSES = {
    "brain-experience-v2": {"observed", "pending", "missing_future", "unsupported", "censored"},
    "brain-experience-v3": {"exact", "lower_bound", "masked", "pending"},
}


def _fail(reason):
    raise ValueError("representation_inspection_" + reason)


def _bounded_row_chunk(row_chunk, context, feature_count, target_count):
    bytes_per_row = 8 * (context * feature_count + target_count)
    if bytes_per_row > _MAX_ROW_BYTES:
        _fail("row_size")
    return min(row_chunk, _MAX_ROW_BYTES // max(1, bytes_per_row))


def _source_references(binding):
    sources = binding.get("sources", [])
    if not isinstance(sources, list) or any(
        not isinstance(source, dict)
        or not isinstance(source.get("kind"), str) or not source["kind"]
        or not isinstance(source.get("pin"), str) or not source["pin"]
        for source in sources
    ):
        _fail("source_reference")
    return sources


def _profile(snapshot, expected_profile, source_store):
    selection = snapshot.manifest.get("binding", {}).get("selection", {})
    descriptor = selection.get("observation_profile") if isinstance(selection, dict) else None
    state = "declared_unverified"
    if descriptor is not None and not isinstance(descriptor, dict):
        _fail("profile_descriptor")
    if expected_profile is not None and (not isinstance(expected_profile, str) or not expected_profile):
        _fail("expected_profile")
    if expected_profile is not None and source_store is None:
        _fail("source_store_required")
    if source_store is not None:
        if descriptor is None:
            _fail("profile_missing")
        binding = snapshot.manifest.get("binding", {})
        refs = [item for item in _source_references(binding) if item.get("kind") == "observations"]
        if len(refs) != 1:
            _fail("observation_source_pin")
        plan = selection.get("sparse_plan")
        if not isinstance(plan, dict):
            _fail("sparse_plan_missing")
        try:
            from .observations import Source

            source = Source(source_store, refs[0]["pin"], role="train")
            authenticated = _observation_profile(source, descriptor.get("name"), plan)
            expected_schema = sparse_schema(source, plan)
        except (OSError, KeyError, TypeError, ValueError) as exc:
            reason = str(exc)
            if reason.startswith("representation_inspection_"):
                raise
            _fail("profile_authentication")
        source_cutoff = source.manifest.get("binding", {}).get("cutoff_ns")
        if (
            type(descriptor.get("cutoff_ns")) is not int
            or descriptor["cutoff_ns"] != binding.get("cutoff_ns")
            or descriptor["cutoff_ns"] != source_cutoff
        ):
            _fail("profile_cutoff_mismatch")
        if authenticated != descriptor or expected_schema != snapshot.schema:
            _fail("profile_binding_mismatch")
        state = "authenticated"
    if expected_profile is not None and descriptor.get("name") != expected_profile:
        _fail("profile_name_mismatch")
    return descriptor, state


def inspect_snapshot(store, pin, *, expected_schema, expected_profile=None, source_store=None, row_chunk=256):
    """Explain persisted per-column support without loading models or optional numeric packages."""
    if expected_schema is None:
        _fail("expected_schema_required")
    if type(row_chunk) is not int or not 1 <= row_chunk <= 4096:
        _fail("row_chunk")
    try:
        snapshot = Snapshot(store, pin, expected_schema=expected_schema)
    except (AttributeError, OSError, KeyError, TypeError, ValueError) as exc:
        if str(exc).startswith("representation_inspection_"):
            raise
        _fail("snapshot_contract")
    binding = snapshot.manifest.get("binding", {})
    sources = _source_references(binding)
    role = binding.get("role")
    if role != "train":
        _fail("reserved_role")
    if snapshot.schema.get("schema") not in _STATUSES:
        _fail("unsupported_schema")
    if type(binding.get("cutoff_ns")) is not int or binding["cutoff_ns"] < 0:
        _fail("cutoff")
    features, targets = feature_names(snapshot.schema), target_names(snapshot.schema)
    context = snapshot.schema["context"]
    profile, profile_state = _profile(snapshot, expected_profile, source_store)
    feature_counts = [Counter() for _ in features]
    target_counts = [Counter() for _ in targets]
    status_counts = [Counter() for _ in targets]
    status_set = _STATUSES[snapshot.schema["schema"]]
    observed_status = "observed" if snapshot.schema["schema"] == "brain-experience-v2" else "exact"
    total_rows = 0
    partition_summaries = []
    declared_statuses = Counter()
    declared_decisions = snapshot.manifest.get("decisions")
    if type(declared_decisions) is not int or declared_decisions < 0:
        _fail("snapshot_count")
    for index, entry in enumerate(snapshot.parts):
        try:
            path, rows = snapshot.partition(index)
        except (AttributeError, OSError, KeyError, TypeError, ValueError) as exc:
            reason = str(exc)
            if reason.startswith("representation_inspection_"):
                raise
            _fail("partition_contract")
        row_count = len(rows)
        if type(entry.get("count")) is not int or entry["count"] != row_count:
            _fail("partition_count")
        declared_statuses.update(entry.get("statuses", {}))
        # Read records in bounded little-endian chunks. No machine-dependent path enters output.
        bounded = _bounded_row_chunk(row_chunk, context, len(features), len(targets))
        with (path / "x.f64").open("rb") as xs, (path / "y.f64").open("rb") as ys:
            for start in range(0, row_count, bounded):
                count = min(bounded, row_count - start)
                xraw = xs.read(count * context * len(features) * 8)
                yraw = ys.read(count * len(targets) * 8)
                if len(xraw) != count * context * len(features) * 8 or len(yraw) != count * len(targets) * 8:
                    _fail("binary_size")
                xvals = struct.unpack(f"<{len(xraw) // 8}d", xraw)
                yvals = struct.unpack(f"<{len(yraw) // 8}d", yraw)
                for local_row in range(count):
                    row = rows[start + local_row]
                    statuses = row.get("target_status")
                    if not isinstance(statuses, list) or len(statuses) != len(targets):
                        _fail("status_shape")
                    if any(not isinstance(status, str) or status not in status_set for status in statuses):
                        _fail("unknown_status")
                    for col in range(len(features)):
                        for frame in range(context):
                            value = xvals[(local_row * context + frame) * len(features) + col]
                            if math.isinf(value):
                                _fail("feature_infinity")
                            key = "missing" if math.isnan(value) else "observed"
                            feature_counts[col][key] += 1
                            if key == "observed" and value == 0.0:
                                feature_counts[col]["zero"] += 1
                    for col, status in enumerate(statuses):
                        value = yvals[local_row * len(targets) + col]
                        if math.isinf(value):
                            _fail("target_infinity")
                        status_counts[col][status] += 1
                        key = "missing" if math.isnan(value) else "observed"
                        target_counts[col][key] += 1
                        if key == "observed" and value == 0.0:
                            target_counts[col]["zero"] += 1
                        if (status == observed_status) != (key == "observed"):
                            _fail("target_mask_mismatch")
        total_rows += row_count
        partition_summaries.append({"index": index, "pin": entry["pin"], "rows": row_count})
    if total_rows != declared_decisions or sum(p["count"] for p in snapshot.parts) != declared_decisions:
        _fail("snapshot_count_mismatch")
    if dict(declared_statuses) != snapshot.manifest.get("target_statuses", {}):
        _fail("snapshot_status_count_mismatch")
    selection = binding.get("selection", {})
    admission = binding.get("admission")
    report = {
        "schema": SCHEMA,
        "version": 1,
        "snapshot_pin": pin,
        "schema_pin": digest(snapshot.schema),
        "schema_contract": snapshot.schema,
        "representation": dict(snapshot.schema["representation"]),
        "role": role,
        "cutoff_ns": binding.get("cutoff_ns"),
        "availability": snapshot.schema["availability"],
        "clock_semantics": {
            "cutoff_ns": binding.get("cutoff_ns"),
            "availability": snapshot.schema["availability"],
            "coordinate_domain": snapshot.schema.get("coordinate_domain"),
            "sample_contract": snapshot.schema.get("sample_contract"),
        },
        "dependency_semantics": {
            "declared_schema_contract": snapshot.schema.get("sample_contract"),
            "historical_replay_establishes_online_causality": False,
        },
        "selection": selection,
        "profile": {"descriptor": profile, "status": profile_state},
        "source_pins": [
            {key: value for key, value in source.items() if key != "path"}
            for source in sources
        ],
        "partition_pins": partition_summaries,
        "lineage": {
            "composition": "declared_unverified" if "composition" in snapshot.manifest else "not_declared",
            "source_truth": "declared_unverified",
        },
        "rows": total_rows,
        "feature_columns": [
            {"name": name, "denominator": total_rows * context,
             "observed": count["observed"], "missing": count["missing"], "zero": count["zero"]}
            for name, count in zip(features, feature_counts, strict=True)
        ],
        "target_columns": [
            {"name": name, "denominator": total_rows,
             "observed": count["observed"], "missing": count["missing"], "zero": count["zero"],
             "status_counts": dict(sorted(statuses.items()))}
            for name, count, statuses in zip(targets, target_counts, status_counts, strict=True)
        ],
        "admission": {
            "declared": admission,
            "counts": snapshot.manifest.get("admission_counts"),
            "training_support_verified": False,
        },
        "limitations": [
            "Numerical support is separate from admission and eligible training support.",
            "Historical replay does not establish online causality.",
            "Profile metadata and its snapshot binding may be authenticated; this does not verify source truth, completeness, or causal lineage.",
            "Composition ancestry and source-truth lineage are not verified by this report.",
        ],
    }
    report["result_sha256"] = digest(report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Inspect strict immutable snapshot pins and per-column masks. A snapshot pin and exact expected schema are required; this reports persisted support, not training eligibility or causal evidence."
    )
    parser.add_argument(
        "--job",
        help="JSON object with store, snapshot_pin, expected_schema and optional profile/source pins",
    )
    args = parser.parse_args(argv)
    if args.job is None:
        parser.error("--job is required; use --help for the pinned input contract")
    try:
        job = json.loads(args.job)
        allowed = {"store", "snapshot_pin", "expected_schema", "expected_profile", "source_store", "row_chunk"}
        if not isinstance(job, dict) or set(job) - allowed:
            _fail("job_shape")
        if not {"store", "snapshot_pin", "expected_schema"} <= set(job):
            _fail("job_required_field")
        result = inspect_snapshot(
            job["store"], job["snapshot_pin"], expected_schema=job["expected_schema"],
            expected_profile=job.get("expected_profile"), source_store=job.get("source_store"),
            row_chunk=job.get("row_chunk", 256),
        )
        print(json.dumps(result, sort_keys=True, separators=(",", ":")))
        return 0
    except (KeyError, TypeError, ValueError, OSError) as exc:
        reason = str(exc)[:160] or "representation_inspection_invalid_input"
        print(json.dumps({"error": reason}, sort_keys=True, separators=(",", ":")), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
