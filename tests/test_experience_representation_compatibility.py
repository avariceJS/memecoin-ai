import copy
import hashlib
import json
import subprocess
import sys

import pytest

from memecoin_experience import representation_compatibility as rc
from memecoin_experience.storage import digest
from memecoin_experience import coordinate_samples


PIN = "a" * 64
PROFILE = {
    "name": "legacy-v1",
    "source_pin": "b" * 64,
    "continuous_source_pin": None,
    "stream": "candles",
    "features": [{"name": "close", "unit": "usd"}],
    "availability": "point_in_time",
    "cutoff_ns": 100,
    "producer": {"implementation": "c" * 64, "numerics": "d" * 64},
}


def schema(**changes):
    value = {
        "schema": "brain-experience-v2",
        "layout": "dense-sequence-f64-v1",
        "context": 4,
        "features": [
            {"name": "close", "unit": "usd", "modality": "market"},
            {"name": "volume", "unit": "tokens", "modality": "market"},
        ],
        "targets": [
            {"name": "return", "unit": "log_ratio", "kind": "endpoint_log_return@1ns"},
            {"name": "events", "unit": "events", "kind": "observed_process_count@1ns"},
        ],
        "representation": {"name": "sequence", "version": "2", "code_sha": "e" * 64},
        "availability": "point_in_time",
    }
    value.update(changes)
    return value


def use(**changes):
    value = {
        "schema": schema(),
        "role": "train",
        "cutoff_ns": 100,
        "snapshot_pin": PIN,
        "profile": PROFILE,
        "dependency_semantics": "exact-source-receipts-v1",
    }
    value.update(changes)
    return value


def test_describe_preserves_order_descriptors_and_uses_canonical_pins():
    original = use()
    before = copy.deepcopy(original)
    description = rc.describe_use(original)
    assert original == before
    assert description["features"] == original["schema"]["features"]
    assert description["targets"] == original["schema"]["targets"]
    assert description["feature_count"] == 2
    assert description["target_count"] == 2
    assert description["schema_pin"] == digest(original["schema"])
    assert description["profile_status"] == "declared_unverified"
    assert description["verification_status"] == "declared_only"


def test_deterministic_hash_ignores_mapping_insertion_order_and_snapshot_pin_is_provenance():
    first = rc.analyze({"left": use(), "right": use(snapshot_pin="f" * 64)})
    second = rc.analyze({"right": use(snapshot_pin="f" * 64), "left": use()})
    assert first == second
    assert first["compatibility_status"] == "declared_compatible"
    assert first["snapshot_pin_relation"] == "different_provenance"
    claimed = dict(first)
    claimed.pop("result_sha256")
    assert first["result_sha256"] == hashlib.sha256(
        json.dumps(claimed, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"context": 8}, "context_mismatch"),
        ({"availability": "historical_replay"}, "availability_mismatch"),
        ({"representation": {"name": "other", "version": "2", "code_sha": "f" * 64}}, "representation_identity_mismatch"),
        ({"features": [schema()["features"][1], schema()["features"][0]]}, "feature_order_mismatch"),
        ({"features": [{"name": "close", "unit": "other", "modality": "market"}, schema()["features"][1]]}, "feature_descriptor_mismatch"),
        ({"targets": [schema()["targets"][1], schema()["targets"][0]]}, "target_order_mismatch"),
        ({"targets": [{"name": "return", "unit": "usd", "kind": "endpoint_log_return@1ns"}]}, "target_descriptor_mismatch"),
    ],
)
def test_schema_mismatch_axes_are_reported_without_alignment(changes, reason):
    result = rc.analyze({"left": use(), "right": use(schema=schema(**changes))})
    assert result["compatibility_status"] == "declared_incompatible"
    assert reason in result["reasons"]


def test_invalid_layout_is_rejected_by_the_strict_schema_contract():
    with pytest.raises(ValueError, match="experience_schema"):
        rc.analyze({"left": use(), "right": use(schema=schema(layout="other"))})


def test_native_coordinate_domains_and_registries_are_compared_explicitly():
    base = {
        "context": 1,
        "features": [{"name": "count", "unit": "events", "modality": "process"}],
        "targets": [{"name": "next", "unit": "events", "kind": "observed_process_count@1slots"}],
        "availability": "historical_replay",
    }
    slot_domain = coordinate_samples.SLOT_DOMAIN
    block_domain = {
        "version": "typed-coordinate-domain-v1", "name": "different_block_sequence",
        "network": "solana-mainnet", "kind": "block_height", "unit": "block",
    }
    extra_domain = {
        "version": "typed-coordinate-domain-v1", "name": "transaction_sequence",
        "network": "solana-mainnet", "kind": "transaction_index", "unit": "index",
    }
    left_schema = coordinate_samples.schema(**base)
    right_schema = coordinate_samples.schema(
        **base, coordinate_domain=block_domain, coordinate_domains=[block_domain, slot_domain, extra_domain]
    )
    left_use = use(schema=left_schema)
    right_use = use(schema=right_schema)
    result = rc.analyze({"left": left_use, "right": right_use})
    assert result["compatibility_status"] == "declared_incompatible"
    assert {
        "coordinate_domain_mismatch", "coordinate_domain_pin_mismatch",
        "coordinate_domain_registry_mismatch",
    } <= set(result["reasons"])
    assert left_use["schema"]["coordinate_domain_pin"] != right_use["schema"]["coordinate_domain_pin"]

    registry_only = coordinate_samples.schema(**base, coordinate_domains=[slot_domain, extra_domain])
    registry_result = rc.analyze({"left": use(schema=left_schema), "right": use(schema=registry_only)})
    assert registry_result["compatibility_status"] == "declared_incompatible"
    assert "coordinate_domain_registry_mismatch" in registry_result["reasons"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"role": "validation"}, "representation_role"),
        ({"cutoff_ns": True}, "representation_cutoff"),
        ({"cutoff_ns": -1}, "representation_cutoff"),
        ({"snapshot_pin": "A" * 64}, "representation_snapshot_pin"),
        ({"dependency_semantics": " "}, "representation_dependency_semantics"),
        ({"profile": []}, "representation_profile"),
    ],
)
def test_invalid_metadata_fails_closed(changes, reason):
    with pytest.raises(ValueError, match=reason):
        rc.describe_use(use(**changes))


def test_profile_and_clock_metadata_are_compared_and_missing_evidence_stays_unknown():
    profile_change = copy.deepcopy(PROFILE)
    profile_change["cutoff_ns"] = 101
    result = rc.analyze({"left": use(), "right": use(profile=profile_change)})
    assert "profile_descriptor_mismatch" in result["reasons"]
    assert "cutoff_mismatch" not in result["reasons"]
    result = rc.analyze({"left": use(profile=None), "right": use(profile=None)})
    assert result["compatibility_status"] == "unknown"
    assert result["reasons"] == ["profile_evidence_unknown"]
    assert not result["compatible"]


def test_role_cutoff_and_dependency_semantics_mismatches_have_stable_order():
    # A non-train role is invalid at the use boundary; other declared differences are reportable.
    result = rc.analyze({"left": use(), "right": use(cutoff_ns=101, dependency_semantics="other")})
    assert result["reasons"] == ["cutoff_mismatch", "dependency_semantics_mismatch"]


def test_historical_replay_and_point_in_time_are_distinct_claims():
    historical = schema(availability="historical_replay")
    result = rc.analyze({"left": use(schema=historical), "right": use()})
    assert "availability_mismatch" in result["reasons"]
    assert result["compatibility_status"] == "declared_incompatible"


def test_legacy_v1_limits_are_explicit_and_do_not_invent_units_or_clocks():
    from memecoin_experience.records import contract

    legacy = contract(8)
    description = rc.describe_use(use(schema=legacy))
    assert description["features"][0]["unit"] is None
    assert description["targets"][0]["kind"] is None
    assert description["availability_status"] == "unknown_legacy"
    assert description["representation_pin"] is None
    assert any("Legacy v1" in limit for limit in description["limitations"])
    compared = rc.analyze({"left": use(schema=legacy), "right": use(schema=legacy)})
    assert compared["compatibility_status"] == "unknown"
    assert "legacy_descriptor_evidence_unknown" in compared["reasons"]


@pytest.mark.parametrize("payload", [None, {}, {"left": use()}, {"left": use(), "right": use(), "extra": 1}])
def test_job_requires_exact_pair(payload):
    with pytest.raises(ValueError, match="representation_job_fields"):
        rc.analyze(payload)


def test_module_cli_reports_structured_failure_and_success(tmp_path):
    job = tmp_path / "job.json"
    job.write_text('{"left":{},"right":{}}', encoding="utf-8")
    bad = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_compatibility", "--job", str(job)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert bad.returncode == 2
    assert json.loads(bad.stderr) == {"error": "representation_use_fields"}
    job.write_text(json.dumps({"left": use(), "right": use()}), encoding="utf-8")
    good = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_compatibility", "--job", str(job)],
        text=True,
        capture_output=True,
        check=False,
    )
    assert good.returncode == 0
    assert json.loads(good.stdout)["compatibility_status"] == "declared_compatible"
