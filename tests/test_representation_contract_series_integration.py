"""Independent end-to-end checks of the accepted series APIs on synthetic snapshots."""

import copy
import json

from memecoin_experience import representation_contract_series as history
from memecoin_experience import representation_contract_series_coverage as coverage
from memecoin_experience.storage import build
from test_representation_contract_series_oracle import _row, _schema, _use


def test_persisted_history_recurrence_missing_and_native_support(tmp_path):
    schema = _schema()
    store = tmp_path / "native-store"
    first, second = _row(1, status="exact", value=0), _row(2, status="masked")
    first["values"] = [[0.0, 2.0]]
    second["values"] = [[3.0, 4.0]]
    receipt = build(
        store,
        [first, second],
        sources=[{"kind": "synthetic", "pin": "d" * 64}],
        cutoff=1000,
        schema=schema,
        role="train",
        chunk=2,
    )
    inspect = {"store": str(store), "snapshot_pin": receipt["snapshot"], "expected_schema": schema}
    a = _use(schema, pin=receipt["snapshot"], cutoff=1000)
    b = _use(schema, pin=receipt["snapshot"], cutoff=1001, dependency="other-dependency")
    payload = {"schema": "representation-contract-series-request-v1", "entries": [
        {"label": "A1", "inspection": inspect, "use": a},
        {"label": "B", "inspection": inspect, "use": b},
        {"label": "gap", "inspection": None, "use": None},
        {"label": "A2", "inspection": inspect, "use": a},
    ]}
    before = copy.deepcopy(payload)
    result = history.analyze(payload)
    assert payload == before
    assert result["entries"][0]["inspection"]["feature_columns"][0]["zero"] == 1
    assert result["entries"][0]["inspection"]["feature_columns"][0]["denominator"] == 2
    assert result["entries"][2]["status"] == "missing"
    inspection_segments = result["channels"][0]["segments"]
    use_segments = result["channels"][1]["segments"]
    assert [(s["start_index"], s["end_index"]) for s in inspection_segments] == [(0, 1), (3, 3)]
    assert [(s["start_index"], s["end_index"]) for s in use_segments] == [(0, 0), (1, 1), (3, 3)]
    assert inspection_segments[1]["recurs_after_missing"] is True
    assert use_segments[2]["recurs_after_missing"] is True
    assert result["entries"][0]["inspection"]["profile"]["status"] == "declared_unverified"
    assert result["entries"][0]["declared_use"]["verification_status"] == "declared_only"
    assert result["repeats"][0]["prior_index"] == 0
    assert len(result["result_digest"]) == 64


def test_coverage_api_preserves_direction_unknown_and_missing():
    schema = _schema()
    left = _use(schema, cutoff=100, profile=None)
    right = _use(schema, cutoff=100, profile=None)
    result = coverage.analyze({
        "schema": "representation-contract-series-coverage-request-v1",
        "entries": [{"label": "source", "use": left}, {"label": "absent", "use": None}],
        "uses": [{"label": "request", "use": right}],
    })
    populated, missing = [row["cells"][0] for row in result["matrix"]]
    assert populated["left"]["use"] == left and populated["right"]["use"] == right
    assert populated["compatibility_status"] == "unknown"
    assert populated["checks_not_run"] is False
    assert missing["compatibility_status"] == "missing"
    assert missing["checks_not_run"] is True and missing["analysis"] is None
    assert result["verification_status"] == "declared_only"
    assert len(result["result_sha256"]) == 64


def test_history_module_cli_persisted_snapshot_to_fresh_output(tmp_path):
    schema = _schema()
    store = tmp_path / "store"
    row = _row(1, status="exact", value=0)
    row["values"] = [[0.0, 2.0]]
    receipt = build(store, [row],
                    sources=[{"kind": "synthetic", "pin": "e" * 64}],
                    cutoff=1000, schema=schema, role="train")
    payload = {"schema": "representation-contract-series-request-v1", "entries": [
        {"label": "only", "inspection": {"store": str(store), "snapshot_pin": receipt["snapshot"],
                                            "expected_schema": schema}, "use": None}
    ]}
    source, output = tmp_path / "request.json", tmp_path / "new-result.json"
    source.write_text(json.dumps(payload), encoding="utf-8")
    assert history.main([str(source), "--output", str(output)]) == 0
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["schema"] == "representation-contract-series-result-v1"
    assert saved["entries"][0]["inspection"]["rows"] == 1
    assert history.main([str(source), "--output", str(output)]) == 2
