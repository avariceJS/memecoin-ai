"""Build a complete synthetic sealed snapshot and consumer request in a new/empty directory.

Example::

    python -m memecoin_experience.temporal_snapshot_example --directory /tmp/temporal-demo
    python -m memecoin_experience.temporal_snapshot_cli --input /tmp/temporal-demo/request.json --output /tmp/temporal-demo/report.json

The generated request declares one train row, one overlapping test row and one test dependency
that touches (but does not overlap) the train target endpoint. All artifacts and provenance are
synthetic; assignments and a zero-slot embargo are declarations, not safety or admission claims.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import sys
from pathlib import Path

from . import coordinate_samples
from .storage import Snapshot, build


def _sample(row_id, coordinate, dependency, target):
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


def _review(snapshot):
    ids = sorted(
        row["id"]
        for index in range(len(snapshot.parts))
        for row in snapshot.partition(index)[1]
    )
    splits = {
        "synthetic-train": "train",
        "synthetic-overlap-test": "test",
        "synthetic-touch-test": "test",
    }
    return {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin, "row_ids": ids},
        "decisions": [
            {"row_id": row_id, "group_id": row_id, "disposition": "included", "reason": None}
            for row_id in ids
        ],
        "assignments": [{"group_id": row_id, "split": splits[row_id]} for row_id in ids],
        "split_plan": {
            "plan_id": "synthetic-temporal-example-v1",
            "plan_sha256": hashlib.sha256(b"synthetic-temporal-example-v1").hexdigest(),
            "declared_splits": ["train", "test"],
        },
        "strata": [],
        "row_strata": [],
    }


def _build_fixture(directory):
    store = directory / "snapshot-store"
    schema = coordinate_samples.schema(
        context=1,
        features=[{"name": "synthetic_coordinate", "unit": "slot", "modality": "process"}],
        targets=[{"name": "synthetic_next_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )
    rows = [
        _sample("synthetic-train", 10, (8, 11), (12, 16)),
        _sample("synthetic-overlap-test", 14, (12, 15), (16, 18)),
        _sample("synthetic-touch-test", 20, (16, 18), (21, 23)),
    ]
    result = build(
        store,
        rows,
        sources=[{"kind": "synthetic", "pin": hashlib.sha256(b"sealed temporal demo").hexdigest()}],
        cutoff=200,
        schema=schema,
        chunk=3,
    )
    snapshot = Snapshot(store, result["snapshot"])
    review = _review(snapshot)
    return snapshot, review, {
        "snapshot_ref": {"store": str(store), "pin": snapshot.pin, "role": "train", "sources": []},
        "review": review,
        "embargo": 0,
    }


def _write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, metavar="DIRECTORY", help="new or empty output directory")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    directory = Path(args.directory)
    try:
        if directory.exists():
            if not directory.is_dir() or any(directory.iterdir()):
                raise ValueError("directory_must_be_new_or_empty")
        else:
            directory.mkdir(parents=True)
        _snapshot, review, request = _build_fixture(directory)
        _write_json(directory / "request.json", request)
        _write_json(directory / "review.json", review)
        print(f"Synthetic sealed snapshot store: {directory / 'snapshot-store'}")
        print(f"Request: {directory / 'request.json'}")
        print(f"Review declarations: {directory / 'review.json'}")
        print("Run the strict consumer:")
        print(
            "python -m memecoin_experience.temporal_snapshot_cli "
            f"--input {shlex.quote(str(directory / 'request.json'))} "
            f"--output {shlex.quote(str(directory / 'report.json'))}"
        )
        print("Expected hand-check: synthetic-train overlaps synthetic-overlap-test; the dependency for synthetic-touch-test starts at the train target's exclusive endpoint.")
        return 0
    except (OSError, TypeError, ValueError) as exc:
        print(f"temporal snapshot example: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
