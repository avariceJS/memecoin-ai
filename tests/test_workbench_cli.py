from __future__ import annotations

import io
import json
import sys
import subprocess

import pytest

from memecoin_experience import workbench_cli
from memecoin_experience.research_dossier_rendering import dumps_json
from tests.workbench_sealed_fixtures import sealed_request


class _Input:
    def __init__(self, value: bytes):
        self.buffer = io.BytesIO(value)


def _invoke(monkeypatch, request: bytes, argv=()):
    output, error = io.StringIO(), io.StringIO()
    monkeypatch.setattr(workbench_cli.sys, "stdin", _Input(request))
    monkeypatch.setattr(workbench_cli.sys, "stdout", output)
    monkeypatch.setattr(workbench_cli.sys, "stderr", error)
    code = workbench_cli.main(list(argv))
    return code, output.getvalue(), error.getvalue()


@pytest.mark.parametrize(("raw_input", "error"), [
    (b'{"a":1,"a":2}', "workbench_duplicate_json_key"),
    (b'{"a":NaN}', "workbench_nonfinite_json"),
    (b"{", "workbench_invalid_request"),
])
def test_bad_json_fails_without_stdout(monkeypatch, raw_input, error):
    code, output, stderr = _invoke(monkeypatch, raw_input)
    assert code == 2 and output == "" and stderr == error + "\n"


def test_request_bound_is_checked_before_analyze(monkeypatch):
    from memecoin_experience import offline_workbench

    called = False

    def should_not_run(_request):
        nonlocal called
        called = True
        raise AssertionError("analyzer must not be called")

    monkeypatch.setattr(offline_workbench, "analyze", should_not_run)
    code, output, stderr = _invoke(monkeypatch, b" " * (1024 * 1024 + 1))
    assert code == 2 and output == "" and stderr == "workbench_request_limit\n"
    assert not called


def test_valid_synthetic_request_writes_result_only_after_render(monkeypatch):
    from memecoin_experience.offline_workbench import analyze

    request = sealed_request("availability_profile")
    expected = analyze(request)
    code, output, stderr = _invoke(monkeypatch, dumps_json(request).encode("utf-8"))
    assert code == 0 and json.loads(output) == expected and stderr == ""


def _subprocess(request, *args):
    return subprocess.run(
        [sys.executable, "-m", "memecoin_experience.workbench_cli", *args],
        input=json.dumps(request, ensure_ascii=False), text=True, capture_output=True,
    )


def test_subprocess_optional_unknown_adapter_supports_json_and_markdown():
    request = sealed_request("availability_profile", mandatory=False)
    request["inputs"][0]["id"] = "input\n<script>input()</script>````"
    request["stages"][0]["input_id"] = request["inputs"][0]["id"]
    request["stages"][0]["id"] = "stage\n# forged heading <script>````"
    request["stages"][0]["adapter"] = "plugin\n# injected"
    request["stages"][0].pop("expected_report")

    result = _subprocess(request)
    assert result.returncode == 0 and result.stderr == ""
    bundle = json.loads(result.stdout)
    assert bundle["status"] == "partial"
    assert bundle["stages"][0]["status"] == "unknown"
    assert "report" not in bundle["stages"][0]

    markdown = _subprocess(request, "--markdown")
    assert markdown.returncode == 0 and markdown.stderr == ""
    headings = [line for line in markdown.stdout.splitlines() if line.startswith("#")]
    assert "### Stage 1" in headings
    assert "### stage" not in headings and "# injected" not in headings
    assert "## Complete exact bundle" in headings
    assert "<script>input()" in markdown.stdout and "<script>" in markdown.stdout


def test_subprocess_complete_positive_and_hostile_id_markdown():
    request = sealed_request("availability_profile")
    complete = _subprocess(request)
    assert complete.returncode == 0 and complete.stderr == ""
    bundle = json.loads(complete.stdout)
    assert bundle["status"] == "complete"
    assert bundle["stages"][0]["verification"] == "verified_replay"

    request["inputs"][0]["id"] = "input\n# injected input heading <img src=x>````"
    request["stages"][0]["input_id"] = request["inputs"][0]["id"]
    request["stages"][0]["id"] = "stage\n# injected stage heading <script>````"
    markdown = _subprocess(request, "--markdown")
    assert markdown.returncode == 0 and markdown.stderr == ""
    headings = [line for line in markdown.stdout.splitlines() if line.startswith("#")]
    assert "### Input 1" in headings and "### Stage 1" in headings
    assert not any("injected" in heading or "<img" in heading or "<script" in heading for heading in headings)


@pytest.mark.parametrize("tamper", ["payload", "expected_report"])
def test_subprocess_tamper_fails_with_no_stdout(tamper):
    request = sealed_request("availability_profile")
    if tamper == "payload":
        request["inputs"][0]["payload"]["rows"][0]["available_ns"] += 1
    else:
        request["stages"][0]["expected_report"]["summary"]["total"] += 1
    result = _subprocess(request)
    assert result.returncode == 2 and result.stdout == ""
    assert result.stderr.startswith("workbench_")


def test_help_documents_synthetic_request(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exit_info:
        workbench_cli.main(["--help"])
    assert exit_info.value.code == 0
    output = capsys.readouterr().out
    assert "input_sha256" in output
    assert "scientific support" in output


def test_markdown_cli_uses_real_bundle_and_preserves_adaptive_fences(monkeypatch):
    request = sealed_request("availability_profile")
    request["inputs"][0]["id"] = "input\n<script>unsafe()</script>````"
    request["stages"][0]["id"] = "stage\n# forged heading"
    request["stages"][0]["input_id"] = request["inputs"][0]["id"]
    code, output, stderr = _invoke(monkeypatch, dumps_json(request).encode("utf-8"), ["--markdown"])
    assert code == 0 and stderr == ""
    headings = [line for line in output.splitlines() if line.startswith("#")]
    assert "### Stage 1" in headings and "# forged heading" not in headings


def test_top_level_help_lists_additive_command():
    from memecoin_experience.__main__ import main

    with pytest.raises(SystemExit) as exit_info:
        main(["--help"])
    assert exit_info.value.code == 0
