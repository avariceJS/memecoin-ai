from __future__ import annotations

from tests.workbench_sealed_fixtures import independent_sha256, sealed_cases, sealed_request


def test_sealed_fixture_reports_are_actual_native_outputs_with_independent_pins():
    cases = sealed_cases()
    assert set(cases) == {"availability_profile", "expected_slot_coverage", "source_value_concordance"}
    for adapter, case in cases.items():
        report = case["report"]
        assert report["kind"] == adapter
        assert report["input_sha256"] == case["input_sha256"] == independent_sha256(case["payload"])
        assert case["report_sha256"] == independent_sha256(report)
        assert report["summary"] is not None
        assert report["details"] is not None
        assert report["limitations"]


def test_fixtures_include_meaningful_edge_observations_and_empty_control():
    cases = sealed_cases()
    availability = cases["availability_profile"]["report"]["summary"]
    assert availability["not_yet_available_count"] == 1
    assert availability["missing_timestamp_counts"]["available_ns"] == 1
    assert availability["event_to_availability"]["invalid_order_count"] == 1
    coverage = cases["expected_slot_coverage"]["report"]
    assert coverage["summary"]["missing_slot_count"] > 0
    assert coverage["details"]["missing_event_time_observations"]
    assert coverage["details"]["unmatched_observations"]
    assert any(item["expected_count"] == 1 and item["observed_count"] == 0
               for item in coverage["details"]["intervals"])
    concordance = cases["source_value_concordance"]["report"]
    assert concordance["summary"]["joint_support"] >= 1
    assert any(item["both_missing_count"] or item["left_only_known_count"] or item["right_only_known_count"]
               for item in concordance["details"])


def test_sealed_request_has_complete_expected_report_and_strict_shape():
    request = sealed_request("source_value_concordance")
    assert request["schema"] == "brain-offline-workbench-request.v1"
    assert set(request["inputs"][0]) == {"id", "payload", "input_sha256"}
    assert request["stages"][0]["parameters"] == {}
    assert request["stages"][0]["expected_report"] == sealed_cases()["source_value_concordance"]["report"]
