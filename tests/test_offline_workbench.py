"""Independent request-boundary checks for the offline workbench."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

import memecoin_experience.offline_workbench as workbench
from memecoin_experience.offline_workbench import _canonical, analyze
from memecoin_experience.research_dossier_rendering import dumps_json


def _input(identity: str = "unused", payload: object | None = None) -> dict:
    value = {} if payload is None else payload
    return {
        "id": identity,
        "payload": value,
        "input_sha256": hashlib.sha256(dumps_json(value).encode("utf-8")).hexdigest(),
    }


def _request(inputs: list[dict] | None = None, stages: list[dict] | None = None) -> dict:
    return {
        "schema": "brain-offline-workbench-request.v1",
        "inputs": [_input()] if inputs is None else inputs,
        "stages": [] if stages is None else stages,
    }


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (float("nan"), "workbench_value_nonfinite"),
        ({1: "not a JSON key"}, "workbench_value_key"),
        ("\ud800", "workbench_value_unicode"),
    ],
)
def test_iterative_json_boundary_rejects_non_json_values(value: object, code: str) -> None:
    with pytest.raises(ValueError, match=code):
        _canonical(value, limit=1024, code="workbench_value")


def test_iterative_json_boundary_rejects_cycle_and_depth_before_copy() -> None:
    cycle: list[object] = []
    cycle.append(cycle)
    with pytest.raises(ValueError, match="workbench_value_cycle"):
        _canonical(cycle, limit=1024, code="workbench_value")

    nested: object = None
    for _ in range(34):
        nested = [nested]
    with pytest.raises(ValueError, match="workbench_value_depth"):
        _canonical(nested, limit=1024, code="workbench_value")


def test_oversized_integer_is_rejected_before_decimal_sizing(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_abs(_value: int) -> int:
        raise AssertionError("oversized integer reached decimal sizing")

    monkeypatch.setattr(workbench, "abs", unexpected_abs, raising=False)
    with pytest.raises(ValueError, match="workbench_value_size"):
        workbench._walk_json(1 << 1000, byte_limit=8, code="workbench_value")


@pytest.mark.parametrize("value", [0, -10**100, 10**1000, 10**5000,
                                   "snowman ☃\nquote \" slash \\", {"é": [True, None, 1.25]}],
                         ids=["zero", "negative_integer", "large_integer", "very_large_integer", "unicode_escapes", "nested_json"])
def test_preflight_size_matches_canonical_utf8_json(value: object) -> None:
    encoded = dumps_json(value).encode("utf-8")
    workbench._walk_json(value, byte_limit=len(encoded), code="workbench_value")
    with pytest.raises(ValueError, match="workbench_value_size"):
        workbench._walk_json(value, byte_limit=len(encoded) - 1, code="workbench_value")


def test_empty_valid_controls_and_all_input_hashes_are_checked() -> None:
    # Empty input/stage arrays are a valid complete control request.
    result = analyze(_request(inputs=[], stages=[]))
    assert result["status"] == "complete"
    assert result["inputs"] == []
    assert result["stages"] == []
    without_bundle_hash = dict(result)
    bundle_hash = without_bundle_hash.pop("bundle_sha256")
    assert bundle_hash == hashlib.sha256(dumps_json(without_bundle_hash).encode("utf-8")).hexdigest()

    bad = _input("unused", {"x": 1})
    bad["input_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="workbench_input_hash_mismatch"):
        analyze(_request(inputs=[bad], stages=[]))


def test_duplicate_ids_bad_references_and_bool_parameter_shape_are_rejected() -> None:
    valid = _input("same", {})
    with pytest.raises(ValueError, match="workbench_duplicate_input_id"):
        analyze(_request(inputs=[valid, valid], stages=[]))

    stage = {"id": "s", "adapter": "availability_profile", "input_id": "missing",
             "parameters": {}, "mandatory": True}
    with pytest.raises(ValueError, match="workbench_unknown_input_reference"):
        analyze(_request(inputs=[], stages=[stage]))

    stage["input_id"] = "unused"
    stage["parameters"] = {"enabled": False}
    with pytest.raises(ValueError, match="workbench_parameters"):
        analyze(_request(stages=[stage]))


def test_optional_unknown_adapter_is_explicit_partial_and_mandatory_has_no_bundle() -> None:
    stage = {"id": "s", "adapter": "not_allowlisted", "input_id": "unused",
             "parameters": {}, "mandatory": False}
    result = analyze(_request(stages=[stage]))
    assert result["status"] == "partial"
    assert result["stages"] == [{
        **stage, "status": "unknown", "verification": "unknown",
        "reason": "workbench_unknown_adapter",
    }]

    stage["mandatory"] = True
    with pytest.raises(ValueError, match="workbench_mandatory_stage_failed"):
        analyze(_request(stages=[stage]))


@pytest.mark.parametrize("length", [1, 128, 129])
def test_adapter_id_length_boundary_in_core_and_both_cli_formats(length: int) -> None:
    adapter = "x" * length
    request = _request(stages=[{
        "id": "optional", "adapter": adapter, "input_id": "unused",
        "parameters": {}, "mandatory": False,
    }])
    if length > 128:
        with pytest.raises(ValueError, match="workbench_adapter_id"):
            analyze(request)
    else:
        result = analyze(request)
        assert result["status"] == "partial"
        assert result["stages"][0]["adapter"] == adapter

    encoded = dumps_json(request)
    for arguments in ([], ["--markdown"]):
        completed = subprocess.run(
            [sys.executable, "-m", "memecoin_experience.workbench_cli", *arguments],
            input=encoded, text=True, capture_output=True,
        )
        if length > 128:
            assert completed.returncode == 2
            assert completed.stdout == ""
            assert completed.stderr == "workbench_adapter_id\n"
        else:
            assert completed.returncode == 0 and completed.stderr == ""
            if arguments:
                assert "partial" in completed.stdout and "unknown" in completed.stdout
            else:
                bundle = json.loads(completed.stdout)
                assert bundle["status"] == "partial"
                assert bundle["stages"][0]["status"] == "unknown"


def test_request_and_payload_size_limits_are_enforced() -> None:
    with pytest.raises(ValueError, match="workbench_input_size"):
        analyze(_request(inputs=[_input("large", "x" * (1 << 18))], stages=[]))

    too_large = {"schema": "brain-offline-workbench-request.v1", "inputs": [],
                 "stages": [], "unexpected": "x" * (1 << 20)}
    with pytest.raises(ValueError, match="workbench_request_size"):
        analyze(too_large)


@pytest.mark.parametrize("payload", [[10**1000] * 270, ["☃"] * 53_000, ["\n"] * 60_000],
                         ids=["repeated_integers", "cumulative_utf8", "cumulative_escapes"])
def test_cumulative_size_is_rejected_before_json_helpers(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    # Each element fits alone, but numeric digits, retained UTF-8 bytes, or
    # JSON escapes make the aggregate exceed the per-input limit. No copy or
    # serializer may run before the bounded walk rejects it.
    request = _request(inputs=[{"id": "numbers", "payload": payload,
                               "input_sha256": "0" * 64}], stages=[])

    def unexpected_helper(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("JSON helper ran before bounded preflight")

    monkeypatch.setattr(workbench, "copy_json", unexpected_helper)
    monkeypatch.setattr(workbench, "dumps_json", unexpected_helper)
    with pytest.raises(ValueError, match="workbench_input_size"):
        analyze(request)
