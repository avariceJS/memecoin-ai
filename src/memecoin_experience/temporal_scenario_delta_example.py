"""Build and run a paired strict temporal report using a sealed synthetic snapshot.

Run ``python -m memecoin_experience.temporal_scenario_delta_example --directory DIR``.
The directory must be new or empty. The generated request can also be replayed with
``python -m memecoin_experience.temporal_scenario_delta_cli --input DIR/request.json --output DIR/replayed-report.json``.
All rows and artifacts are synthetic; the comparison is diagnostic only.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from .temporal_snapshot_example import _build_fixture
from .temporal_scenario_delta import analyze_artifacts


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, metavar="DIRECTORY", help="new or empty output directory")
    return parser


def _write_json(path: Path, value):
    path.write_text(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                               allow_nan=False) + "\n", encoding="utf-8")


def main(argv=None):
    args = _parser().parse_args(argv)
    directory = Path(args.directory)
    try:
        if directory.is_symlink():
            raise ValueError("directory_must_not_be_symlink")
        if directory.exists():
            if not directory.is_dir() or any(directory.iterdir()):
                raise ValueError("directory_must_be_new_or_empty")
        else:
            directory.mkdir(parents=True)
        snapshot, first_review, _legacy_request = _build_fixture(directory)
        second_review = json.loads(json.dumps(first_review))
        # Move one explicit test row into train. The overlap pair therefore disappears
        # under a changed declared assignment; this is not an inferred resolution.
        for assignment in second_review["assignments"]:
            if assignment["group_id"] == "synthetic-overlap-test":
                assignment["split"] = "train"
        reference = {"store": str(directory / "snapshot-store"), "pin": snapshot.pin,
                     "role": "train", "sources": []}
        request = {"snapshot_ref": reference, "scenarios": [
            {"name": "declared-before", "review": first_review, "embargo": 0},
            {"name": "declared-after", "review": second_review, "embargo": 0},
        ]}
        report = analyze_artifacts(request)
        _write_json(directory / "scenario-a.json", first_review)
        _write_json(directory / "scenario-b.json", second_review)
        _write_json(directory / "request.json", request)
        _write_json(directory / "report.json", report)
        cli = ("python -m memecoin_experience.temporal_scenario_delta_cli "
               f"--input {shlex.quote(str(directory / 'request.json'))} "
               f"--output {shlex.quote(str(directory / 'replayed-report.json'))}")
        print(f"Sealed synthetic snapshot: {directory / 'snapshot-store'}")
        print(f"Paired request: {directory / 'request.json'}")
        print(f"Report: {directory / 'report.json'}")
        print(f"Replay with the domain CLI: {cli}")
        print("Hand check: synthetic-train overlaps synthetic-overlap-test before its declared reassignment to train.")
        return 0
    except (OSError, TypeError, ValueError, ImportError) as exc:
        print(f"temporal scenario delta example: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
