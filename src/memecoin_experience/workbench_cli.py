"""Run a bounded offline workbench request from stdin.

Example (synthetic payload only)::

    from hashlib import sha256
    from memecoin_experience.research_dossier_rendering import dumps_json
    payload = {"decision_ns": 0, "rows": []}
    request = {"schema": "brain-offline-workbench-request.v1",
               "inputs": [{"id": "observations", "payload": payload,
                           "input_sha256": sha256(dumps_json(payload).encode()).hexdigest()}],
               "stages": [{"id": "availability", "adapter": "availability_profile",
                           "input_id": "observations", "parameters": {}, "mandatory": True}]}

Pipe ``dumps_json(request)`` to this command. Input SHA-256 checks canonical
input integrity; a computed stage means its local producer ran, while verified
replay means the complete report matched ``expected_report``. Neither proves
declared observation truth or scientific support. Request bytes are limited
to 1 MiB and output to 2 MiB.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Sequence

from .research_dossier_rendering import dumps_json, parse_integer
from .workbench_rendering import _shape, render_markdown


_MAX_REQUEST = 1024 * 1024
_MAX_OUTPUT = 2 * 1024 * 1024


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("workbench_duplicate_json_key")
        value[key] = item
    return value


def _constant(_value):
    raise ValueError("workbench_nonfinite_json")


def _float(token):
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("workbench_nonfinite_json")
    return value


def _bound_request(value):
    stack = [(value, 0)]
    count = 0
    while stack:
        current, depth = stack.pop()
        count += 1
        if count > 100_000 or depth > 32:
            raise ValueError("workbench_request_limit")
        if isinstance(current, dict):
            for key, child in current.items():
                if not isinstance(key, str):
                    raise ValueError("workbench_request_shape")
                stack.append((child, depth + 1))
        elif isinstance(current, list):
            stack.extend((child, depth + 1) for child in current)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m memecoin_experience.workbench_cli",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--markdown", action="store_true", help="render readable Markdown instead of canonical JSON")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Read one bounded JSON request and print only a complete successful result."""
    args = _parser().parse_args(argv)
    try:
        raw = sys.stdin.buffer.read(_MAX_REQUEST + 1)
        if len(raw) > _MAX_REQUEST:
            raise ValueError("workbench_request_limit")
        request = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_constant, parse_int=parse_integer, parse_float=_float,
        )
        _bound_request(request)
        # The import is intentionally delayed: help and renderer-only installs
        # remain usable while the sibling core module is being integrated.
        from .offline_workbench import analyze

        bundle = _shape(analyze(request))
        if args.markdown:
            output = render_markdown(bundle)
        else:
            output = dumps_json(bundle) + "\n"
        encoded = output.encode("utf-8")
        if len(encoded) > _MAX_OUTPUT:
            raise ValueError("workbench_output_limit")
    except (ValueError, UnicodeDecodeError, RecursionError, OverflowError) as exc:
        reason = str(exc)
        if not reason.startswith("workbench_"):
            reason = "workbench_invalid_request"
        sys.stderr.write(reason + "\n")
        return 2
    except OSError:
        sys.stderr.write("workbench_input_error\n")
        return 2
    except Exception:
        # Never expose incidental producer exceptions or emit a partial result.
        sys.stderr.write("workbench_analysis_failed\n")
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
