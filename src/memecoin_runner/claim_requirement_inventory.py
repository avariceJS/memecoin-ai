"""Index claim requirements by their declared shared evidence pins.

This is a reference inventory over the native claim review. It does not
authenticate evidence, infer causal sufficiency, or recommend a decision.
"""

from __future__ import annotations

import argparse
import html
import json
import math
import sys
from collections import defaultdict
from typing import Any

from . import claim_review
from .claim_review_contract import canonical_sha256

_SCHEMA = "brain-claim-requirement-inventory.v1"


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic reference index and the complete native review."""
    review = claim_review.analyze(payload)
    packets = {packet["id"]: packet for packet in review["evidence"]}
    references: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    native_requirements: dict[tuple[str, str], dict[str, Any]] = {}
    referenced_packet_ids: set[str] = set()

    for claim in review["claims"]:
        for requirement in claim["requirements"]:
            identity = (requirement["evidence_id"], requirement["evidence_sha256"])
            references[identity].append({"claim_id": claim["id"], "requirement_id": requirement["id"]})
            referenced_packet_ids.add(requirement["evidence_id"])
            native_requirements[(claim["id"], requirement["id"])] = requirement

    identities: list[dict[str, Any]] = []
    conflicts_by_id: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for (evidence_id, expected_sha256), refs in sorted(references.items()):
        refs.sort(key=lambda item: (item["claim_id"], item["requirement_id"]))
        packet = packets.get(evidence_id)
        conflicts_by_id[evidence_id].append((expected_sha256, evidence_id))
        identities.append({
            "evidence_id": evidence_id,
            "declared_sha256": expected_sha256,
            "references": refs,
            "affected_claim_count": len({item["claim_id"] for item in refs}),
            "packet_present": packet is not None,
            "packet_declared_sha256": packet["sha256"] if packet is not None else None,
            "packet_computed_sha256": packet["computed_sha256"] if packet is not None else None,
            "packet_hash_verified": packet["hash_verified"] if packet is not None else None,
            "requirements": [
                {
                    "claim_id": ref["claim_id"],
                    "requirement_id": ref["requirement_id"],
                    "disposition": native_requirements[(ref["claim_id"], ref["requirement_id"])]["disposition"],
                    "reasons": list(native_requirements[(ref["claim_id"], ref["requirement_id"])]["reasons"]),
                }
                for ref in refs
            ],
        })

    conflicts = []
    for evidence_id in sorted(conflicts_by_id):
        hashes = sorted({sha for sha, _ in conflicts_by_id[evidence_id]})
        if len(hashes) > 1:
            conflicts.append({
                "evidence_id": evidence_id,
                "declared_sha256_values": hashes,
                "identities": [item for item in identities if item["evidence_id"] == evidence_id],
            })

    unused_packets = [
        {
            "evidence_id": packet["id"],
            "packet_declared_sha256": packet["sha256"],
            "packet_computed_sha256": packet["computed_sha256"],
            "packet_hash_verified": packet["hash_verified"],
        }
        for packet in review["evidence"]
        if packet["id"] not in referenced_packet_ids
    ]
    summary = {
        "claim_count": review["summary"]["claim_count"],
        "requirement_count": review["summary"]["requirement_count"],
        "evidence_count": review["summary"]["evidence_count"],
        "referenced_identity_count": len(identities),
        "affected_claim_count": len({ref["claim_id"] for refs in references.values() for ref in refs}),
        "unused_packet_count": len(unused_packets),
        "same_id_conflict_count": len(conflicts),
    }
    result = {
        "schema": _SCHEMA,
        "kind": "claim_requirement_inventory",
        "summary": summary,
        "evidence_identities": identities,
        "same_id_conflicts": conflicts,
        "unused_packets": unused_packets,
        "native_review": review,
        "limitations": [
            "Declared requirement references are grouped by exact evidence ID and declared SHA-256; this inventory does not establish support.",
            "Packet presence and declared/computed hashes describe supplied packet identity only and do not authenticate producer facts.",
            "Native dispositions and reasons are copied unchanged from claim_review.analyze; repeated references are not independent support.",
            "Affected-claim counts are unique claims within an identity; counts across identities can overlap.",
            "No evidence is removed, ranked, selected, or assessed for causal sufficiency or operational use.",
        ],
    }
    result["content_sha256"] = canonical_sha256(result)
    return result


def _escape_cell(value: Any) -> str:
    text = str(value)
    text = html.escape(text, quote=True).replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("\r\n", "<br>").replace("\n", "<br>").replace("\r", "<br>")


def render_markdown(result: dict[str, Any]) -> str:
    """Render a compact Markdown view with caller-controlled strings escaped."""
    summary = result["summary"]
    lines = [
        "# Claim requirement inventory",
        "",
        f"Claims: {summary['claim_count']} · Requirements: {summary['requirement_count']} · Supplied evidence packets: {summary['evidence_count']} · Referenced identities: {summary['referenced_identity_count']} · Affected claims: {summary['affected_claim_count']}",
        "",
        "| Evidence ID | Requirement declared SHA-256 | Packet present | Packet declared SHA-256 | Packet computed SHA-256 | Affected claims | Requirement references and native review |",
        "| --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for identity in result["evidence_identities"]:
        details = "; ".join(
            f"{ref['claim_id']}/{ref['requirement_id']}: {req['disposition']} [{', '.join(req['reasons'])}]"
            for ref, req in zip(identity["references"], identity["requirements"])
        )
        cells = (
            identity["evidence_id"], identity["declared_sha256"], identity["packet_present"],
            identity["packet_declared_sha256"] or "—", identity["packet_computed_sha256"] or "—",
            identity["affected_claim_count"], details,
        )
        lines.append("| " + " | ".join(_escape_cell(cell) for cell in cells) + " |")
    lines.extend(["", f"Unused supplied packets: {summary['unused_packet_count']} · Same-ID conflicting expected hashes: {summary['same_id_conflict_count']}", ""])
    for limitation in result["limitations"]:
        lines.append(f"- {_escape_cell(limitation)}")
    return "\n".join(lines) + "\n"


_HELP = """Usage: python -m memecoin_runner.claim_requirement_inventory [--format json|markdown]

Read one brain-claim-review-input.v1 JSON object from stdin and emit a
brain-claim-requirement-inventory.v1 reference inventory (JSON by default).
The complete native claim review is retained. Inventory references do not
authenticate evidence, establish support, or recommend operational decisions.
"""


def _reject_constant(value: str) -> None:
    raise ValueError("nonfinite_json_number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("nonfinite_json_number")
    return number


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate_json_key")
        obj[key] = value
    return obj


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--help", "-h", action="store_true")
    try:
        args = parser.parse_args(sys.argv[1:] if argv is None else argv)
        if args.help:
            sys.stdout.write(_HELP)
            return 0
        payload = json.load(sys.stdin, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_object)
        result = analyze(payload)
        if args.format == "markdown":
            sys.stdout.write(render_markdown(result))
        else:
            json.dump(result, sys.stdout, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            sys.stdout.write("\n")
        return 0
    except (ValueError, TypeError, json.JSONDecodeError, RecursionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
