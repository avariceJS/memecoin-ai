"""Declaration-only comparison of immutable experience representation contracts.

This module compares producer declarations. It does not inspect snapshot bytes,
prove numerical support, or establish scientific equivalence.
"""

import argparse
import copy
import json
import re
import sys

from . import schema as experience_schema
from .storage import digest

_PIN = re.compile(r"[0-9a-f]{64}\Z")
_USE_FIELDS = {"schema", "role", "cutoff_ns", "snapshot_pin", "profile", "dependency_semantics"}
_RESULT_SCHEMA = "experience-representation-compatibility-v1"


def _json_copy(value, reason):
    try:
        return json.loads(json.dumps(value, allow_nan=False))
    except (TypeError, ValueError):
        raise ValueError(reason) from None


def _checked_use(use):
    if not isinstance(use, dict) or set(use) != _USE_FIELDS:
        raise ValueError("representation_use_fields")
    schema = _json_copy(use["schema"], "experience_schema")
    experience_schema.validate(schema)
    if use["role"] != "train" or not isinstance(use["role"], str):
        raise ValueError("representation_role")
    cutoff = use["cutoff_ns"]
    if type(cutoff) is not int or cutoff < 0:
        raise ValueError("representation_cutoff")
    if not isinstance(use["snapshot_pin"], str) or not _PIN.fullmatch(use["snapshot_pin"]):
        raise ValueError("representation_snapshot_pin")
    if not isinstance(use["dependency_semantics"], str) or not use["dependency_semantics"].strip():
        raise ValueError("representation_dependency_semantics")
    profile = use["profile"]
    if profile is not None:
        profile = _json_copy(profile, "representation_profile")
        if (
            not isinstance(profile, dict)
            or set(profile) != {
                "name", "source_pin", "continuous_source_pin", "stream", "features",
                "availability", "cutoff_ns", "producer",
            }
            or not isinstance(profile["name"], str) or not profile["name"]
            or not isinstance(profile["source_pin"], str) or not _PIN.fullmatch(profile["source_pin"])
            or profile["continuous_source_pin"] is not None
            and (not isinstance(profile["continuous_source_pin"], str)
                 or not _PIN.fullmatch(profile["continuous_source_pin"]))
            or not isinstance(profile["stream"], str) or not profile["stream"]
            or not isinstance(profile["availability"], str)
            or profile["availability"] not in {"historical_replay", "point_in_time"}
            or type(profile["cutoff_ns"]) is not int or profile["cutoff_ns"] < 0
            or not isinstance(profile["features"], list) or not profile["features"]
            or any(
                not isinstance(item, dict)
                or set(item) not in ({"name", "unit"}, {"name", "unit", "modality"})
                or not all(isinstance(v, str) and v for v in item.values())
                for item in profile["features"]
            )
            or not isinstance(profile["producer"], dict) or not profile["producer"]
        ):
            raise ValueError("representation_profile")
    return {
        "schema": schema,
        "role": "train",
        "cutoff_ns": cutoff,
        "snapshot_pin": use["snapshot_pin"],
        "profile": profile,
        "dependency_semantics": use["dependency_semantics"],
    }


def _feature_descriptors(schema):
    if schema["schema"] == "brain-experience-v1":
        return [
            {"name": name, "unit": None, "modality": None, "descriptor_status": "unknown_legacy"}
            for name in experience_schema.feature_names(schema)
        ]
    return [copy.deepcopy(item) for item in schema["features"]]


def _target_descriptors(schema):
    if schema["schema"] == "brain-experience-v1":
        return [
            {"name": str(horizon), "horizon": horizon, "unit": None, "kind": None,
             "descriptor_status": "unknown_legacy"}
            for horizon in experience_schema.target_names(schema)
        ]
    return [copy.deepcopy(item) for item in schema["targets"]]


def describe_use(use):
    """Return an ordered, immutable description of one declared training use."""
    value = _checked_use(use)
    schema = value["schema"]
    legacy = schema["schema"] == "brain-experience-v1"
    description = {
        "schema": "experience-representation-description-v1",
        "use": value,
        "schema_pin": digest(schema),
        "representation_pin": (
            digest(schema["representation"]) if "representation" in schema else None
        ),
        "profile_pin": digest(value["profile"]) if value["profile"] is not None else None,
        "feature_count": len(experience_schema.feature_names(schema)),
        "target_count": len(experience_schema.target_names(schema)),
        "context": schema.get("context"),
        "layout": schema.get("layout", "legacy_unspecified"),
        "features": _feature_descriptors(schema),
        "targets": _target_descriptors(schema),
        "availability": schema.get("availability"),
        "availability_status": "unknown_legacy" if legacy else "declared",
        "clock_semantics": {
            "availability": schema.get("availability"),
            "cutoff_ns": value["cutoff_ns"],
            "historical_online_availability_known": (
                schema.get("historical_online_availability_known") if legacy else None
            ),
        },
        "profile": value["profile"],
        "profile_status": "unknown_missing" if value["profile"] is None else "declared_unverified",
        "representation_identity_status": "unknown_legacy" if legacy else "declared",
        "verification_status": "declared_only",
        "limitations": [
            "Declarations do not verify snapshot bytes, numerical support, or scientific comparability.",
            "Snapshot pin is provenance; this operation does not inspect the pinned artifact.",
        ] + ([
            "Legacy v1 lacks declared feature units, target kinds, layout, representation identity, and online availability semantics."
        ] if legacy else []),
    }
    return description


def _compare_descriptions(left, right):
    a, b = left["use"]["schema"], right["use"]["schema"]
    reasons = []
    if left["schema_pin"] != right["schema_pin"]:
        # Pin differences are explained by the component comparisons below.
        pass
    if a.get("schema") != b.get("schema"):
        reasons.append("schema_version_mismatch")
    if a["schema"] == "brain-experience-v1" or b["schema"] == "brain-experience-v1":
        reasons.append("legacy_descriptor_evidence_unknown")
    if a.get("layout", "legacy_unspecified") != b.get("layout", "legacy_unspecified"):
        reasons.append("layout_mismatch")
    if a.get("context") != b.get("context"):
        reasons.append("context_mismatch")
    for field, reason in (
        ("coordinate_domain", "coordinate_domain_mismatch"),
        ("coordinate_domain_pin", "coordinate_domain_pin_mismatch"),
        ("coordinate_domains", "coordinate_domain_registry_mismatch"),
        ("sample_contract", "sample_contract_mismatch"),
    ):
        if a.get(field) != b.get(field):
            reasons.append(reason)
    if experience_schema.feature_names(a) != experience_schema.feature_names(b):
        reasons.append("feature_order_mismatch")
    elif left["features"] != right["features"]:
        reasons.append("feature_descriptor_mismatch")
    if experience_schema.target_names(a) != experience_schema.target_names(b):
        reasons.append("target_order_mismatch")
    if left["targets"] != right["targets"]:
        reasons.append("target_descriptor_mismatch")
    if a.get("representation") != b.get("representation"):
        reasons.append("representation_identity_mismatch")
    if a.get("availability") != b.get("availability"):
        reasons.append("availability_mismatch")
    elif left["availability_status"] == "unknown_legacy" or right["availability_status"] == "unknown_legacy":
        reasons.append("availability_evidence_unknown")
    if left["profile"] is None or right["profile"] is None:
        reasons.append("profile_evidence_unknown")
    elif left["profile"] != right["profile"]:
        reasons.append("profile_descriptor_mismatch")
    if left["use"]["role"] != right["use"]["role"]:
        reasons.append("role_mismatch")
    if left["use"]["cutoff_ns"] != right["use"]["cutoff_ns"]:
        reasons.append("cutoff_mismatch")
    if left["use"]["dependency_semantics"] != right["use"]["dependency_semantics"]:
        reasons.append("dependency_semantics_mismatch")
    # Preserve explicit reasons above, and conservatively catch any future schema
    # axis that this version does not know how to compare.
    compared_fields = {
        "schema", "layout", "context", "coordinate_domain", "coordinate_domain_pin",
        "coordinate_domains", "sample_contract", "features", "targets",
        "representation", "availability", "historical_online_availability_known",
    }
    residual_a = {key: value for key, value in a.items() if key not in compared_fields}
    residual_b = {key: value for key, value in b.items() if key not in compared_fields}
    if residual_a != residual_b:
        reasons.append("schema_contract_mismatch")
    unknown = {
        "profile_evidence_unknown", "availability_evidence_unknown",
        "legacy_descriptor_evidence_unknown",
    }
    status = "declared_incompatible" if any(code not in unknown for code in reasons) else (
        "unknown" if reasons else "declared_compatible"
    )
    return status, reasons


def analyze(payload):
    """Compare two exact use declarations without aligning or modifying columns."""
    if not isinstance(payload, dict) or set(payload) != {"left", "right"}:
        raise ValueError("representation_job_fields")
    left_use, right_use = _checked_use(payload["left"]), _checked_use(payload["right"])
    left, right = describe_use(left_use), describe_use(right_use)
    status, reasons = _compare_descriptions(left, right)
    result = {
        "schema": _RESULT_SCHEMA,
        "version": 1,
        "verification_status": "declared_only",
        "compatibility_status": status,
        "compatible": status == "declared_compatible",
        "reasons": reasons,
        "left": left,
        "right": right,
        "snapshot_pin_relation": "same" if left_use["snapshot_pin"] == right_use["snapshot_pin"] else "different_provenance",
        "limitations": [
            "Compatibility is declaration-only; no bytes, values, support, or scientific claims were verified.",
            "Columns are compared in declared order and are never silently aligned.",
            "Different snapshot pins indicate different provenance and do not alone imply representation incompatibility.",
        ],
    }
    result["result_sha256"] = digest(result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Compare declared experience representations; pins and compatibility are declaration-only, with no snapshot-byte or numerical-support verification."
    )
    parser.add_argument("--job", required=True, help="path to JSON containing exactly {left,right}")
    args = parser.parse_args(argv)
    try:
        with open(args.job, encoding="utf-8") as stream:
            result = analyze(json.load(stream))
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else "representation_job_unreadable"
        print(json.dumps({"error": reason}, sort_keys=True, separators=(",", ":")), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
