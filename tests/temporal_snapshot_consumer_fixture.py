"""Synthetic sealed coordinate-sample fixture for the temporal consumer example."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from memecoin_experience import coordinate_samples
from memecoin_experience.storage import Snapshot, build


def _row(row_id: str, coordinate: int, dependency: tuple[int, int], target: tuple[int, int]):
    domain_pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    return {
        "id": row_id,
        "pool": "synthetic/example-pool",
        "origin": {"domain_pin": domain_pin, "coordinate": coordinate, "position": []},
        "decision_ns": 100,
        "input_dependencies": [
            {
                "artifact_sha": hashlib.sha256(row_id.encode()).hexdigest(),
                "domain_pin": domain_pin,
                "start_coordinate": dependency[0],
                "end_coordinate_exclusive": dependency[1],
                "available_ns": 100,
            }
        ],
        "input_available_ns": 100,
        "values": [[float(coordinate)]],
        "targets": [1],
        "target_status": ["exact"],
        "target_windows": [
            {
                "domain_pin": domain_pin,
                "start_coordinate": target[0],
                "end_coordinate_exclusive": target[1],
                "maturity_coordinate_exclusive": target[1],
                "completion_status": "complete",
                "completion_evidence": [hashlib.sha256((row_id + "-target").encode()).hexdigest()],
                "support_reasons": [],
            }
        ],
        "target_available_ns": [100],
        "target_details": [{}],
        "provenance": [hashlib.sha256(b"synthetic-provenance").hexdigest()],
    }


def make_schema():
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "synthetic_coordinate", "unit": "slot", "modality": "process"}],
        targets=[{"name": "synthetic_next_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )


def make_review(snapshot: Snapshot):
    ids = sorted(
        row["id"]
        for index in range(len(snapshot.parts))
        for row in snapshot.partition(index)[1]
    )
    splits = {"synthetic-train": "train", "synthetic-overlap-test": "test", "synthetic-touch-test": "test"}
    return {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin, "row_ids": ids},
        "decisions": [
            {"row_id": row_id, "group_id": row_id, "disposition": "included", "reason": None}
            for row_id in ids
        ],
        "assignments": [
            {"group_id": row_id, "split": splits[row_id]} for row_id in ids
        ],
        "split_plan": {
            "plan_id": "synthetic-declared-plan-v1",
            "plan_sha256": hashlib.sha256(b"synthetic-declared-plan-v1").hexdigest(),
            "declared_splits": ["train", "test"],
        },
        "strata": [],
        "row_strata": [],
    }


def build_fixture(directory: Path):
    """Build a real immutable snapshot with one overlap and one touching boundary."""
    store = directory / "snapshot-store"
    rows = [
        _row("synthetic-train", 10, (8, 11), (12, 16)),
        _row("synthetic-overlap-test", 14, (12, 15), (16, 18)),
        # The test dependency begins exactly at the train target's exclusive endpoint.
        _row("synthetic-touch-test", 20, (16, 18), (21, 23)),
    ]
    result = build(
        store,
        rows,
        sources=[{"kind": "synthetic", "pin": hashlib.sha256(b"sealed temporal demo").hexdigest()}],
        cutoff=200,
        schema=make_schema(),
        chunk=3,
    )
    snapshot = Snapshot(store, result["snapshot"])
    review = make_review(snapshot)
    request = {
        "snapshot_ref": {
            "store": str(store),
            "pin": snapshot.pin,
            "role": "train",
            "sources": [],
        },
        "review": review,
        "embargo": 0,
    }
    return snapshot, review, request


def write_json(path: Path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
