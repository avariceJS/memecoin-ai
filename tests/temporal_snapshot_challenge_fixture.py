"""Independent sealed v3 fixture with coordinates chosen for manual auditing."""

from __future__ import annotations

import hashlib

from memecoin_experience import coordinate_samples
from memecoin_experience.storage import Snapshot, build


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def _row(name, origin, dependencies, target, *, status="exact"):
    pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    return {
        "id": name,
        "pool": "synthetic/independent-challenge",
        "origin": {"domain_pin": pin, "coordinate": origin, "position": []},
        "decision_ns": 9_000 + origin,
        "input_available_ns": 9_100 + origin,
        "availability_mode": "historical_replay",
        "input_dependencies": [
            {"artifact_sha": _sha(f"{name}:dep:{index}"), "domain_pin": pin,
             "start_coordinate": start, "end_coordinate_exclusive": end,
             "available_ns": 9_100 + origin}
            for index, (start, end) in enumerate(dependencies)
        ],
        "values": [[float(origin)]],
        "targets": [1 if status == "exact" else None],
        "target_status": [status],
        "target_windows": [{
            "domain_pin": pin,
            "start_coordinate": target[0],
            "end_coordinate_exclusive": target[1],
            "maturity_coordinate_exclusive": target[1],
            "completion_status": "complete" if status == "exact" else "unknown",
            "completion_evidence": [_sha(f"{name}:target")] if status == "exact" else [],
            "support_reasons": [] if status == "exact" else ["not_yet_complete"],
        }],
        "target_available_ns": [9_300 + origin if status == "exact" else None],
        "target_details": [{}],
        "provenance": [_sha(f"{name}:source")],
    }


def schema():
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "challenge_input", "unit": "slots", "modality": "process"}],
        targets=[{"name": "challenge_target", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )


def build_challenge(directory):
    """Persist exact extents whose pair outcomes can be enumerated by hand.

    Train A: dependencies [0,2), [8,9); target [20,22).
    Test B: dependencies [1,3), [8,10) overlap A's first and second dependency
    separately; target [22,24) touches A's target. Test C: dependency [9,10)
    touches A's second dependency and target [15,18) is disjoint. Test-gap's
    [4,5) lies inside the tempting [0,9) hull but intersects neither segment.
    Pending D has a real partial overlap with A.
    """
    rows = [
        _row("pending-D", 5, [(0, 1)], (30, 32), status="pending"),
        _row("train-A", 9, [(0, 2), (8, 9)], (20, 22)),
        _row("test-B", 10, [(1, 3), (8, 10)], (22, 24)),
        _row("test-C", 13, [(9, 10)], (15, 18)),
        _row("test-gap", 17, [(4, 5)], (30, 31)),
        _row("validation-E", 40, [(40, 41)], (42, 44)),
        _row("unassigned-F", 50, [(50, 51)], (52, 54)),
        _row("excluded-G", 60, [(0, 1)], (61, 63)),
    ]
    result = build(
        directory / "sealed-challenge-store", rows,
        sources=[{"kind": "synthetic", "pin": _sha("independent challenge source") }],
        cutoff=100_000, schema=schema(), chunk=3,
    )
    snapshot = Snapshot(directory / "sealed-challenge-store", result["snapshot"])
    row_ids = sorted(row["id"] for index in range(len(snapshot.parts))
                     for row in snapshot.partition(index)[1])
    split_by_row = {
        "train-A": "train", "test-B": "test",
        "test-C": "test", "test-gap": "test",
        "pending-D": "test", "validation-E": "validation",
        "excluded-G": "train",
    }
    review = {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin,
                     "row_ids": row_ids},
        "decisions": [
            {"row_id": row_id, "group_id": row_id,
             "disposition": "excluded" if row_id == "excluded-G" else "included"}
            for row_id in row_ids
        ],
        "assignments": [{"group_id": row_id, "split": split}
                        for row_id, split in sorted(split_by_row.items())],
        "split_plan": {"plan_id": "hand-derived-v1", "plan_sha256": _sha("hand-derived-v1"),
                       "declared_splits": ["train", "test", "validation"]},
        "strata": [], "row_strata": [],
    }
    request = {"snapshot_ref": {"store": str(snapshot.store), "pin": snapshot.pin,
                                "role": "train", "sources": []},
               "review": review, "embargo": 0}
    return snapshot, review, request
