from __future__ import annotations

import copy

import pytest

from memecoin_experience import availability_profile, expected_slot_coverage, source_value_concordance
from memecoin_experience.research_dossier_rendering import dumps_json
from memecoin_experience.workbench_adapters import run_adapter


@pytest.mark.parametrize(
    ("adapter", "producer", "payload"),
    [
        ("availability_profile", availability_profile.analyze, {"decision_ns": 1, "rows": []}),
        ("expected_slot_coverage", expected_slot_coverage.analyze, {"intervals": [], "observations": []}),
        ("source_value_concordance", source_value_concordance.analyze,
         {"sources": ["a", "b"], "absolute_tolerance": 0, "relative_tolerance": 0, "observations": []}),
    ],
)
def test_adapter_preserves_full_native_output_and_detaches_input(adapter, producer, payload):
    original = copy.deepcopy(payload)
    direct = producer(copy.deepcopy(payload))
    result = run_adapter(adapter, payload, {})
    assert result["adapter"] == adapter
    assert result["report"] == direct
    assert result["producer"] == f"memecoin_experience.{adapter}"
    assert result["producer_version"]
    assert payload == original
    result["report"]["limitations"].append("caller mutation")
    assert direct["limitations"] != result["report"]["limitations"]


def test_adapter_rejects_unknown_adapters_and_parameters_stably():
    with pytest.raises(ValueError, match="^workbench_unknown_adapter$"):
        run_adapter("not-a-plugin", {}, {})
    with pytest.raises(ValueError, match="^workbench_adapter_parameters$"):
        run_adapter("availability_profile", {"decision_ns": 0, "rows": []}, {"x": 1})
    with pytest.raises(ValueError, match="^workbench_adapter_parameters$"):
        run_adapter("availability_profile", {"decision_ns": 0, "rows": []}, None)


def test_adapter_requires_a_json_payload_and_returns_detached_report():
    with pytest.raises(ValueError, match="^workbench_adapter_payload$"):
        run_adapter("availability_profile", {"decision_ns": 0, "rows": [], "extra": object()}, {})
    payload = {"decision_ns": 0, "rows": []}
    result = run_adapter("availability_profile", payload, {})
    before = dumps_json(payload)
    result["report"]["summary"]["total"] = 99
    assert dumps_json(payload) == before
