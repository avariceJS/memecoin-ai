"""Focused synthetic tests for strict evidence packet validation."""

import copy
import hashlib
import json
import unittest

from memecoin_runner.evidence_packet import (
    canonical_json,
    validate_declaration,
    validate_packet,
)


H = "a" * 64
J = "b" * 64


def declaration():
    return {
        "axes": {
            "population": {"id": "café", "definition_sha256": H},
            "window": {"start_ns": 10, "end_ns": 30},
            "targets": [
                {"id": "z", "definition_sha256": J, "horizon_ns": 4},
                {"id": "a", "definition_sha256": H, "horizon_ns": 2},
            ],
            "representation": {"profile": "p", "schema_sha256": J, "mask_semantics": "explicit"},
            "clock": {"unit": "ns", "basis": "decision", "availability": "known"},
        },
        "roster_complete": True,
        "rows": [
            {"decision_id": "δ2", "cohort": "β", "target": "z", "decision_ns": 21, "status": "missing"},
            {"decision_id": "δ1", "cohort": "α", "target": "a", "decision_ns": 11, "status": "observed"},
        ],
        "declared_counts": [
            {"cohort": "α", "target": "a", "total": 1, "observed": 1, "censored": 0, "missing": 0, "unknown": 0},
            {"cohort": "β", "target": "z", "total": 1, "observed": 0, "censored": 0, "missing": 1, "unknown": 0},
            {"cohort": "empty", "target": "a", "total": 0, "observed": 0, "censored": 0, "missing": 0, "unknown": 0},
        ],
    }


def packet_with_texts(artifact_text, input_text):
    d = declaration()
    return {
        "packet_id": "packet-1",
        "artifact": {"sha256": hashlib.sha256(artifact_text.encode("utf-8")).hexdigest(), "json_text": artifact_text},
        "input": {"sha256": hashlib.sha256(input_text.encode("utf-8")).hexdigest(), "json_text": input_text},
        "declaration": d,
    }


class EvidencePacketTests(unittest.TestCase):
    def test_canonical_json_is_sorted_compact_utf8_and_rejects_non_json(self):
        self.assertEqual(canonical_json({"β": "café", "a": [1, True]}), '{"a":[1,true],"β":"café"}'.encode())
        for bad in (float("nan"), {1: "bad"}, {"x": object()}):
            with self.subTest(bad=type(bad).__name__), self.assertRaisesRegex(ValueError, "evidence_packet_"):
                canonical_json(bad)

    def test_declaration_is_detached_normalized_and_nonmutating(self):
        source = declaration()
        before = copy.deepcopy(source)
        normalized = validate_declaration(source, cutoff_ns=25)
        self.assertEqual(source, before)
        self.assertEqual(["a", "z"], [item["id"] for item in normalized["axes"]["targets"]])
        self.assertEqual(["δ1", "δ2"], [row["decision_id"] for row in normalized["rows"]])
        normalized["rows"].clear()
        self.assertEqual(source, before)

    def test_exact_raw_utf8_hashes_and_body_binding(self):
        d = declaration()
        # Whitespace and Unicode are part of the artifact pin; the independent digest below
        # confirms that canonicalization is not used when checking caller supplied bytes.
        input_text = '{ "note" : "café  β", "values": [1, 2] }\n'
        input_digest = hashlib.sha256(input_text.encode("utf-8")).hexdigest()
        artifact = json.dumps({"schema": "brain-evidence-packet.v1", "input_sha256": input_digest,
                               "declaration": d}, ensure_ascii=False, indent=2) + "\n"
        packet = packet_with_texts(artifact, input_text)
        self.assertEqual(packet["artifact"]["sha256"], hashlib.sha256(artifact.encode("utf-8")).hexdigest())
        result = validate_packet(packet)
        self.assertEqual("verified_bytes", result["bindings"]["artifact_status"])
        self.assertEqual("verified_bytes", result["bindings"]["input_status"])
        self.assertEqual("bound_to_verified_artifact", result["bindings"]["axes_status"])
        self.assertEqual("declared", result["bindings"]["facts_status"])

    def test_asserted_hashes_never_become_verified(self):
        d = declaration()
        digest = "c" * 64
        result = validate_packet({"packet_id": "p", "declaration": d,
                                  "artifact": {"sha256": digest, "json_text": None},
                                  "input": {"sha256": H, "json_text": None}})
        self.assertEqual("asserted", result["bindings"]["artifact_status"])
        self.assertEqual("asserted", result["bindings"]["input_status"])
        self.assertEqual("asserted", result["bindings"]["axes_status"])
        self.assertEqual("c" * 64, result["bindings"]["artifact_sha256"])

    def test_altered_or_missing_byte_pins_rejected(self):
        artifact = '{"schema":"brain-evidence-packet.v1","input_sha256":"' + J + '","declaration":' + json.dumps(declaration(), ensure_ascii=False) + '}'
        packet = packet_with_texts(artifact, "{}")
        packet["artifact"]["sha256"] = H
        with self.assertRaisesRegex(ValueError, "artifact_hash_mismatch"):
            validate_packet(packet)
        packet = packet_with_texts(artifact, "{}")
        del packet["input"]["sha256"]
        with self.assertRaisesRegex(ValueError, "input_binding_keys"):
            validate_packet(packet)
        packet = packet_with_texts(artifact, "{}")
        packet["input"]["sha256"] = "not-a-sha256"
        with self.assertRaisesRegex(ValueError, "input_sha256_hash"):
            validate_packet(packet)

    def test_duplicate_nested_keys_and_nonfinite_json_rejected(self):
        for text in ('{"outer":{"x":1,"x":2}}', '{"x":[NaN]}'):
            artifact = text
            packet = {"packet_id": "p", "declaration": declaration(),
                      "artifact": {"sha256": hashlib.sha256(text.encode()).hexdigest(), "json_text": text},
                      "input": {"sha256": H, "json_text": None}}
            reason = "duplicate_key" if "x\":1" in text else "nonfinite_json"
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, reason):
                validate_packet(packet)

    def test_verified_input_rejects_nested_exponent_overflow_without_mutation(self):
        for text in ('{"value":1e999}', '{"values":[-1e999]}'):
            packet = packet_with_texts('{"schema":"brain-evidence-packet.v1",'
                                      '"input_sha256":"' + hashlib.sha256(text.encode()).hexdigest() + '",'
                                      '"declaration":' + json.dumps(declaration(), ensure_ascii=False) + '}', text)
            before = copy.deepcopy(packet)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "nonfinite_json"):
                validate_packet(packet)
            self.assertEqual(before, packet)

    def test_verified_artifact_rejects_nested_exponent_overflow(self):
        for text in ('{"value":1e999}', '{"values":[-1e999]}'):
            packet = packet_with_texts(text, "null")
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "nonfinite_json"):
                validate_packet(packet)

    def test_supplied_artifact_must_be_object_but_omitted_bytes_remain_asserted(self):
        null_digest = "74234e98afe7498fb5daf1f36ac2d78acc339464f950703b8c019892f982b90b"
        for text in ("null", "[]", '"scalar"', "17"):
            packet = {"packet_id": "p", "declaration": declaration(),
                      "artifact": {"sha256": hashlib.sha256(text.encode()).hexdigest(), "json_text": text},
                      "input": {"sha256": H, "json_text": None}}
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "artifact_body_keys"):
                validate_packet(packet)
        self.assertEqual(null_digest, hashlib.sha256(b"null").hexdigest())
        omitted = {"packet_id": "p", "declaration": declaration(),
                   "artifact": {"sha256": null_digest, "json_text": None},
                   "input": {"sha256": H, "json_text": None}}
        self.assertEqual("asserted", validate_packet(omitted)["bindings"]["artifact_status"])

    def test_input_accepts_finite_json_values_including_null_with_exact_byte_hash(self):
        for text in ("null", "7", '"word"', "[1,{\"ok\":true}]"):
            packet = {"packet_id": "p", "declaration": declaration(),
                      "artifact": {"sha256": H, "json_text": None},
                      "input": {"sha256": hashlib.sha256(text.encode()).hexdigest(), "json_text": text}}
            before = copy.deepcopy(packet)
            result = validate_packet(packet)
            self.assertEqual("verified_bytes", result["bindings"]["input_status"])
            self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), result["bindings"]["input_sha256"])
            self.assertEqual(before, packet)

    def test_artifact_body_must_match_input_and_declaration_with_types(self):
        d = declaration()
        input_text = "{}"
        input_digest = hashlib.sha256(input_text.encode()).hexdigest()
        artifact_doc = {"schema": "brain-evidence-packet.v1", "input_sha256": input_digest, "declaration": d}
        text = json.dumps(artifact_doc, ensure_ascii=False)
        packet = packet_with_texts(text, input_text)
        packet["declaration"]["rows"][0]["decision_ns"] = 12
        with self.assertRaisesRegex(ValueError, "artifact_declaration_binding"):
            validate_packet(packet)
        artifact_doc["input_sha256"] = H
        text = json.dumps(artifact_doc, ensure_ascii=False)
        packet = packet_with_texts(text, input_text)
        with self.assertRaisesRegex(ValueError, "artifact_input_binding"):
            validate_packet(packet)

    def test_rejects_bool_as_integer_and_wrong_or_missing_counts(self):
        d = declaration()
        d["rows"][0]["decision_ns"] = True
        with self.assertRaisesRegex(ValueError, "decision_ns"):
            validate_declaration(d)
        d = declaration()
        d["declared_counts"].pop(0)
        with self.assertRaisesRegex(ValueError, "count_scope_missing"):
            validate_declaration(d)
        d = declaration()
        d["declared_counts"][0]["observed"] = True
        with self.assertRaisesRegex(ValueError, "count_integer"):
            validate_declaration(d)
        d = declaration()
        d["declared_counts"][0]["total"] = 2
        with self.assertRaisesRegex(ValueError, "count_conservation"):
            validate_declaration(d)

    def test_target_and_scope_rules_and_zero_scopes(self):
        d = declaration()
        d["axes"]["targets"] = []
        with self.assertRaisesRegex(ValueError, "rows_without_targets"):
            validate_declaration(d)
        d = declaration()
        d["rows"] = []
        d["declared_counts"] = [{"cohort": "empty", "target": "z", "total": 0,
                                 "observed": 0, "censored": 0, "missing": 0, "unknown": 0}]
        self.assertEqual(d["declared_counts"], validate_declaration(d)["declared_counts"])
        d["declared_counts"][0]["target"] = "undeclared"
        with self.assertRaisesRegex(ValueError, "count_undeclared_target"):
            validate_declaration(d)

    def test_window_cutoff_duplicate_identity_and_unknown_keys(self):
        d = declaration()
        d["rows"][0]["decision_ns"] = 30
        with self.assertRaisesRegex(ValueError, "row_outside_window"):
            validate_declaration(d)
        d = declaration()
        with self.assertRaisesRegex(ValueError, "row_after_cutoff"):
            validate_declaration(d, cutoff_ns=20)
        d = declaration()
        d["rows"].append(copy.deepcopy(d["rows"][0]))
        with self.assertRaisesRegex(ValueError, "duplicate_identity"):
            validate_declaration(d)
        d = declaration()
        d["extra"] = 1
        with self.assertRaisesRegex(ValueError, "declaration_keys"):
            validate_declaration(d)


if __name__ == "__main__":
    unittest.main()
