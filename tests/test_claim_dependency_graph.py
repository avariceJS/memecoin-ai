from __future__ import annotations

from copy import deepcopy

import pytest

from memecoin_runner.claim_dependency_graph import analyze


def test_reports_diamond_closure_roots_and_caller_presentation_order() -> None:
    payload = {
        "claim_ids": ["final", "right", "base", "left", "other"],
        "prerequisites": [
            {"claim_id": "final", "requires": ["right", "left"]},
            {"claim_id": "left", "requires": ["base"]},
            {"claim_id": "right", "requires": ["base"]},
        ],
    }

    result = analyze(payload)

    assert result["claim_ids"] == payload["claim_ids"]
    claims = {item["claim_id"]: item for item in result["claims"]}
    assert claims["final"] == {
        "claim_id": "final",
        "direct_prerequisites": ["left", "right"],
        "transitive_prerequisites": ["base", "left", "right"],
        "prerequisite_roots": ["base"],
    }
    assert result["root_claim_ids"] == ["base", "other"]
    assert result["terminal_claim_ids"] == ["final", "other"]
    assert result["topological_order"] == ["base", "left", "other", "right", "final"]
    assert result["summary"] == {"claim_count": 5, "edge_count": 4}


def test_analysis_is_deterministic_across_row_and_edge_order_and_does_not_mutate() -> None:
    payload = {
        "claim_ids": ["z", "b", "a", "c"],
        "prerequisites": [
            {"claim_id": "z", "requires": ["c", "b"]},
            {"claim_id": "c", "requires": ["a"]},
        ],
    }
    before = deepcopy(payload)
    reordered = {
        "claim_ids": payload["claim_ids"],
        "prerequisites": [
            {"claim_id": "c", "requires": ["a"]},
            {"claim_id": "z", "requires": ["b", "c"]},
        ],
    }

    first = analyze(payload)
    second = analyze(reordered)

    assert first == second
    assert payload == before


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (None, "input: expected object"),
        ({"claim_ids": [], "prerequisites": [], "extra": 1}, "exactly claim_ids and prerequisites"),
        ({"claim_ids": "c", "prerequisites": []}, "claim_ids: expected array"),
        ({"claim_ids": ["c", "c"], "prerequisites": []}, "claim_ids\\[1\\]: duplicate ID"),
        ({"claim_ids": [" "], "prerequisites": []}, "claim_ids\\[0\\]: expected nonempty string"),
        ({"claim_ids": [1], "prerequisites": []}, "claim_ids\\[0\\]: expected nonempty string"),
        ({"claim_ids": ["c"], "prerequisites": {}}, "prerequisites: expected array"),
        ({"claim_ids": ["c"], "prerequisites": [{"claim_id": "x", "requires": []}]}, "unknown claim ID"),
        ({"claim_ids": ["c"], "prerequisites": [{"claim_id": "c", "requires": []}, {"claim_id": "c", "requires": []}]}, "duplicate row"),
        ({"claim_ids": ["c"], "prerequisites": [{"claim_id": "c", "requires": "x"}]}, "requires: expected array"),
        ({"claim_ids": ["c"], "prerequisites": [{"claim_id": "c", "requires": ["x"]}]}, "unknown claim ID"),
        ({"claim_ids": ["c"], "prerequisites": [{"claim_id": "c", "requires": ["c"]}]}, "self prerequisite"),
        ({"claim_ids": ["a", "b"], "prerequisites": [{"claim_id": "a", "requires": ["b", "b"]}]}, "duplicate edge"),
        ({"claim_ids": ["a"], "prerequisites": [{"claim_id": "a", "requires": [], "extra": 1}]}, "expected exactly claim_id and requires"),
    ],
)
def test_rejects_malformed_or_ambiguous_graph_inputs(payload, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        analyze(payload)


@pytest.mark.parametrize(
    "rows",
    [
        [
            {"claim_id": "a", "requires": ["b"]},
            {"claim_id": "b", "requires": ["a"]},
        ],
        [
            {"claim_id": "a", "requires": ["b"]},
            {"claim_id": "b", "requires": ["c"]},
            {"claim_id": "c", "requires": ["a"]},
        ],
    ],
)
def test_rejects_cycles(rows) -> None:
    with pytest.raises(ValueError, match="cycle detected"):
        analyze({"claim_ids": ["a", "b", "c"], "prerequisites": rows})


def test_omitted_rows_and_empty_graph_have_explicit_zero_counts() -> None:
    result = analyze({"claim_ids": ["b", "a"], "prerequisites": []})
    assert result["claims"] == [
        {
            "claim_id": "b",
            "direct_prerequisites": [],
            "transitive_prerequisites": [],
            "prerequisite_roots": [],
        },
        {
            "claim_id": "a",
            "direct_prerequisites": [],
            "transitive_prerequisites": [],
            "prerequisite_roots": [],
        },
    ]
    assert result["summary"] == {"claim_count": 2, "edge_count": 0}
    assert analyze({"claim_ids": [], "prerequisites": []})["summary"] == {
        "claim_count": 0,
        "edge_count": 0,
    }
