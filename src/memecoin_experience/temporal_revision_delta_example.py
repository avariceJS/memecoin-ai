"""Build and compare two sealed synthetic temporal snapshot revisions.

Run ``python -m memecoin_experience.temporal_revision_delta_example --directory DIR``.
The new or empty directory receives both stores, ``request.json`` and
``report.json``. Replay the same request with
``python -m memecoin_experience.temporal_revision_delta_cli --input DIR/request.json --output DIR/replayed-report.json``.
All inputs are synthetic; the comparison describes persisted evidence only.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from .temporal_revision_delta import analyze_artifacts
from .temporal_revision_delta_fixtures import build_pair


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
        request = build_pair(directory)
        report = analyze_artifacts(request)
        _write_json(directory / "request.json", request)
        _write_json(directory / "report.json", report)
        cli = ("python -m memecoin_experience.temporal_revision_delta_cli "
               f"--input {shlex.quote(str(directory / 'request.json'))} "
               f"--output {shlex.quote(str(directory / 'replayed-report.json'))}")
        print(f"Sealed synthetic snapshots: {directory / 'before-store'} and {directory / 'after-store'}")
        print(f"Two-revision request: {directory / 'request.json'}")
        print(f"Report: {directory / 'report.json'}")
        print(f"Replay with the domain CLI: {cli}")
        print("Hand check: synthetic-test retains its row identity and review choice while its exact target extent changes.")
        return 0
    except (OSError, TypeError, ValueError, ImportError) as exc:
        print(f"temporal revision delta example: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
