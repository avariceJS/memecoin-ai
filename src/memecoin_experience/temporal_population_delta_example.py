"""Create and inspect a real sealed synthetic snapshot turnover journey.

Run ``python -m memecoin_experience.temporal_population_delta_example --directory DIR``.
The directory receives two immutable sealed stores, a strict request and report.
Replay the request with :mod:`memecoin_experience.temporal_population_delta_cli`.
"""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from .temporal_population_delta import analyze_artifacts
from .temporal_population_delta_fixtures import build_pair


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
        request = build_pair(directory, shape="turnover")
        report = analyze_artifacts(request)
        _write_json(directory / "request.json", request)
        _write_json(directory / "report.json", report)
        cli = ("python -m memecoin_experience.temporal_population_delta_cli "
               f"--input {shlex.quote(str(directory / 'request.json'))} "
               f"--output {shlex.quote(str(directory / 'replayed-report.json'))}")
        population = report["population"]
        print(f"Sealed synthetic stores: {directory / 'before-store'} and {directory / 'after-store'}")
        print(f"Strict two-revision request: {directory / 'request.json'}")
        print(f"Population report: {directory / 'report.json'}")
        print(f"Retained {len(population['retained'])}; entering {len(population['entering'])}; leaving {len(population['leaving'])}.")
        print("Each side has sealed conflict evidence at its turnover endpoint; endpoint disappearance does not imply resolution.")
        print(f"Replay with the domain CLI: {cli}")
        return 0
    except (OSError, TypeError, ValueError, ImportError) as exc:
        print(f"temporal population delta example: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
