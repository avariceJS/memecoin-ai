import copy
import json

import pytest

from memecoin_experience import representation_contract_series as series


def _use(revision="a", cutoff=10):
    schema = {
        "schema": "brain-experience-v1", "features": ["price"], "targets": [1],
        "context": 1, "revision": revision,
    }
    return {"schema": schema, "role": "train", "cutoff_ns": cutoff,
            "snapshot_pin": "a" * 64, "profile": None,
            "dependency_semantics": "historical replay"}


def _payload(uses, missing=()):
    return {"schema": "representation-contract-series-request-v1", "entries": [
        {"label": f"e{i}", "inspection": None,
         "use": None if i in missing else use}
        for i, use in enumerate(uses)
    ]}


def test_declared_use_a_b_a_segments_and_repeat(monkeypatch):
    descriptions = {}

    def describe(use):
        fp = use["schema"]["revision"]
        return descriptions.setdefault(fp, {
            "schema": "experience-representation-description-v1", "use": copy.deepcopy(use),
            "profile": None, "profile_status": "unknown_missing", "verification_status": "declared_only",
            "availability_status": "unknown_legacy", "representation_identity_status": "unknown_legacy",
        })

    monkeypatch.setattr(series.representation_compatibility, "describe_use", describe)
    result = series.analyze(_payload([_use("A"), _use("B"), _use("A"), _use("A")]))
    segments = result["channels"][1]["segments"]
    assert [(s["start_index"], s["end_index"], s["recurs_after_change"]) for s in segments] == [
        (0, 0, False), (1, 1, False), (2, 3, True)
    ]
    assert result["repeats"][-1]["prior_index"] == 0
    assert result["entries"][0]["declared_use"]["verification_status"] == "declared_only"
    assert "result_digest" in result


def test_missing_breaks_contract_continuity(monkeypatch):
    monkeypatch.setattr(series.representation_compatibility, "describe_use", lambda use: {
        "schema": "d", "use": copy.deepcopy(use), "profile": None, "profile_status": "unknown_missing",
        "verification_status": "declared_only", "availability_status": "unknown_legacy",
        "representation_identity_status": "unknown_legacy",
    })
    result = series.analyze(_payload([_use(), _use(), _use()], missing={1}))
    segments = result["channels"][1]["segments"]
    assert [(s["start_index"], s["end_index"]) for s in segments] == [(0, 0), (2, 2)]
    assert not segments[1]["recurs_after_change"]
    assert result["entries"][1]["status"] == "missing"


def test_strict_envelope_labels_integer_and_nonfinite(monkeypatch):
    # The duplicate-label case is rejected before native use validation.
    monkeypatch.setattr(series.representation_compatibility, "describe_use", lambda use: {
        "schema": "d", "use": copy.deepcopy(use), "profile": None, "profile_status": "unknown_missing",
        "verification_status": "declared_only", "availability_status": "unknown_legacy",
        "representation_identity_status": "unknown_legacy",
    })
    with pytest.raises(ValueError, match="request_fields"):
        series.analyze({"schema": "wrong", "entries": [], "extra": True})
    payload = _payload([_use(), _use()])
    payload["entries"][1]["label"] = payload["entries"][0]["label"]
    with pytest.raises(ValueError, match="duplicate_label"):
        series.analyze(payload)
    with pytest.raises(ValueError, match="integer_limit"):
        series.analyze({"schema": "representation-contract-series-request-v1", "entries": [], "x": 10 ** 129})
    with pytest.raises(ValueError, match="nonfinite"):
        series.analyze({"schema": "representation-contract-series-request-v1", "entries": [], "x": float("nan")})


def test_cli_writes_fresh_output_only_after_success(tmp_path):
    inp, out = tmp_path / "in.json", tmp_path / "out.json"
    inp.write_text(json.dumps({"schema": "representation-contract-series-request-v1", "entries": []}))
    assert series.main([str(inp), "--output", str(out)]) == 0
    result = json.loads(out.read_text())
    assert result["schema"] == "representation-contract-series-result-v1"
    assert series.main([str(inp), "--output", str(out)]) == 2


def test_api_does_not_mutate_caller_payload(monkeypatch):
    monkeypatch.setattr(series.representation_compatibility, "describe_use", lambda use: {
        "schema": "d", "use": copy.deepcopy(use), "profile": None, "profile_status": "unknown_missing",
        "verification_status": "declared_only", "availability_status": "unknown_legacy",
        "representation_identity_status": "unknown_legacy",
    })
    payload = _payload([_use("λ")])
    original = copy.deepcopy(payload)
    series.analyze(payload)
    assert payload == original


def test_native_declaration_reader_is_used():
    from test_experience_representation_compatibility import use as native_use

    result = series.analyze(_payload([native_use()]))
    assert result["entries"][0]["declared_use"]["verification_status"] == "declared_only"
    assert result["entries"][0]["declared_use_fingerprint"]


def test_persisted_native_inspection_and_module_cli(tmp_path):
    from test_experience_representation_inspection import _snapshot

    store, pin, schema = _snapshot(tmp_path)
    payload = {"schema": "representation-contract-series-request-v1", "entries": [
        {"label": "persisted", "inspection": {
            "store": str(store), "snapshot_pin": pin, "expected_schema": schema, "row_chunk": 1,
        }, "use": None},
    ]}
    result = series.analyze(payload)
    inspection = result["entries"][0]["inspection"]
    assert inspection["rows"] == 3
    assert inspection["feature_columns"][0]["denominator"] == 3
    inp, out = tmp_path / "series.json", tmp_path / "series-result.json"
    inp.write_text(json.dumps(payload))
    assert series.main([str(inp), "--output", str(out)]) == 0
    saved = json.loads(out.read_text())
    assert saved["result_digest"] == result["result_digest"]
