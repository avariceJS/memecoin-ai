"""Challenge the paired API and CLI with the hand-derived sealed oracle."""

import json
import subprocess
import sys

from memecoin_experience.temporal_scenario_delta import analyze_artifacts

from test_experience_temporal_scenario_oracle import (
    _identity,
    _review,
    _row,
    _sealed,
    _primary_state,
    EXPECTED_ROW_TRANSITIONS,
)


def test_hand_derived_pair_oracle_survives_api_and_domain_cli(tmp_path):
    rows = [
        _row("A", [{"extent": (0, 2)}, {"extent": (10, 12)}], [(30, 32), (13, 14)]),
        _row("B", [{"extent": (2, 4)}, {"extent": (5, 6)}], [(11, 13)]),
        _row("C", [{"extent": (4, 5)}], [(6, 7), (100, 101)]),
        _row("D", [{"extent": (100, 102)}], [(110, 112)]),
        _row("E", [{"extent": (10, 11)}], [(12, 13)], statuses=["pending"]),
        _row("F", [{"extent": (7, 8)}], [(40, 41)]),
    ]
    reference, evidence = _sealed(tmp_path, rows, target_count=2)
    before_review = _review(evidence, {
        "A": "train", "B": "test", "C": "train", "D": "test", "E": "test", "F": "train",
    })
    after_review = _review(evidence, {
        "A": "test", "B": "train", "C": "train", "D": "test", "E": "test", "F": "train",
    }, excluded=("C",))
    request = {"snapshot_ref": reference, "scenarios": [
        {"name": "before", "review": before_review, "embargo": 1},
        {"name": "after", "review": after_review, "embargo": 0},
    ]}

    api_report = analyze_artifacts(request)
    before, after = (item["report"] for item in api_report["scenarios"])
    assert before["snapshot_evidence"] == after["snapshot_evidence"]
    assert before["row_accounting"]["counts"]["snapshot_rows"] == 6
    assert after["row_accounting"]["counts"]["snapshot_rows"] == 6

    # Literal pairs from persisted half-open extents and native strict embargo.
    assert {_identity(before, item) for item in before["conflicts"]} == {
        (("A", "input_dependency", 1, 10, 12), ("B", "target_window", 0, 11, 13), "overlap"),
        (("A", "target_window", 1, 13, 14), ("B", "target_window", 0, 11, 13), "embargo"),
        (("C", "input_dependency", 0, 4, 5), ("B", "input_dependency", 0, 2, 4), "embargo"),
        (("C", "target_window", 0, 6, 7), ("B", "input_dependency", 1, 5, 6), "embargo"),
        (("C", "target_window", 1, 100, 101), ("D", "input_dependency", 0, 100, 102), "overlap"),
    }
    assert {_identity(before, item) for item in before["partial_conflicts"]} == {
        (("A", "input_dependency", 1, 10, 12), ("E", "input_dependency", 0, 10, 11), "overlap"),
    }
    assert {_identity(after, item) for item in after["conflicts"]} == {
        (("B", "target_window", 0, 11, 13), ("A", "input_dependency", 1, 10, 12), "overlap"),
    }
    assert after["partial_conflicts"] == []
    assert after["row_accounting"]["excluded"] == ["C"]
    assert after["mapping"]["rows"]["E"]["unknown_reasons"] == ["target_status_pending"]

    transitions = {
        row_id: (_primary_state(before, row_id), _primary_state(after, row_id),
                 row_id in before["row_accounting"]["conflicting"],
                 row_id in after["row_accounting"]["conflicting"])
        for row_id in before["snapshot_evidence"]["snapshot"]["row_ids"]
    }
    assert transitions == EXPECTED_ROW_TRANSITIONS
    assert api_report["denominators"] == {
        "snapshot_rows": 6,
        "row_pair_conflicts_before": 5,
        "row_pair_conflicts_after": 1,
        "segment_pair_conflicts_before": 6,
        "segment_pair_conflicts_after": 1,
        "transition_matrix_rows": 6,
        "partition_rows": {
            "eligible": {"before": 5, "after": 4},
            "excluded": {"before": 0, "after": 1},
            "unassigned": {"before": 0, "after": 0},
            "unknown": {"before": 1, "after": 1},
        },
    }
    assert "not resolution or safety improvement" in " ".join(api_report["limitations"])

    request_path = tmp_path / "request.json"
    report_path = tmp_path / "cli-report.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.temporal_scenario_delta_cli",
         "--input", str(request_path), "--output", str(report_path)],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(report_path.read_text(encoding="utf-8")) == api_report
