"""Reusable explicit synthetic requests for the fixed offline adapters."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from memecoin_experience.availability_profile import analyze as availability_analyze
from memecoin_experience.expected_slot_coverage import analyze as coverage_analyze
from memecoin_experience.source_value_concordance import analyze as concordance_analyze


def independent_sha256(value: Any) -> str:
    """Hash canonical finite JSON independently of workbench helpers."""
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def sealed_cases() -> dict[str, dict[str, Any]]:
    """Return real producer reports with independently pinned inputs/reports."""
    hostile = "```\n# not a heading <script>alert('fixture')</script>\n```."
    payloads = {
        "availability_profile": {
            "decision_ns": 10,
            "rows": [
                {"id": "late", "stream": "ticks", "event_ns": 5, "available_ns": 12, "receipt_ns": 15},
                {"id": "missing", "stream": "ticks", "event_ns": 7, "available_ns": None, "receipt_ns": 8},
                {"id": "zero", "stream": "ticks", "event_ns": 10, "available_ns": 10, "receipt_ns": 10},
                {"id": "invalid-order", "stream": "other", "event_ns": 9, "available_ns": 8, "receipt_ns": 7},
                {"id": hostile, "stream": "odd\nstream", "event_ns": None, "available_ns": 0, "receipt_ns": 0},
            ],
        },
        "expected_slot_coverage": {
            "intervals": [
                {"id": "gap", "stream": "ticks", "start_ns": 0, "end_ns": 40, "slot_width_ns": 10},
                {"id": "empty-control", "stream": "quiet", "start_ns": 50, "end_ns": 55, "slot_width_ns": 10},
            ],
            "observations": [
                {"id": "on-time", "stream": "ticks", "event_ns": 0},
                {"id": "late-slot", "stream": "ticks", "event_ns": 25},
                {"id": "missing-time", "stream": "ticks", "event_ns": None},
                {"id": "outside", "stream": "ticks", "event_ns": 100},
                {"id": hostile, "stream": "unknown", "event_ns": 1},
            ],
        },
        "source_value_concordance": {
            "sources": ["alpha", "beta"],
            "absolute_tolerance": 0,
            "relative_tolerance": 0,
            "observations": [
                {"source": "alpha", "id": "shared", "values": {"price": 0, "size": None}},
                {"source": "beta", "id": "shared", "values": {"price": 0, "size": 2}},
                {"source": "alpha", "id": "alpha-only", "values": {"price": 3}},
                {"source": "beta", "id": hostile, "values": {"price": 4}},
            ],
        },
    }
    producers = {
        "availability_profile": availability_analyze,
        "expected_slot_coverage": coverage_analyze,
        "source_value_concordance": concordance_analyze,
    }
    cases: dict[str, dict[str, Any]] = {}
    for adapter, payload in payloads.items():
        report = producers[adapter](payload)
        cases[adapter] = {
            "payload": payload,
            "input_sha256": independent_sha256(payload),
            "report": report,
            "report_sha256": independent_sha256(report),
        }
    return cases


def sealed_request(adapter: str = "availability_profile", *, mandatory: bool = True) -> dict[str, Any]:
    """Construct one strict workbench request including a complete replay pin."""
    case = sealed_cases()[adapter]
    return {
        "schema": "brain-offline-workbench-request.v1",
        "inputs": [{"id": "synthetic", "payload": case["payload"], "input_sha256": case["input_sha256"]}],
        "stages": [{
            "id": adapter,
            "adapter": adapter,
            "input_id": "synthetic",
            "parameters": {},
            "mandatory": mandatory,
            "expected_report": case["report"],
        }],
    }
