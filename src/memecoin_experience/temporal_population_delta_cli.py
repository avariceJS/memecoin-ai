"""Analyze two pinned sealed snapshots for exact row-population turnover.

Run ``python -m memecoin_experience.temporal_population_delta_cli --input REQUEST [--output REPORT]``.
The strict JSON request has exactly ``{"revisions":[before,after]}``, with each
revision declaring ``name``, ``snapshot_ref``, ``review`` and ``embargo``.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path

MAX_REQUEST_BYTES = 1024 * 1024


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _constant(_value):
    raise ValueError("nonfinite_json_number")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite_json_number")
    return number


def _strict_json(path: Path):
    if path.is_symlink() or not path.is_file():
        raise ValueError("input_not_regular_file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("request_too_large")
    try:
        value = json.loads(raw.decode("utf-8", errors="strict"), object_pairs_hook=_pairs,
                           parse_constant=_constant, parse_float=_finite_float)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid_request_json") from exc
    if type(value) is not dict or set(value) != {"revisions"}:
        raise ValueError("request_fields")
    revisions = value["revisions"]
    if type(revisions) is not list or len(revisions) != 2:
        raise ValueError("request_revisions")
    if any(type(item) is not dict or set(item) != {"name", "snapshot_ref", "review", "embargo"}
           for item in revisions):
        raise ValueError("revision_fields")
    return value


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _stores(request: dict):
    stores = []
    for revision in request.get("revisions", []):
        ref = revision.get("snapshot_ref") if type(revision) is dict else None
        if type(ref) is not dict:
            continue
        values = [ref.get("store")]
        sources = ref.get("sources")
        if type(sources) is list:
            values.extend(item.get("store") for item in sources if type(item) is dict)
        for value in values:
            if not isinstance(value, (str, os.PathLike)):
                continue
            raw = Path(value).absolute()
            if any(path.is_symlink() for path in (raw, *raw.parents)):
                raise ValueError("snapshot_store_symlink")
            stores.append(raw.resolve(strict=True))
    return stores


def _store_files(store: Path):
    for root, dirs, files in os.walk(store, followlinks=False):
        root_path = Path(root)
        dirs[:] = [name for name in dirs if not (root_path / name).is_symlink()]
        for name in files:
            path = root_path / name
            if not path.is_symlink():
                yield path


def _reject_aliases(output: Path | None, input_path: Path, request: dict):
    source = input_path.resolve(strict=True)
    stores = _stores(request)
    if any(_inside(source, store) for store in stores):
        raise ValueError("request_inside_snapshot_store")
    for store in stores:
        for candidate in _store_files(store):
            try:
                if os.path.samefile(input_path, candidate):
                    raise ValueError("request_aliases_snapshot_store")
            except FileNotFoundError:
                continue
    if output is None:
        return
    if output.is_symlink():
        raise ValueError("output_symlink")
    destination = output.resolve(strict=False)
    if destination == source or (output.exists() and os.path.samefile(output, input_path)):
        raise ValueError("output_is_input_alias")
    for store in stores:
        if _inside(destination, store):
            raise ValueError("output_inside_snapshot_store")
        for candidate in _store_files(store):
            try:
                if output.exists() and os.path.samefile(output, candidate):
                    raise ValueError("output_aliases_snapshot_store")
            except FileNotFoundError:
                continue


def _atomic_write(output: Path, report: dict):
    parent = output.parent.resolve(strict=True)
    target = parent / output.name
    encoded = (json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False) + "\n").encode("utf-8")
    fd, name = tempfile.mkstemp(prefix=".temporal-population-report-", dir=parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
        directory_fd = os.open(parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        temporary.unlink(missing_ok=True)


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, metavar="REQUEST", help="strict UTF-8 JSON request (maximum 1 MiB)")
    parser.add_argument("--output", metavar="REPORT", help="atomically write canonical report; default is stdout")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        input_path = Path(args.input)
        request = _strict_json(input_path)
        output_path = Path(args.output) if args.output is not None else None
        _reject_aliases(output_path, input_path, request)
        from .temporal_population_delta import analyze_artifacts

        report = analyze_artifacts(request)
        encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                             allow_nan=False) + "\n"
        if output_path is None:
            sys.stdout.write(encoded)
        else:
            _atomic_write(output_path, report)
        return 0
    except (OSError, TypeError, ValueError, ImportError) as exc:
        print(f"temporal population delta CLI: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
