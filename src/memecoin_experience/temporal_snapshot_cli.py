"""Analyze a strict temporal review request against an explicitly sealed snapshot.

Run with ``python -m memecoin_experience.temporal_snapshot_cli --input REQUEST [--output REPORT]``.
The request has exactly ``snapshot_ref``, ``review`` and ``embargo`` fields. The temporal
example module writes a complete request and prints this exact command for its generated file.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import stat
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
    with path.open("rb") as stream:
        raw = stream.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("request_too_large")
    try:
        content = raw.decode("utf-8", errors="strict")
        value = json.loads(
            content,
            object_pairs_hook=_pairs,
            parse_constant=_constant,
            parse_float=_finite_float,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid_request_json") from exc
    if not isinstance(value, dict) or set(value) != {"snapshot_ref", "review", "embargo"}:
        raise ValueError("request_fields")
    return value


def _within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _reject_protected_output(output: Path, input_path: Path, request: dict):
    destination = output.resolve(strict=False)
    source = input_path.resolve(strict=True)
    if destination == source:
        raise ValueError("output_is_input")
    if output.exists() and os.path.samefile(output, input_path):
        raise ValueError("output_is_input_alias")

    ref = request.get("snapshot_ref")
    if isinstance(ref, dict):
        stores = [ref.get("store")]
        sources = ref.get("sources")
        if isinstance(sources, list):
            stores.extend(item.get("store") for item in sources if isinstance(item, dict))
        for raw_store in stores:
            if not isinstance(raw_store, (str, os.PathLike)):
                continue
            store = Path(raw_store).resolve(strict=True)
            if _within(destination, store):
                raise ValueError("output_inside_snapshot_store")
            if output.exists():
                # Atomic replacement would not mutate a hard-linked target, but accepting that
                # alias would still make a protected store path appear to be an output target.
                for candidate in store.rglob("*"):
                    try:
                        if candidate.is_file() and os.path.samefile(output, candidate):
                            raise ValueError("output_aliases_snapshot_store")
                    except FileNotFoundError:
                        continue


def _atomic_write(output: Path, report: dict):
    parent = output.parent.resolve(strict=True)
    target = parent / output.name
    encoded = (json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    fd, name = tempfile.mkstemp(prefix=".temporal-report-", dir=parent)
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
    parser.add_argument("--input", required=True, metavar="REQUEST", help="UTF-8 JSON request (maximum 1 MiB)")
    parser.add_argument("--output", metavar="REPORT", help="atomically write the canonical report here; default is stdout")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    input_path = Path(args.input)
    try:
        if not input_path.is_file():
            raise ValueError("input_not_regular_file")
        request = _strict_json(input_path)
        output_path = Path(args.output) if args.output is not None else None
        if output_path is not None:
            _reject_protected_output(output_path, input_path, request)
        # Import only after request/path checks so help and malformed input do not require
        # the optional temporal binding implementation to be present.
        from .temporal_snapshot_binding import analyze_artifacts

        report = analyze_artifacts(request)
        encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False) + "\n"
        if output_path is None:
            sys.stdout.write(encoded)
        else:
            _atomic_write(output_path, report)
        return 0
    except (OSError, TypeError, ValueError, ImportError) as exc:
        print(f"temporal snapshot CLI: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
