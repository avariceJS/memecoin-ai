"""Public claim-review browsing and inert, relocation-safe citation replay.

Every operation requires the caller's explicit packet and full native report.
Persisted citations are data-only read positions; they do not authorize action
or authenticate producer declarations.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import claim_review_citation_inputs as citations
from .claim_review_navigation import browse as _browse, lookup as _lookup


def browse(packet: dict[str, Any], report: dict[str, Any], selector: dict[str, Any], *, limit: int = 50, cursor: dict[str, Any] | None = None) -> dict[str, Any]:
    """Browse validated exact native records in deterministic bounded pages."""
    return _browse(packet, report, selector, limit=limit, cursor=cursor)


def lookup(packet: dict[str, Any], report: dict[str, Any], claim_id: str, requirement_id: str) -> dict[str, Any]:
    """Resolve one exact claim/requirement pair, retaining unresolved identity."""
    return _lookup(packet, report, claim_id, requirement_id)


def make_citation(packet: dict[str, Any], report: dict[str, Any], selector: dict[str, Any], *, limit: int = 50, cursor: dict[str, Any] | None = None) -> dict[str, Any]:
    """Prepare a strict data-only citation bound to this complete packet/report."""
    return citations.prepare_citation(packet, report, selector, limit=limit, cursor=cursor)


def replay(citation: dict[str, Any], packet: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Validate citation against explicit relocated inputs, then serve its page."""
    saved = citations.validate_citation(citation)
    expected = citations.prepare_citation(packet, report, saved["selector"], limit=saved["limit"], cursor=saved["cursor"])
    if saved != expected:
        raise ValueError("citation: input or report identity mismatch")
    return _browse(packet, report, saved["selector"], limit=saved["limit"], cursor=saved["cursor"])


def _read_json(path: str) -> Any:
    raw = Path(path).read_bytes()
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError(f"{path}: JSON file exceeds 2 MiB")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=citations._unique_object,
                      parse_constant=citations._reject_constant, parse_float=citations._finite_float)


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offline claim-review navigation and data-only citation replay.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("browse", "lookup", "make-citation", "replay"):
        command = sub.add_parser(name, help=f"{name} using explicit packet/report JSON files")
        command.add_argument("--packet", required=True, help="path to sealed packet JSON")
        command.add_argument("--report", required=True, help="path to complete native report JSON")
        if name in ("browse", "make-citation"):
            command.add_argument("--selector", required=True, help="path to exact selector JSON")
            command.add_argument("--limit", type=int, default=50)
            command.add_argument("--cursor", help="optional path to cursor JSON")
        if name == "lookup":
            command.add_argument("--claim-id", required=True)
            command.add_argument("--requirement-id", required=True)
        if name == "replay":
            command.add_argument("--citation", required=True, help="path to persisted citation JSON")
    args = parser.parse_args(argv)
    try:
        packet, report = _read_json(args.packet), _read_json(args.report)
        if args.command == "lookup":
            result = lookup(packet, report, args.claim_id, args.requirement_id)
        elif args.command == "replay":
            result = replay(_read_json(args.citation), packet, report)
        else:
            selector = _read_json(args.selector)
            cursor = None if args.cursor is None else _read_json(args.cursor)
            if args.command == "browse":
                result = browse(packet, report, selector, limit=args.limit, cursor=cursor)
            else:
                result = make_citation(packet, report, selector, limit=args.limit, cursor=cursor)
        sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        return 0
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        sys.stderr.write(f"claim-review-citations: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(_main())
