"""Independent boundary challenges for evidence comparability.

These tests are intentionally kept separate from producer-owned tests. A
failing assertion is retained as a concrete correction requirement.
"""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from memecoin_runner.evidence_comparability import analyze


H = "a" * 64


def _declaration():
    return {
        "axes": {
            "population": {"id": "p", "definition_sha256": H},
            "window": {"start_ns": 0, "end_ns": 100},
            "targets": [{"id": "t", "definition_sha256": H, "horizon_ns": 1}],
            "representation": {"profile": "p", "schema_sha256": H, "mask_semantics": "m"},
            "clock": {"unit": "ns", "basis": "event", "availability": "known"},
        },
        "roster_complete": True,
        "rows": [{"decision_id": "x", "cohort": "c", "target": "t",
                  "decision_ns": 1, "status": "observed"}],
        "declared_counts": None,
    }


def _packet(packet_id, input_text, artifact_declaration=None):
    declaration = _declaration()
    input_sha256 = hashlib.sha256(input_text.encode("utf-8")).hexdigest()
    artifact_text = json.dumps(
        {"schema": "brain-evidence-packet.v1", "input_sha256": input_sha256,
         "declaration": artifact_declaration or declaration}, separators=(",", ":"),
    )
    return {
        "packet_id": packet_id,
        "artifact": {"sha256": hashlib.sha256(artifact_text.encode("utf-8")).hexdigest(),
                     "json_text": artifact_text},
        "input": {"sha256": input_sha256, "json_text": input_text},
        "declaration": declaration,
    }


class EvidenceComparabilityChallengeTests(unittest.TestCase):
    def test_corrected_boundaries_through_api(self):
        for text in ('{"nested":{"value":1e999}}', '{"values":[-1e999]}'):
            payload = {
                "schema": "brain-evidence-comparison-input.v1",
                "parameters": {"role": "offline_review", "cutoff_ns": None},
                "left": _packet("left", text),
                "right": _packet("right", "null"),
            }
            with self.subTest(input_text=text), self.assertRaisesRegex(
                ValueError, "evidence_packet_nonfinite_json"
            ):
                analyze(payload)

        for text in ("null", "[]", '"scalar"', "17"):
            packet = _packet("left", "{}")
            artifact_text = text
            packet["artifact"] = {
                "sha256": hashlib.sha256(artifact_text.encode()).hexdigest(),
                "json_text": artifact_text,
            }
            payload = {
                "schema": "brain-evidence-comparison-input.v1",
                "parameters": {"role": "offline_review", "cutoff_ns": None},
                "left": packet,
                "right": _packet("right", "{}"),
            }
            with self.subTest(artifact_text=text), self.assertRaisesRegex(
                ValueError, "evidence_packet_artifact_body_keys"
            ):
                analyze(payload)

        # Finite arbitrary JSON remains valid input, including null and all
        # ordinary JSON root types; only supplied artifact documents require objects.
        for text in ("null", "7", '"word"', "[1,{\"ok\":true}]", '{"v":1.25}'):
            with self.subTest(valid_input=text):
                result = analyze({
                    "schema": "brain-evidence-comparison-input.v1",
                    "parameters": {"role": "offline_review", "cutoff_ns": None},
                    "left": _packet("left", text),
                    "right": _packet("right", "{}"),
                })
                self.assertIn(result["status"], {"comparable_for_review", "unknown"})

    def test_corrected_boundaries_through_actual_module_cli(self):
        valid = {
            "schema": "brain-evidence-comparison-input.v1",
            "parameters": {"role": "offline_review", "cutoff_ns": None},
            "left": _packet("left", "null"),
            "right": _packet("right", "{\"finite\":[1,-2.5]}") ,
        }
        env = dict(os.environ)
        source_root = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = source_root + os.pathsep + env.get("PYTHONPATH", "")

        good = subprocess.run(
            [sys.executable, "-m", "memecoin_runner.evidence_comparability"],
            input=json.dumps(valid), text=True, capture_output=True, env=env, check=False,
        )
        self.assertEqual(0, good.returncode, good.stdout + good.stderr)
        self.assertEqual("comparable_for_review", json.loads(good.stdout)["status"])

        invalid = json.loads(json.dumps(valid))
        invalid["left"]["input"]["json_text"] = '{"x":-1e999}'
        invalid["left"]["input"]["sha256"] = hashlib.sha256(
            invalid["left"]["input"]["json_text"].encode()
        ).hexdigest()
        bad = subprocess.run(
            [sys.executable, "-m", "memecoin_runner.evidence_comparability"],
            input=json.dumps(invalid), text=True, capture_output=True, env=env, check=False,
        )
        self.assertEqual(2, bad.returncode, bad.stdout + bad.stderr)
        self.assertEqual("evidence_packet_nonfinite_json", json.loads(bad.stdout)["error"])

    def test_artifact_binding_distinguishes_boolean_from_integer(self):
        artifact_declaration = _declaration()
        artifact_declaration["rows"][0]["decision_ns"] = True
        packet = _packet("left", "{}", artifact_declaration)
        packet["declaration"]["rows"][0]["decision_ns"] = 1
        payload = {
            "schema": "brain-evidence-comparison-input.v1",
            "parameters": {"role": "offline_review", "cutoff_ns": None},
            "left": packet,
            "right": _packet("right", "{}"),
        }

        with self.assertRaisesRegex(ValueError, "evidence_packet_artifact_declaration_binding"):
            analyze(payload)

    def test_verified_input_rejects_numeric_overflow_to_nonfinite_float(self):
        # json.loads converts this valid JSON numeric token to float('inf').
        # Input JSON must be finite, so a matching byte pin must not qualify it.
        payload = {
            "schema": "brain-evidence-comparison-input.v1",
            "parameters": {"role": "offline_review", "cutoff_ns": None},
            "left": _packet("left", '{"value":1e999}'),
            "right": _packet("right", "{}"),
        }

        with self.assertRaisesRegex(ValueError, "evidence_packet_nonfinite_json"):
            analyze(payload)


if __name__ == "__main__":
    unittest.main()
