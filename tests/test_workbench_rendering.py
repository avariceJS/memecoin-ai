from __future__ import annotations

import copy
import hashlib

import pytest

from memecoin_experience.research_dossier_rendering import dumps_json
from memecoin_experience.workbench_rendering import render_markdown


def _bundle():
    from memecoin_experience.offline_workbench import analyze
    from tests.workbench_sealed_fixtures import sealed_request

    request = sealed_request("availability_profile")
    request["stages"][0]["id"] = "stage```<script>unsafe()</script>```"
    bundle = analyze(request)
    # Exercise empty-string preservation while keeping a valid full bundle pin.
    bundle["limitations"].append("")
    unhashed = dict(bundle)
    unhashed.pop("bundle_sha256")
    bundle["bundle_sha256"] = hashlib.sha256(dumps_json(unhashed).encode()).hexdigest()
    return bundle


def test_markdown_fences_hostile_values_and_keeps_full_bundle():
    bundle = _bundle()
    original = copy.deepcopy(bundle)
    markdown = render_markdown(bundle)
    assert "Native summary:" in markdown
    assert "Native support / details:" in markdown
    assert "Report SHA-256 (full value):" in markdown
    assert "Complete exact bundle" in markdown
    assert "````json\n" in markdown
    assert '"p50_nearest_rank": 0' in markdown
    assert '"p50_nearest_rank": null' in markdown
    assert '"limitations": [' in markdown and '    ""' in markdown
    assert "<script>" in markdown
    assert "### Stage 1" in markdown and "### Stage: stage" not in markdown
    assert "# forged" not in markdown.splitlines()
    assert bundle == original
    assert markdown.endswith("\n")


@pytest.mark.parametrize("mutate", [
    lambda b: b.update(status="success"),
    lambda b: b["inputs"][0].update(input_sha256="bad"),
    lambda b: b["stages"][0].update(report_sha256="bad"),
    lambda b: b["stages"][0].update(input_id="missing"),
])
def test_malformed_bundle_has_stable_error(mutate):
    bundle = _bundle()
    mutate(bundle)
    with pytest.raises(ValueError, match="^workbench_bundle_shape$"):
        render_markdown(bundle)


def test_markdown_output_limit_is_enforced():
    bundle = _bundle()
    bundle["stages"][0]["report"]["summary"]["large"] = "x" * (2 * 1024 * 1024)
    with pytest.raises(ValueError, match="^workbench_output_limit$"):
        render_markdown(bundle)


@pytest.mark.parametrize("tamper, error", [
    ("report", "workbench_report_hash_mismatch"),
    ("bundle", "workbench_bundle_hash_mismatch"),
])
def test_renderer_rejects_tampered_report_or_bundle_pin(tamper, error):
    bundle = _bundle()
    if tamper == "report":
        bundle["stages"][0]["report"]["summary"]["zero"] = 4
    else:
        bundle["limitations"].append("changed after pinning")
    with pytest.raises(ValueError, match=f"^{error}$"):
        render_markdown(bundle)


def test_renderer_preflights_cumulative_size_cycle_and_types_before_copy(monkeypatch):
    import memecoin_experience.workbench_rendering as rendering

    copied = False
    serialized = False
    original_copy = rendering.copy_json
    original_dumps = rendering.dumps_json

    def copy_probe(value):
        nonlocal copied
        copied = True
        return original_copy(value)

    def dumps_probe(value, **kwargs):
        nonlocal serialized
        serialized = True
        return original_dumps(value, **kwargs)

    monkeypatch.setattr(rendering, "copy_json", copy_probe)
    monkeypatch.setattr(rendering, "dumps_json", dumps_probe)
    too_wide = _bundle()
    too_wide["limitations"] = [10**100] * 30_000
    with pytest.raises(ValueError, match="^workbench_output_limit$"):
        render_markdown(too_wide)
    assert not copied and not serialized

    cycle = _bundle()
    cycle["limitations"].append(cycle["limitations"])
    with pytest.raises(ValueError, match="^workbench_bundle_cycle$"):
        render_markdown(cycle)
    assert not copied and not serialized

    malformed = _bundle()
    malformed["limitations"].append(float("nan"))
    with pytest.raises(ValueError, match="^workbench_bundle_nonfinite$"):
        render_markdown(malformed)
    assert not copied and not serialized

    wrong_type = _bundle()
    wrong_type["limitations"].append(object())
    with pytest.raises(ValueError, match="^workbench_bundle_type$"):
        render_markdown(wrong_type)
    assert not copied and not serialized

    bad_unicode = _bundle()
    bad_unicode["limitations"].append("\ud800")
    with pytest.raises(ValueError, match="^workbench_bundle_unicode$"):
        render_markdown(bad_unicode)
    assert not copied and not serialized


def test_hostile_ids_remain_fenced_and_do_not_form_headings():
    from memecoin_experience.offline_workbench import analyze
    from tests.workbench_sealed_fixtures import sealed_request

    request = sealed_request("availability_profile")
    request["inputs"][0]["id"] = "input\n<script>unsafe()</script>````"
    request["stages"][0]["id"] = "stage\n# forged heading"
    request["stages"][0]["input_id"] = request["inputs"][0]["id"]
    bundle = analyze(request)
    markdown = render_markdown(bundle)
    headings = [line for line in markdown.splitlines() if line.startswith("#")]
    assert headings == ["# Offline workbench result", "## Bundle pins", "## Inputs",
                        "### Input 1", "## Stages", "### Stage 1", "## Bundle limitations",
                        "## Complete exact bundle"]
    assert "<script>unsafe()" in markdown
