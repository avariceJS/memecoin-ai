"""Facade, safe Markdown explanation, and stdin CLI for named comparisons.

Comparison semantics belong to :mod:`claim_requirement_comparison_core`; this
module only forwards the API and presents its deterministic result.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
from typing import Any


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Forward to the domain core without introducing comparison semantics."""
    from .claim_requirement_comparison_core import analyze as core_analyze

    return core_analyze(payload)


def _text(value: Any) -> str:
    """Escape arbitrary caller text so it cannot add Markdown structure."""
    return (html.escape(str(value), quote=True).replace("|", "&#124;")
            .replace("`", "&#96;").replace("\\", "&#92;").replace("\n", " "))


def _fence(value: str) -> str:
    run = longest = 0
    for char in value:
        if char == "`":
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    return "`" * max(3, longest + 1)


def _json_block(value: Any) -> str:
    rendered = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    fence = _fence(rendered)
    return f"{fence}json\n{rendered}\n{fence}"


def render_markdown(result: dict[str, Any]) -> str:
    """Render a stable explanation while retaining complete JSON detail."""
    if type(result) is not dict:
        raise ValueError("result: expected object")
    names = result.get("requirement_sets", [])
    left_name = names[0].get("id", "left") if len(names) > 0 and type(names[0]) is dict else "left"
    right_name = names[1].get("id", "right") if len(names) > 1 and type(names[1]) is dict else "right"
    summary = result.get("summary", {})
    denominator = (
        summary.get("claim_denominator", summary.get("claim_count", len(result.get("transitions", []))))
        if type(summary) is dict else "unknown"
    )
    lines = [
        "# Named requirement comparison",
        "",
        f"Compared **{_text(left_name)}** with **{_text(right_name)}** over **{_text(denominator)}** shared claims.",
        "",
        "This is a descriptive comparison of the supplied requirement sets. It does not select a policy or recommend an operational action.",
        "",
        "## Claim changes",
        "",
        "| Claim | Left | Right | Changed |",
        "| --- | --- | --- | --- |",
    ]
    transitions = result.get("transitions", [])
    if type(transitions) is not list or not transitions:
        lines.append("| (none) | — | — | — |")
    else:
        for item in transitions:
            if type(item) is not dict:
                continue
            lines.append(
                f"| {_text(item.get('claim_id', ''))} | {_text(item.get('left_disposition', 'unknown'))} | "
                f"{_text(item.get('right_disposition', 'unknown'))} | {_text(item.get('changed', 'unknown'))} |"
            )
            reasons = item.get("left_reasons", [])
            right_reasons = item.get("right_reasons", [])
            if reasons or right_reasons:
                lines.append(f"| ↳ reasons | {_text(', '.join(map(str, reasons)))} | {_text(', '.join(map(str, right_reasons)))} | — |")
            for req in item.get("requirement_transitions", []):
                if type(req) is not dict:
                    continue
                rid = _text(req.get("requirement_id", req.get("id", "")))
                lstate = "present" if req.get("present_left") else "absent"
                rstate = "present" if req.get("present_right") else "absent"
                left_result, right_result = req.get("left"), req.get("right")
                if type(left_result) is dict:
                    lstate += ": " + str(left_result.get("disposition", "unknown"))
                if type(right_result) is dict:
                    rstate += ": " + str(right_result.get("disposition", "unknown"))
                lines.append(f"| ↳ requirement {rid} | {_text(lstate)} | {_text(rstate)} | {_text(req.get('definition_changed', 'unknown'))} |")
                added = req.get("reasons_added", [])
                removed = req.get("reasons_removed", [])
                if added or removed:
                    lines.append(f"| ↳ reason changes | added: {_text(', '.join(map(str, added)))} | removed: {_text(', '.join(map(str, removed)))} | — |")
    lines.extend(["", "## Native result detail", "", _json_block(result)])
    return "\n".join(lines) + "\n"


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite_json_number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite_json_number")
    return number


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for key, value in pairs:
        if key in output:
            raise ValueError("duplicate_json_key")
        output[key] = value
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare two named claim requirement sets from stdin JSON.")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(argv)
    try:
        payload = json.load(sys.stdin, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_object)
        result = analyze(payload)
        output = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n" if args.format == "json" else render_markdown(result)
    except (ValueError, json.JSONDecodeError, RecursionError) as exc:
        message = str(exc) or "invalid input"
        sys.stderr.write(f"claim requirement comparison: {message}\n")
        return 2
    sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
