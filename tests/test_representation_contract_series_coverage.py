import copy
import json
import subprocess
import sys

import pytest

from memecoin_experience import representation_compatibility as rc
from memecoin_experience import representation_contract_series_coverage as coverage


PIN = "a" * 64
PROFILE = {
    "name": "fixture",
    "source_pin": "b" * 64,
    "continuous_source_pin": None,
    "stream": "fixture-stream",
    "features": [{"name": "close", "unit": "usd"}],
    "availability": "point_in_time",
    "cutoff_ns": 100,
    "producer": {"implementation": "c" * 64, "numerics": "d" * 64},
}


def use(**changes):
    schema = {
        "schema": "brain-experience-v2",
        "layout": "dense-sequence-f64-v1",
        "context": 1,
        "features": [{"name": "close", "unit": "usd", "modality": "market"}],
        "targets": [{"name": "return", "unit": "log_ratio", "kind": "endpoint_log_return@1ns"}],
        "representation": {"name": "fixture", "version": "1", "code_sha": "d" * 64},
        "availability": "point_in_time",
    }
    value = {
        "schema": schema,
        "role": "train",
        "cutoff_ns": 100,
        "snapshot_pin": PIN,
        "profile": copy.deepcopy(PROFILE),
        "dependency_semantics": "fixture-dependencies-v1",
    }
    value.update(changes)
    return value


def request(entries=(), uses=()):
    return {"schema": "representation-contract-series-coverage-request-v1",
            "entries": list(entries), "uses": list(uses)}


def item(label, declared_use):
    return {"label": label, "use": declared_use}


def test_matrix_preserves_direction_reasons_native_pins_and_unknown_vs_missing():
    source = use()
    unknown = use(profile=None)
    different_cutoff = use(cutoff_ns=101)
    payload = request(
        [item("source", source), item("uncertain", unknown), item("missing", None)],
        [item("same", source), item("later", different_cutoff)],
    )
    before = copy.deepcopy(payload)
    result = coverage.analyze(payload)
    assert payload == before
    assert result["schema"] == "representation-contract-series-coverage-result-v1"
    same, later = result["matrix"][0]["cells"]
    assert same["left"] == {"kind": "entry", "use": source}
    assert same["right"] == {"kind": "requested_use", "use": source}
    assert same["analysis"] == rc.analyze({"left": source, "right": source})
    assert same["checks_not_run"] is False
    assert "cutoff_mismatch" in later["reasons"]
    assert result["matrix"][1]["cells"][0]["compatibility_status"] == "unknown"
    missing = result["matrix"][2]["cells"][0]
    assert missing["compatibility_status"] == "missing"
    assert missing["checks_not_run"] is True
    assert missing["analysis"] is None


def test_empty_products_still_validate_supplied_declarations_and_limits():
    assert coverage.analyze(request([], [item("declared", use())]))["matrix"] == []
    assert coverage.analyze(request([item("unused", use())], []))["matrix"] == [{"entry_index": 0, "cells": []}]
    with pytest.raises(ValueError, match="native_use_invalid"):
        coverage.analyze(request([], [item("bad", {})]))
    with pytest.raises(ValueError, match="requested_use_required"):
        coverage.analyze(request([], [item("bad", None)]))
    with pytest.raises(ValueError, match="uses_limit"):
        coverage.analyze(request(
            [item(str(i), use()) for i in range(16)],
            [item(str(i), use()) for i in range(9)],
        ))


def test_exact_repeats_are_explicit_and_large_integer_unicode_are_preserved():
    huge = 10 ** 120
    declaration = use(cutoff_ns=huge)
    result = coverage.analyze(request(
        [item("λ / first", declaration), item("λ / repeat", copy.deepcopy(declaration))],
        [item("request", declaration), item("request repeat", copy.deepcopy(declaration))],
    ))
    assert result["entries"][1]["exact_repeat_of_index"] == 0
    assert result["uses"][1]["exact_repeat_of_index"] == 0
    assert result["entries"][0]["use"]["cutoff_ns"] == huge
    assert result["matrix"][1]["cells"][1]["exact_repeat_of_cell"] == [0, 0]


def test_request_shape_and_json_budget_fail_closed():
    with pytest.raises(ValueError, match="request_fields"):
        coverage.analyze({"schema": "wrong", "entries": [], "uses": [], "extra": 1})
    with pytest.raises(ValueError, match="integer_digits"):
        coverage.analyze(request([], [item("large", use(cutoff_ns=10 ** 128))]))
    with pytest.raises(ValueError, match="request_size"):
        coverage.analyze(request([], [item("large", use(dependency_semantics="x" * 140000))]))


def test_cli_requires_fresh_output_and_writes_complete_result(tmp_path):
    source = tmp_path / "request.json"
    output = tmp_path / "result.json"
    source.write_text(json.dumps(request([item("first", use())], [item("ask", use())])), encoding="utf-8")
    command = [sys.executable, "-m", "memecoin_experience.representation_contract_series_coverage",
               str(source), "--output", str(output)]
    success = subprocess.run(command, text=True, capture_output=True, check=False)
    assert success.returncode == 0
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["matrix"][0]["cells"][0]["compatibility_status"] == "declared_compatible"
    denied = subprocess.run(command, text=True, capture_output=True, check=False)
    assert denied.returncode == 2
    assert json.loads(denied.stderr)["error"].endswith("output_create_failed")
    alias = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.representation_contract_series_coverage",
         str(source), "--output", str(source)],
        text=True, capture_output=True, check=False,
    )
    assert alias.returncode == 2
    assert json.loads(alias.stderr)["error"].endswith("output_aliases_input")
