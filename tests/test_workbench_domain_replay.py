"""End-to-end replay coverage for the published native workbench domains."""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys

import pytest

from memecoin_experience.offline_workbench import analyze
from memecoin_experience.research_dossier_rendering import dumps_json
from memecoin_experience.workbench_rendering import render_markdown
from memecoin_runner import claim_review, evidence_comparability
from tests.test_workbench_domain_adapters import (
    _claim_payload, _comparison, _declaration, _packet, _row,
)


def _input(identity: str, payload: dict) -> dict:
    return {"id": identity, "payload": payload,
            "input_sha256": hashlib.sha256(dumps_json(payload).encode("utf-8")).hexdigest()}


def _request(adapter: str, payload: dict, *, expected: dict | None = None,
             mandatory: bool = True, extra_inputs: list[dict] | None = None) -> dict:
    stage = {"id": "native-stage", "adapter": adapter, "input_id": "native-input",
             "parameters": {}, "mandatory": mandatory}
    if expected is not None:
        stage["expected_report"] = expected
    return {"schema": "brain-offline-workbench-request.v1",
            "inputs": [_input("native-input", payload), *(extra_inputs or [])],
            "stages": [stage]}


def _cli_commands() -> tuple[list[str], list[str]]:
    return ([sys.executable, "-m", "memecoin_experience.workbench_cli"],
            [sys.executable, "-m", "memecoin_experience", "offline-workbench"])


def _claim() -> dict:
    return _claim_payload()


def _comparison_payload() -> dict:
    declaration = _declaration(_row("shared"), _row("censored", "censored"))
    return _comparison(_packet("left", declaration), _packet("right", declaration))


def test_package_dispatcher_preserves_direct_main_return_value(monkeypatch):
    from memecoin_experience import workbench_cli
    from memecoin_experience.__main__ import main

    seen = []

    def workbench_main(argv):
        seen.append(argv)
        return 2

    monkeypatch.setattr(workbench_cli, "main", workbench_main)
    assert main(["offline-workbench", "--markdown"]) == 2
    assert seen == [["--markdown"]]


@pytest.mark.parametrize("adapter,payload,producer", [
    ("evidence_comparability", _comparison_payload(), evidence_comparability.analyze),
    ("claim_review", _claim(), claim_review.analyze),
])
def test_native_domain_full_report_replays_identically_in_api_and_both_cli_formats(
    adapter, payload, producer,
):
    expected = producer(copy.deepcopy(payload))
    request = _request(adapter, payload, expected=expected)
    first = analyze(request)
    second = analyze(copy.deepcopy(request))
    assert first == second
    assert first["status"] == "complete"
    stage = first["stages"][0]
    assert stage["verification"] == "verified_replay"
    assert stage["report"] == expected
    assert stage["report_sha256"] == hashlib.sha256(dumps_json(expected).encode()).hexdigest()
    assert stage["report"]["schema"] in {"brain-evidence-comparability.v1", "brain-claim-review.v1"}
    assert "input_sha256" in stage["report"] and "content_sha256" in stage["report"]
    # A producer declaration such as verified_from_supplied_bytes stays in its
    # native declared-verification field; this replay adds no Source attestation.
    if adapter == "claim_review":
        evidence = stage["report"]["evidence"][0]
        assert evidence["verification_basis"] == "producer_declared_verification"
        assert evidence["content"]["assertions"][0]["verification"] == "verified_from_supplied_bytes"
        assert "Source-verified" not in dumps_json(stage["report"])
    markdown = render_markdown(first)
    assert "Complete native report:" in markdown
    assert "Native parameters:" in markdown
    if adapter == "claim_review":
        assert "Native summary:" in markdown and "Native claim outcomes / reasons:" in markdown
    else:
        assert "Native status:" in markdown and "Native reasons:" in markdown
        assert "Native support:" in markdown
    assert dumps_json(expected, indent=2) in markdown

    for command in _cli_commands():
        for markdown_mode in (False, True):
            args = [*command, *( ["--markdown"] if markdown_mode else [])]
            completed = subprocess.run(args, input=dumps_json(request), text=True, capture_output=True)
            assert completed.returncode == 0, completed.stderr
            assert completed.stderr == ""
            again = subprocess.run(args, input=dumps_json(copy.deepcopy(request)), text=True, capture_output=True)
            assert (again.returncode, again.stdout, again.stderr) == (
                completed.returncode, completed.stdout, completed.stderr)
            if markdown_mode:
                assert "Native parameters:" in completed.stdout
                if adapter == "claim_review":
                    assert "Native claim outcomes / reasons:" in completed.stdout
                else:
                    assert "Native support:" in completed.stdout
                assert dumps_json(expected, indent=2) in completed.stdout
            else:
                output = json.loads(completed.stdout)
                assert output == first


@pytest.mark.parametrize("adapter,payload", [
    ("evidence_comparability", _comparison(_packet("L", _declaration()), _packet("R", _declaration()))),
    ("claim_review", _claim_payload(include_evidence=False)),
    ("claim_review", _claim_payload(as_of=70)),
])
def test_native_unknown_blocked_and_empty_states_are_native_computed_results(adapter, payload):
    result = analyze(_request(adapter, payload))
    stage = result["stages"][0]
    assert stage["status"] == "complete" and stage["verification"] == "computed"
    report = stage["report"]
    if adapter == "claim_review":
        assert report["summary"]["unknown_count"] or report["summary"]["blocked_count"]
        assert report["claims"][0]["disposition"] in {"unknown", "blocked", "supported_for_review"}
    else:
        assert report["status"] in {"unknown", "incompatible", "blocked"}
        assert report.get("reasons") or report.get("support")


@pytest.mark.parametrize("mutation", ["unused_hash", "expected_report"])
def test_changed_unused_input_or_expected_report_fails_without_cli_stdout(mutation):
    payload = _comparison_payload()
    expected = evidence_comparability.analyze(copy.deepcopy(payload))
    unused = _input("unused", {"revision": 1})
    request = _request("evidence_comparability", payload, expected=expected, extra_inputs=[unused])
    if mutation == "unused_hash":
        request["inputs"][1]["input_sha256"] = "0" * 64
    else:
        request["stages"][0]["expected_report"]["status"] = "unknown"
    with pytest.raises(ValueError, match="^workbench_(input_hash_mismatch|mandatory_stage_failed)$"):
        analyze(request)
    for command in _cli_commands():
        for markdown_mode in (False, True):
            args = [*command, *( ["--markdown"] if markdown_mode else [])]
            completed = subprocess.run(args, input=dumps_json(request), text=True, capture_output=True)
            assert completed.returncode == 2
            assert completed.stdout == ""
            assert completed.stderr.strip() in {
                "workbench_input_hash_mismatch", "workbench_mandatory_stage_failed"}


@pytest.mark.parametrize(("raw", "error"), [
    ('{"schema":"wrong.v1","inputs":[],"stages":[]}', "workbench_request_schema"),
    ('{"schema":"brain-offline-workbench-request.v1","inputs":[],"stages":[],"x":NaN}',
     "workbench_nonfinite_json"),
    ('{"schema":"brain-offline-workbench-request.v1","schema":"wrong.v1",'
     '"inputs":[],"stages":[]}', "workbench_duplicate_json_key"),
])
def test_invalid_request_has_stable_failure_status_on_both_entrypoints_and_formats(raw, error):
    for command in _cli_commands():
        for markdown_mode in (False, True):
            args = [*command, *( ["--markdown"] if markdown_mode else [])]
            completed = subprocess.run(args, input=raw, text=True, capture_output=True)
            assert completed.returncode == 2
            assert completed.stdout == ""
            assert completed.stderr == f"{error}\n"


def test_optional_unknown_is_explicit_partial_in_both_clis_and_formats():
    request = _request("future_native_domain", {"schema": "synthetic.v1"}, mandatory=False)
    result = analyze(request)
    assert result["status"] == "partial"
    assert result["stages"][0]["status"] == "unknown"
    assert result["stages"][0]["reason"] == "workbench_unknown_adapter"
    for command in _cli_commands():
        for markdown_mode in (False, True):
            args = [*command, *( ["--markdown"] if markdown_mode else [])]
            completed = subprocess.run(args, input=dumps_json(request), text=True, capture_output=True)
            assert completed.returncode == 0 and completed.stderr == ""
            assert ("partial" in completed.stdout and "unknown" in completed.stdout)
            if not markdown_mode:
                assert json.loads(completed.stdout) == result
