from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import unittest

from memecoin_runner.evidence_comparability import analyze
from memecoin_runner.evidence_packet import canonical_json


H = "a" * 64


def declaration(*rows, complete=True, axes=None, counts=None):
    return {
        "axes": axes if axes is not None else {
            "population": {"id": "all", "definition_sha256": H},
            "window": {"start_ns": 0, "end_ns": 100},
            "targets": [{"id": "return", "definition_sha256": H, "horizon_ns": 10}],
            "representation": {"profile": "raw-v1", "schema_sha256": H, "mask_semantics": "observed-only"},
            "clock": {"unit": "ns", "basis": "event", "availability": "known"},
        },
        "roster_complete": complete,
        "rows": list(rows),
        "declared_counts": counts,
    }


def row(identity, *, cohort="c", target="return", at=10, status="observed"):
    return {"decision_id": identity, "cohort": cohort, "target": target,
            "decision_ns": at, "status": status}


def packet(packet_id, decl, *, input_text="{}", artifact_override=None, input_hash_override=None):
    input_hash = input_hash_override or hashlib.sha256(input_text.encode()).hexdigest()
    artifact = artifact_override
    if artifact is None:
        body = {"schema": "brain-evidence-packet.v1", "input_sha256": input_hash,
                "declaration": decl}
        artifact_text = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    else:
        artifact_text = artifact_override
    return {
        "packet_id": packet_id,
        "artifact": {"sha256": hashlib.sha256(artifact_text.encode()).hexdigest(), "json_text": artifact_text},
        "input": {"sha256": input_hash, "json_text": input_text},
        "declaration": decl,
    }


def request(left, right, *, cutoff=None):
    return {"schema": "brain-evidence-comparison-input.v1",
            "parameters": {"role": "offline_review", "cutoff_ns": cutoff},
            "left": left, "right": right}


class EvidenceComparabilityTests(unittest.TestCase):
    def test_verified_common_observed_is_comparable_and_preserves_full_seams(self):
        d = declaration(row("d1"), row("d2", status="censored"))
        result = analyze(request(packet("L", d), packet("R", d)))
        self.assertEqual(result["status"], "comparable_for_review")
        self.assertEqual(result["reasons"], [])
        self.assertEqual(result["support"]["summary"]["supplied_union_count"], 2)
        self.assertEqual(result["support"]["summary"]["common_observed_count"], 1)
        self.assertEqual(result["packets"]["left"]["bindings"]["axes_status"], "bound_to_verified_artifact")
        self.assertEqual(result["packets"]["left"]["declaration"], d)
        self.assertIn("rules", result["support"])

    def test_empty_disjoint_partial_and_incomplete_membership(self):
        empty = declaration()
        left = declaration(row("a"), row("b"))
        right = declaration(row("b"), row("c"))
        result = analyze(request(packet("L", left), packet("R", right)))
        summary = result["support"]["summary"]
        self.assertEqual((summary["supplied_union_count"], summary["common_count"],
                          summary["left_only_count"], summary["right_only_count"]), (3, 1, 1, 1))
        # A finite partial overlap can qualify when the shared observed support
        # exists and both declarations assert complete rosters.
        self.assertEqual(result["status"], "comparable_for_review")
        self.assertNotIn("no_common_observed_support", result["reasons"])
        incomplete = analyze(request(packet("L", declaration(row("a"), complete=False)),
                                    packet("R", empty)))
        # The supplied left identity is known left-only because the opposite
        # (empty) roster is complete; left incompleteness still blocks an
        # overall review qualification.
        self.assertEqual(incomplete["support"]["summary"]["left_only_count"], 1)
        self.assertEqual(incomplete["support"]["summary"]["unknown_count"], 0)
        self.assertIn("roster_incomplete_left", incomplete["reasons"])
        unknown_absence = analyze(request(packet("L", declaration(row("a"))),
                                          packet("R", declaration(complete=False))))
        self.assertEqual(unknown_absence["support"]["summary"]["unknown_count"], 1)
        self.assertEqual(unknown_absence["support"]["summary"]["left_only_count"], 0)
        self.assertIn("roster_incomplete_right", unknown_absence["reasons"])
        empty_result = analyze(request(packet("L", empty), packet("R", empty)))
        self.assertEqual(empty_result["support"]["summary"]["supplied_union_count"], 0)
        self.assertEqual(empty_result["status"], "unknown")

    def test_permutation_preserves_support_and_content_semantics(self):
        l1 = declaration(row("a"), row("b"))
        l2 = declaration(row("b"), row("a"))
        right = declaration(row("a"), row("b"))
        first = analyze(request(packet("L", l1), packet("R", right)))
        second = analyze(request(packet("L", l2), packet("R", right)))
        self.assertEqual(first["support"], second["support"])
        self.assertEqual(first["axes"], second["axes"])
        self.assertNotEqual(first["input_sha256"], second["input_sha256"])

    def test_multiple_cohorts_targets_statuses_and_declared_zero_scope(self):
        axes = declaration()["axes"]
        axes["targets"].append({"id": "volume", "definition_sha256": "b" * 64, "horizon_ns": 20})
        axes["targets"].reverse()
        rows = [row("a", cohort="x", target="return", status="missing"),
                row("b", cohort="y", target="volume", status="unknown")]
        zero = {"cohort": "z", "target": "return", "total": 0,
                "observed": 0, "censored": 0, "missing": 0, "unknown": 0}
        d = declaration(*rows, axes=axes, counts=[zero,
            {"cohort": "x", "target": "return", "total": 1, "observed": 0,
             "censored": 0, "missing": 1, "unknown": 0},
            {"cohort": "y", "target": "volume", "total": 1, "observed": 0,
             "censored": 0, "missing": 0, "unknown": 1}])
        result = analyze(request(packet("L", d), packet("R", d)))
        self.assertEqual([t["id"] for t in result["packets"]["left"]["declaration"]["axes"]["targets"]],
                         ["return", "volume"])
        scopes = {(x["cohort"], x["target"]): x for x in result["support"]["by_cohort_target"]}
        self.assertEqual(scopes[("z", "return")]["union_denominator"], 0)
        self.assertEqual(scopes[("x", "return")]["left"]["missing"], 1)
        self.assertEqual(scopes[("y", "volume")]["left"]["unknown"], 1)

    def test_all_explicit_states_and_common_status_pairs_are_preserved(self):
        states = ("observed", "censored", "missing", "unknown")
        d = declaration(*(row(f"d-{state}", status=state) for state in states))
        result = analyze(request(packet("L", d), packet("R", d)))
        entry = result["support"]["by_cohort_target"][0]
        self.assertEqual(entry["union_denominator"], 4)
        self.assertEqual(entry["common_status_pairs"]["observed|observed"], 1)
        self.assertEqual(entry["common_status_pairs"]["censored|censored"], 1)
        self.assertEqual(entry["common_status_pairs"]["missing|missing"], 1)
        self.assertEqual(entry["common_status_pairs"]["unknown|unknown"], 1)
        self.assertEqual(result["status"], "comparable_for_review")

    def test_every_known_axis_mismatch_is_reported(self):
        left_axes = declaration()["axes"]
        right_axes = copy.deepcopy(left_axes)
        right_axes["population"]["definition_sha256"] = "b" * 64
        right_axes["window"]["end_ns"] = 99
        right_axes["targets"][0]["horizon_ns"] = 11
        right_axes["representation"]["profile"] = "other"
        right_axes["representation"]["schema_sha256"] = "b" * 64
        right_axes["representation"]["mask_semantics"] = "different-mask"
        right_axes["clock"]["basis"] = "decision"
        l = declaration(row("d"), axes=left_axes)
        r = declaration(row("d"), axes=right_axes)
        result = analyze(request(packet("L", l), packet("R", r)))
        self.assertEqual(result["status"], "incompatible")
        self.assertEqual(result["reasons"], ["clock_mismatch", "population_mismatch",
                         "representation_mismatch", "targets_mismatch", "window_mismatch"])

    def test_null_axes_are_unknown_and_not_mismatches(self):
        left_axes = declaration()["axes"]
        right_axes = copy.deepcopy(left_axes)
        left_axes["population"] = None
        right_axes["window"] = None
        result = analyze(request(packet("L", declaration(row("d"), axes=left_axes)),
                                 packet("R", declaration(row("d"), axes=right_axes))))
        self.assertEqual(result["status"], "unknown")
        self.assertIn("population_unknown", result["reasons"])
        self.assertIn("window_unknown", result["reasons"])

    def test_identity_cohort_or_clock_mismatch_is_incompatible(self):
        left = declaration(row("d", cohort="left", at=10))
        right = declaration(row("d", cohort="right", at=11))
        result = analyze(request(packet("L", left), packet("R", right)))
        self.assertEqual(result["status"], "incompatible")
        self.assertIn("identity_mismatch", result["reasons"])
        self.assertEqual(result["support"]["summary"]["common_observed_count"], 0)
        self.assertEqual(result["support"]["identity_mismatches"][0]["left_cohort"], "left")

    def test_asserted_artifact_and_input_pins_never_claim_comparable(self):
        d = declaration(row("d"))
        p = packet("L", d)
        p["artifact"]["json_text"] = None
        q = packet("R", d)
        q["input"]["json_text"] = None
        result = analyze(request(p, q))
        self.assertEqual(result["status"], "unknown")
        self.assertIn("artifact_asserted_left", result["reasons"])
        self.assertIn("input_asserted_right", result["reasons"])

    def test_cutoff_and_type_validation_prevent_bool_integer_coercion(self):
        d = declaration(row("d", at=5))
        self.assertEqual(analyze(request(packet("L", d), packet("R", d), cutoff=5))["status"],
                         "comparable_for_review")
        with self.assertRaisesRegex(ValueError, "evidence_packet_row_after_cutoff"):
            analyze(request(packet("L", declaration(row("d", at=6))), packet("R", d), cutoff=5))
        with self.assertRaisesRegex(ValueError, "evidence_comparability_cutoff_ns"):
            analyze(request(packet("L", d), packet("R", d), cutoff=True))

    def test_duplicate_identity_and_contradictory_counts_rejected(self):
        duplicate = declaration(row("d"), row("d"))
        with self.assertRaisesRegex(ValueError, "evidence_packet_duplicate_identity"):
            analyze(request(packet("L", duplicate), packet("R", declaration())))
        contradictory = declaration(row("d"), counts=[{"cohort": "c", "target": "return",
            "total": 2, "observed": 2, "censored": 0, "missing": 0, "unknown": 0}])
        with self.assertRaisesRegex(ValueError, "evidence_packet_count_mismatch"):
            analyze(request(packet("L", contradictory), packet("R", declaration())))

    def test_altered_byte_pins_and_artifact_body_bindings_rejected(self):
        d = declaration(row("d"))
        p = packet("L", d)
        p["artifact"]["json_text"] += " "
        with self.assertRaisesRegex(ValueError, "evidence_packet_artifact_hash_mismatch"):
            analyze(request(p, packet("R", d)))
        wrong = {"schema": "brain-evidence-packet.v1", "input_sha256": H,
                 "declaration": d}
        p = packet("L", d, artifact_override=json.dumps(wrong))
        with self.assertRaisesRegex(ValueError, "evidence_packet_artifact_input_binding"):
            analyze(request(p, packet("R", d)))
        p = packet("L", d)
        p["input"]["json_text"] = "{ }"
        with self.assertRaisesRegex(ValueError, "evidence_packet_input_hash_mismatch"):
            analyze(request(p, packet("R", d)))

    def test_cli_rejects_duplicate_keys_and_emits_stable_success_json(self):
        env = dict(os.environ, PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
        command = [sys.executable, "-m", "memecoin_runner.evidence_comparability"]
        duplicate = subprocess.run(command, input='{"schema":"x","schema":"y"}', text=True,
                                   capture_output=True, env=env)
        self.assertEqual(duplicate.returncode, 2)
        self.assertEqual(json.loads(duplicate.stdout)["error"], "evidence_comparability_duplicate_key")
        d = declaration(row("d"))
        payload = request(packet("L", d), packet("R", d))
        successful = subprocess.run(command, input=json.dumps(payload), text=True, capture_output=True, env=env)
        self.assertEqual(successful.returncode, 0, successful.stderr)
        output = json.loads(successful.stdout)
        self.assertEqual(output["status"], "comparable_for_review")
        self.assertEqual(successful.stdout, canonical_json(output).decode() + "\n")

    def test_input_nonmutation_and_repeatable_result_hashes(self):
        payload = request(packet("L", declaration(row("d"))), packet("R", declaration(row("d"))))
        original = copy.deepcopy(payload)
        first = analyze(payload)
        second = analyze(payload)
        self.assertEqual(payload, original)
        self.assertEqual(first, second)
        content = dict(first)
        expected = content.pop("content_sha256")
        self.assertEqual(expected, hashlib.sha256(canonical_json(content)).hexdigest())
        self.assertEqual(first["input_sha256"], hashlib.sha256(canonical_json(original)).hexdigest())


if __name__ == "__main__":
    unittest.main()
