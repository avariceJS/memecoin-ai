from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from linked_claim_review_cases import linked_claim_case, persist_and_read_case
from memecoin_runner.claim_linked_review import analyze


def _run(path: Path, format_name: str = "json") -> subprocess.CompletedProcess[str]:
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "memecoin_runner.claim_linked_review", str(path), "--format", format_name],
        text=True, capture_output=True, env=env, cwd=root, check=False,
    )


def test_json_file_cli_matches_api_on_same_persisted_frozen_input(tmp_path):
    case = linked_claim_case("unsupported_prerequisite")
    native_input = persist_and_read_case(case, tmp_path / "sealed-case")
    payload = {"review_input": native_input, "prerequisites": case["prerequisites"]}
    path = tmp_path / "linked-review-input.json"
    path.write_text(json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")

    api_result = analyze(payload)
    cli = _run(path)

    assert cli.returncode == 0, cli.stderr
    assert json.loads(cli.stdout) == api_result
    assert json.loads(path.read_text(encoding="utf-8")) == payload


def test_markdown_cli_is_deterministic_and_keeps_complete_report(tmp_path):
    case = linked_claim_case("diamond_shared_dependency")
    root = next(item for item in case["review_input"]["evidence"] if item["id"] == "ev-root")
    for claim in case["review_input"]["claims"]:
        requirement = claim["requirements"][0]
        requirement["evidence_id"] = root["id"]
        requirement["evidence_sha256"] = root["sha256"]
    payload = {"review_input": case["review_input"], "prerequisites": case["prerequisites"]}
    path = tmp_path / "input.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    first = _run(path, "markdown")
    second = _run(path, "markdown")

    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout
    assert "# Linked claim review" in first.stdout
    assert '"shared_evidence_identity_count": 1' in first.stdout
    assert "do not authenticate producer facts" in first.stdout


def test_file_cli_rejects_duplicate_keys_and_missing_files_without_traceback(tmp_path):
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"review_input": {}, "review_input": {}, "prerequisites": []}', encoding="utf-8")
    missing = tmp_path / "missing.json"

    for run in (_run(duplicate), _run(missing)):
        assert run.returncode == 2
        assert run.stdout == ""
        assert "Traceback" not in run.stderr
