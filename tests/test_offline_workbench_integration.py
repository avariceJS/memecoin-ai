"""Consumer contract tests for the adjacent offline workbench components.

These tests intentionally import sibling-owned modules only inside test bodies:
the adapter and fixture suite remains runnable while those source candidates are
being developed in their isolated branches.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys

import pytest

from tests.workbench_sealed_fixtures import independent_sha256, sealed_cases, sealed_request


def _workbench():
    from memecoin_experience.offline_workbench import analyze
    return analyze


def _run(command, text):
    return subprocess.run(command, input=text, text=True, capture_output=True)


def _fenced_json_after(markdown, heading):
    lines = markdown.splitlines()
    try:
        heading_line = lines.index(heading)
    except ValueError as exc:
        raise AssertionError(f"missing heading {heading!r}") from exc
    fence_line = heading_line + 1
    while fence_line < len(lines) and not lines[fence_line].startswith("```"):
        fence_line += 1
    assert fence_line < len(lines), f"missing JSON fence following {heading!r}"
    opener = lines[fence_line]
    assert opener.endswith("json")
    fence = opener[:-4]
    assert fence and set(fence) == {"`"}
    try:
        closer = lines.index(fence, fence_line + 1)
    except ValueError as exc:
        raise AssertionError(f"unterminated JSON fence following {heading!r}") from exc
    return json.loads("\n".join(lines[fence_line + 1:closer]))


def _outside_fences(markdown):
    output = []
    fence = None
    for line in markdown.splitlines():
        if fence is None and line.startswith("```") and line.endswith("json"):
            fence = line[:-4]
            continue
        if fence is not None and line == fence:
            fence = None
            continue
        if fence is None:
            output.append(line)
    return "\n".join(output)


def test_api_replay_and_both_fresh_process_clis_preserve_complete_reports():
    analyze = _workbench()
    request = sealed_request("availability_profile")
    original = copy.deepcopy(request)
    bundle = analyze(request)
    assert request == original
    assert bundle["status"] == "complete"
    assert bundle["stages"][0]["report"] == sealed_cases()["availability_profile"]["report"]
    assert bundle["stages"][0]["report_sha256"] == independent_sha256(bundle["stages"][0]["report"])
    repeated = analyze(copy.deepcopy(request))
    assert repeated == bundle

    encoded = json.dumps(request, ensure_ascii=False)
    module = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], encoded)
    assert module.returncode == 0 and module.stderr == ""
    assert json.loads(module.stdout) == bundle
    module_repeat = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], encoded)
    assert module_repeat.returncode == 0 and module_repeat.stderr == ""
    assert module_repeat.stdout == module.stdout
    shared = _run([sys.executable, "-m", "memecoin_experience", "offline-workbench"], encoded)
    assert shared.returncode == 0 and shared.stderr == ""
    assert json.loads(shared.stdout) == bundle
    markdown = _run([sys.executable, "-m", "memecoin_experience.workbench_cli", "--markdown"], encoded)
    assert markdown.returncode == 0 and markdown.stderr == ""
    assert "Complete exact bundle" in markdown.stdout
    assert _fenced_json_after(markdown.stdout, "Complete native report:") == bundle["stages"][0]["report"]
    assert _fenced_json_after(markdown.stdout, "## Complete exact bundle") == bundle


@pytest.mark.parametrize("tamper", ["input_bytes", "input_pin", "report_detail"])
def test_replay_tampering_is_mandatory_failure_without_stdout(tamper):
    request = sealed_request("availability_profile")
    if tamper == "input_bytes":
        request["inputs"][0]["payload"]["rows"][0]["available_ns"] += 1
    elif tamper == "input_pin":
        request["inputs"][0]["input_sha256"] = "0" * 64
    else:
        request["stages"][0]["expected_report"]["summary"]["total"] += 1
    result = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], json.dumps(request))
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr.startswith("workbench_")


def test_optional_unknown_adapter_is_explicit_partial_without_invented_report():
    request = sealed_request("availability_profile", mandatory=False)
    request["stages"][0]["adapter"] = "unrecognized"
    request["stages"][0].pop("expected_report")
    bundle = _workbench()(request)
    assert bundle["status"] == "partial"
    stage = bundle["stages"][0]
    assert stage["status"] == "unknown"
    assert "report" not in stage
    assert stage["reason"].startswith("workbench_")

    encoded = json.dumps(request)
    cli_json = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], encoded)
    assert cli_json.returncode == 0 and cli_json.stderr == ""
    cli_bundle = json.loads(cli_json.stdout)
    assert cli_bundle["status"] == "partial"
    assert cli_bundle["stages"][0]["status"] == "unknown"
    assert "report" not in cli_bundle["stages"][0]
    cli_markdown = _run([sys.executable, "-m", "memecoin_experience.workbench_cli", "--markdown"], encoded)
    assert cli_markdown.returncode == 0 and cli_markdown.stderr == ""
    assert _fenced_json_after(cli_markdown.stdout, "Bundle state:") == "partial"
    assert _fenced_json_after(cli_markdown.stdout, "## Complete exact bundle")["stages"][0]["status"] == "unknown"


@pytest.mark.parametrize("encoded", [
    '{"schema":"brain-offline-workbench-request.v1","schema":"x","inputs":[],"stages":[]}',
    '{"schema":"brain-offline-workbench-request.v1","inputs":[],"stages":[],"bad":NaN}',
])
def test_cli_rejects_duplicate_keys_and_nonfinite_json_with_empty_stdout(encoded):
    result = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], encoded)
    assert result.returncode == 2 and result.stdout == ""


def test_cli_rejects_oversized_request_with_empty_stdout():
    # 1 MiB request bound; the JSON remains syntactically valid.
    encoded = json.dumps({"schema": "brain-offline-workbench-request.v1", "inputs": [],
                          "stages": [], "padding": "x" * (1024 * 1024)})
    result = _run([sys.executable, "-m", "memecoin_experience.workbench_cli"], encoded)
    assert result.returncode == 2 and result.stdout == ""


def test_stage_input_report_order_is_stable_under_reordered_request_lists():
    analyze = _workbench()
    cases = sealed_cases()
    request = {"schema": "brain-offline-workbench-request.v1", "inputs": [], "stages": []}
    for adapter in ("expected_slot_coverage", "availability_profile"):
        case = cases[adapter]
        input_id = adapter
        request["inputs"].append({"id": input_id, "payload": case["payload"], "input_sha256": case["input_sha256"]})
        request["stages"].append({"id": adapter, "adapter": adapter, "input_id": input_id,
                                   "parameters": {}, "mandatory": True, "expected_report": case["report"]})
    forward = analyze(request)
    reverse = analyze({**request, "inputs": list(reversed(request["inputs"])), "stages": list(reversed(request["stages"]))})
    assert [i["id"] for i in forward["inputs"]] == ["availability_profile", "expected_slot_coverage"]
    assert [s["id"] for s in forward["stages"]] == ["availability_profile", "expected_slot_coverage"]
    assert forward["request_sha256"] == independent_sha256(request)
    reversed_request = {**request, "inputs": list(reversed(request["inputs"])),
                        "stages": list(reversed(request["stages"]))}
    assert reverse["request_sha256"] == independent_sha256(reversed_request)
    assert forward["request_sha256"] != reverse["request_sha256"]
    forward_for_hash = {key: value for key, value in forward.items() if key != "bundle_sha256"}
    reverse_for_hash = {key: value for key, value in reverse.items() if key != "bundle_sha256"}
    assert forward["bundle_sha256"] == independent_sha256(forward_for_hash)
    assert reverse["bundle_sha256"] == independent_sha256(reverse_for_hash)
    assert forward["inputs"] == reverse["inputs"]
    assert forward["stages"] == reverse["stages"]
    assert analyze(request) == forward


def test_hostile_input_and_stage_ids_are_fenced_data_not_markdown_structure():
    hostile_input = "input\n<script>unsafe()</script>"
    hostile_stage = "stage\n# forged heading ```"
    payload = {"decision_ns": 0, "rows": []}
    request = {
        "schema": "brain-offline-workbench-request.v1",
        "inputs": [{"id": hostile_input, "payload": payload,
                    "input_sha256": independent_sha256(payload)}],
        "stages": [{"id": hostile_stage, "adapter": "availability_profile",
                    "input_id": hostile_input, "parameters": {}, "mandatory": True}],
    }
    cli = _run([sys.executable, "-m", "memecoin_experience.workbench_cli", "--markdown"],
               json.dumps(request))
    assert cli.returncode == 0 and cli.stderr == ""
    markdown = cli.stdout
    outside = _outside_fences(markdown)
    assert "<script>" not in outside
    assert "# forged heading" not in outside
    assert _fenced_json_after(markdown, "## Complete exact bundle")["stages"][0]["id"] == hostile_stage
    assert _fenced_json_after(markdown, "## Complete exact bundle")["inputs"][0]["id"] == hostile_input
