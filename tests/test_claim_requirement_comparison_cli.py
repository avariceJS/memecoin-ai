from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

from memecoin_runner import claim_requirement_comparison as facade


def _result() -> dict:
    return {
        "schema": "brain-claim-requirement-comparison.v1",
        "kind": "claim_requirement_comparison",
        "requirement_sets": [{"id": "left | <script>"}, {"id": "right```\n# injected"}],
        "summary": {"claim_count": 1, "requirement_union_count": 1},
        "transitions": [{
            "claim_id": "claim|1",
            "left_disposition": "unknown",
            "right_disposition": "blocked",
            "left_reasons": ["assertion_unknown"],
            "right_reasons": ["evidence_stale"],
            "changed": True,
            "requirement_transitions": [{
                "id": "r1",
                "present_left": True,
                "present_right": True,
                "left": {"disposition": "unknown", "reasons": ["assertion_unknown"]},
                "right": {"disposition": "blocked", "reasons": ["evidence_stale"]},
                "definition_changed": False,
                "reasons_added": ["evidence_stale"],
                "reasons_removed": ["assertion_unknown"],
                "disposition_changed": True,
            }],
        }],
        "reviews": {"left": {"kind": "claim_review"}, "right": {"kind": "claim_review"}},
        "limitations": ["Synthetic fixture; no real comparison core was invoked."],
    }


def test_analyze_forwards_payload_to_core_without_rewriting() -> None:
    payload = {"schema": "fixture", "caller": [1, 2]}
    sentinel = _result()
    core = ModuleType("memecoin_runner.claim_requirement_comparison_core")
    core.analyze = lambda supplied: sentinel if supplied is payload else None
    sys.modules[core.__name__] = core
    try:
        assert facade.analyze(payload) is sentinel
    finally:
        del sys.modules[core.__name__]


def test_markdown_escapes_names_and_keeps_complete_result_in_safe_fence() -> None:
    rendered = facade.render_markdown(_result())

    assert "left &#124; &lt;script&gt;" in rendered
    assert "right&#96;&#96;&#96; # injected" in rendered
    assert "unknown" in rendered and "blocked" in rendered
    assert "assertion_unknown" in rendered and "evidence_stale" in rendered
    assert "Native result detail" in rendered
    assert "over **1** shared claims" in rendered
    assert "↳ requirement r1 | present: unknown | present: blocked" in rendered
    assert rendered.count("````json") == 1


def _run_cli(format_name: str, payload: dict) -> subprocess.CompletedProcess[str]:
    fixture_result = json.dumps(_result())
    shim = (
        "import json,sys,types,runpy\n"
        "m=types.ModuleType('memecoin_runner.claim_requirement_comparison_core')\n"
        f"m.analyze=lambda payload: json.loads({fixture_result!r})\n"
        "sys.modules[m.__name__]=m\n"
        "sys.argv=['memecoin_runner.claim_requirement_comparison','--format',sys.argv[1]]\n"
        "runpy.run_module('memecoin_runner.claim_requirement_comparison',run_name='__main__')\n"
    )
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-c", shim, format_name],
        input=json.dumps(payload), text=True, capture_output=True, env=env, cwd=root, check=False,
    )


def test_subprocess_cli_json_and_markdown_examples() -> None:
    synthetic_input = {"schema": "contract-shaped synthetic fixture"}

    json_run = _run_cli("json", synthetic_input)
    markdown_run = _run_cli("markdown", synthetic_input)

    assert json_run.returncode == 0, json_run.stderr
    assert json.loads(json_run.stdout)["kind"] == "claim_requirement_comparison"
    assert markdown_run.returncode == 0, markdown_run.stderr
    assert "# Named requirement comparison" in markdown_run.stdout
    assert "assertion_unknown" in markdown_run.stdout


def test_cli_rejects_duplicate_nonfinite_and_deep_json_without_traceback() -> None:
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    malformed = [
        '{"duplicate": 1, "duplicate": 2}',
        '{"number": NaN}',
        "[" + "[" * 1100 + "0" + "]" * 1100 + "]",
    ]
    for text in malformed:
        run = subprocess.run(
            [sys.executable, "-m", "memecoin_runner.claim_requirement_comparison"],
            input=text, text=True, capture_output=True, env=env, cwd=root, check=False,
        )
        assert run.returncode == 2
        assert "Traceback" not in run.stderr
