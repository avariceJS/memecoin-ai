import copy
import hashlib
import json
import math
import unittest

from memecoin_runner.claim_review_contract import canonical_sha256, prepare


def packet(content=None, *, packet_id="ev-1", digest=None):
    content = content if content is not None else {
        "schema": "sample.v1",
        "kind": "sample",
        "parameters": {"as_of_ns": 90, "mode": "offline"},
        "input_pins": [{"id": "source", "sha256": "a" * 64}],
        "assertions": [{
            "key": "has-result", "status": "supported",
            "verification": "declared",
        }],
        "support": {"numerator": 3, "denominator": 5},
        "limitations": ["synthetic fixture"],
        "native": {"detail": ["preserved"]},
    }
    return {"id": packet_id, "sha256": digest or canonical_sha256(content), "content": content}


def requirement(**changes):
    result = {
        "id": "req-1",
        "evidence_id": "ev-1",
        "evidence_sha256": "b" * 64,
        "evidence_schema": "sample.v1",
        "evidence_kind": "sample",
        "assertion": "has-result",
        "expected_parameters": {"mode": "offline"},
        "required_input_pins": [{"id": "source", "sha256": "a" * 64}],
        "max_age_ns": 20,
    }
    result.update(changes)
    return result


def payload(*, evidence=None, claims=None):
    return {
        "schema": "brain-claim-review-input.v1",
        "parameters": {"role": "review", "profile": "sample", "cutoff_ns": 100},
        "evidence": [packet()] if evidence is None else evidence,
        "claims": [{
            "id": "claim-1", "subject": "asset", "predicate": "has-property",
            "value": True, "requirements": [requirement()],
        }] if claims is None else claims,
    }


class ClaimReviewContractTests(unittest.TestCase):
    def assert_invalid(self, value, message):
        with self.assertRaisesRegex(ValueError, message):
            prepare(value)

    def test_canonical_hash_matches_contract_encoding_and_unicode(self):
        value = {"z": [1, "☃"], "a": {"é": True}}
        expected = hashlib.sha256(json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")).hexdigest()
        self.assertEqual(canonical_sha256(value), expected)
        self.assertEqual(canonical_sha256({"a": 1, "b": 2}), canonical_sha256({"b": 2, "a": 1}))

    def test_empty_and_partial_contracts_are_valid(self):
        self.assertEqual(prepare(payload(evidence=[], claims=[])), payload(evidence=[], claims=[]))
        partial = payload(claims=[{
            "id": "c", "subject": "s", "predicate": "p", "value": None,
            "requirements": [],
        }])
        self.assertEqual(prepare(partial), partial)

    def test_returns_detached_copy_and_does_not_mutate_input(self):
        original = payload()
        before = copy.deepcopy(original)
        detached = prepare(original)
        self.assertEqual(original, before)
        self.assertEqual(detached, original)
        detached["evidence"][0]["content"]["native"]["detail"].append("changed")
        self.assertEqual(original, before)

    def test_well_shaped_digest_mismatch_and_missing_reference_remain_analyzable(self):
        value = payload(evidence=[packet(digest="c" * 64)])
        value["claims"][0]["requirements"][0]["evidence_id"] = "absent"
        value["claims"][0]["requirements"][0]["evidence_sha256"] = "d" * 64
        self.assertEqual(prepare(value), value)

    def test_exact_fields_and_duplicate_identity_are_enforced(self):
        value = payload()
        value["unexpected"] = 1
        self.assert_invalid(value, "input: unknown fields")
        value = payload(evidence=[packet(), packet(packet_id="ev-1")])
        self.assert_invalid(value, r"evidence\[1\]\.id: duplicate ID")
        value = payload()
        value["claims"][0]["requirements"].append(requirement())
        self.assert_invalid(value, r"requirements\[1\]\.id: duplicate ID")

    def test_boolean_does_not_pass_integer_fields_and_enum_types_are_strict(self):
        value = payload()
        value["parameters"]["cutoff_ns"] = True
        self.assert_invalid(value, "parameters.cutoff_ns: expected nonnegative integer")
        value = payload()
        value["claims"][0]["requirements"][0]["max_age_ns"] = False
        self.assert_invalid(value, r"max_age_ns: expected nonnegative integer")
        value = payload()
        value["evidence"][0]["content"]["assertions"][0]["status"] = []
        self.assert_invalid(value, "status: unsupported status")

    def test_rejects_bad_shapes_hashes_and_parameter_age_types(self):
        value = payload()
        value["evidence"][0]["sha256"] = "A" * 64
        self.assert_invalid(value, "expected lowercase SHA-256")
        value = payload()
        value["evidence"][0]["content"]["input_pins"].append({"id": "source", "sha256": "a" * 64})
        self.assert_invalid(value, r"input_pins\[1\]\.id: duplicate ID")
        value = payload()
        value["evidence"][0]["content"]["parameters"]["as_of_ns"] = True
        self.assert_invalid(value, "evidence.as_of_ns: expected nonnegative integer")
        value = payload()
        value["claims"][0]["value"] = []
        self.assert_invalid(value, "value: expected JSON scalar")

    def test_rejects_nonfinite_nonplain_and_nonstring_key_json_values(self):
        with self.assertRaisesRegex(ValueError, "non-finite JSON number"):
            canonical_sha256(math.inf)
        with self.assertRaisesRegex(ValueError, "JSON object keys must be strings"):
            canonical_sha256({1: "bad"})
        with self.assertRaisesRegex(ValueError, "expected plain JSON value"):
            canonical_sha256((1, 2))
        value = payload()
        value["evidence"][0]["content"]["native"]["tuple"] = (1, 2)
        self.assert_invalid(value, "expected plain JSON value")

    def test_recursion_and_nested_array_bounds_are_enforced(self):
        nested = None
        for _ in range(66):
            nested = [nested]
        with self.assertRaisesRegex(ValueError, "nesting exceeds limit"):
            canonical_sha256(nested)
        with self.assertRaisesRegex(ValueError, "JSON array exceeds limit"):
            canonical_sha256([None] * 10_001)


if __name__ == "__main__":
    unittest.main()
