from __future__ import annotations

import unittest

from memecoin_experience.split_stratum_coverage import analyze


class Mem686SplitStratumCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.payload = {
            "rows": [{"id": "r1"}, {"id": "r2"}, {"id": "r3"}],
            "strata": [
                {"id": "gamma", "supported_splits": ["test", "train"]},
                {"id": "beta", "supported_splits": ["validation"]},
                {"id": "alpha", "supported_splits": ["train"]},
            ],
            "row_strata": [
                {"row_id": "r1", "stratum_id": "alpha"},
                {"row_id": "r2", "stratum_id": "alpha"},
                {"row_id": "r3", "stratum_id": "gamma"},
            ],
            # r2 has no split declaration, so alpha's denominator stays two.
            # gamma has an observed split label outside its declared support.
            "row_splits": [
                {"row_id": "r1", "split": "train"},
                {"row_id": "r3", "split": "validation"},
            ],
        }

    def test_per_stratum_coverage_uses_complete_row_denominators(self) -> None:
        result = analyze(self.payload)

        self.assertEqual(result["details"]["strata"], [
            {"stratum_id": "alpha", "supported_splits": ["train"],
             "expected_row_count": 2, "split_declaration_count": 1,
             "supported_declaration_count": 1, "unsupported_declaration_count": 0,
             "unsupported_declarations": []},
            {"stratum_id": "beta", "supported_splits": ["validation"],
             "expected_row_count": 0, "split_declaration_count": 0,
             "supported_declaration_count": 0, "unsupported_declaration_count": 0,
             "unsupported_declarations": []},
            {"stratum_id": "gamma", "supported_splits": ["test", "train"],
             "expected_row_count": 1, "split_declaration_count": 1,
             "supported_declaration_count": 0, "unsupported_declaration_count": 1,
             "unsupported_declarations": [{"row_id": "r3", "split": "validation"}]},
        ])
        self.assertEqual(result["summary"]["row_split_denominator"], 3)
        self.assertEqual(result["summary"]["missing_split_declaration_count"], 1)
        self.assertEqual(result["summary"]["unsupported_split_declaration_count"], 1)

    def test_report_order_is_stable_across_declaration_order(self) -> None:
        original = analyze(self.payload)
        reordered = analyze({
            **self.payload,
            "strata": list(reversed(self.payload["strata"])),
            "row_strata": list(reversed(self.payload["row_strata"])),
            "row_splits": list(reversed(self.payload["row_splits"])),
        })

        self.assertEqual(reordered["details"]["strata"], original["details"]["strata"])
        self.assertEqual(reordered["details"]["missing_split_row_ids"], ["r2"])
        self.assertEqual(reordered["details"]["unsupported_split_declarations"],
                         [{"row_id": "r3", "stratum_id": "gamma", "split": "validation"}])

    def test_malformed_stratum_declarations_are_rejected(self) -> None:
        malformed = [
            [None],
            [{"id": "alpha", "supported_splits": ["train"]},
             {"id": "alpha", "supported_splits": ["test"]}],
            [{"id": "alpha", "supported_splits": ["train", "train"]}],
            [{"id": "alpha", "supported_splits": ["bad label"]}],
            [{"id": "alpha", "supported_splits": "train"}],
            [{"id": "", "supported_splits": ["train"]}],
        ]
        for strata in malformed:
            with self.subTest(strata=strata), self.assertRaisesRegex(ValueError, "^split_stratum_coverage_invalid_input$"):
                analyze({**self.payload, "strata": strata})


if __name__ == "__main__":
    unittest.main()
