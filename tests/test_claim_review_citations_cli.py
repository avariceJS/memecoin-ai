from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from memecoin_runner.claim_review import analyze
from memecoin_runner.claim_review_citations import make_citation
from claim_review_navigation_cases import hand_derived_cases


def _write(path: Path, value: object) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")


def test_module_cli_runs_relocated_persisted_citation_journey(tmp_path: Path) -> None:
    packet = hand_derived_cases()["conflict_with_supported_requirements"]["packet"]
    report = analyze(packet)
    selector = {"mode": "all"}
    citation = make_citation(packet, report, selector, limit=1)
    old_root = tmp_path / "original" / "nested"
    old_root.mkdir(parents=True)
    packet_path, report_path, citation_path = old_root / "packet.json", old_root / "report.json", old_root / "citation.json"
    for path, value in ((packet_path, packet), (report_path, report), (citation_path, citation)):
        _write(path, value)
    moved = tmp_path / "relocated"
    moved.mkdir()
    moved_packet, moved_report, moved_citation = moved / "p.json", moved / "r.json", moved / "c.json"
    packet_path.rename(moved_packet)
    report_path.rename(moved_report)
    citation_path.rename(moved_citation)
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    run = subprocess.run([
        sys.executable, "-m", "memecoin_runner.claim_review_citations", "replay",
        "--packet", str(moved_packet), "--report", str(moved_report), "--citation", str(moved_citation),
    ], text=True, capture_output=True, cwd=root, env=env, check=False)
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["counts"]["selected_count"] == 2
    assert result["counts"]["page_count"] == 1


def test_module_cli_help_and_invalid_replay_are_clear(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    help_run = subprocess.run([sys.executable, "-m", "memecoin_runner.claim_review_citations", "--help"], text=True, capture_output=True, cwd=root, env=env, check=False)
    assert help_run.returncode == 0 and "replay" in help_run.stdout and "explicit packet/report" in help_run.stdout
    for name, value in (("p", {}), ("r", {}), ("c", {})):
        _write(tmp_path / f"{name}.json", value)
    bad = subprocess.run([
        sys.executable, "-m", "memecoin_runner.claim_review_citations", "replay",
        "--packet", str(tmp_path / "p.json"), "--report", str(tmp_path / "r.json"), "--citation", str(tmp_path / "c.json"),
    ], text=True, capture_output=True, cwd=root, env=env, check=False)
    assert bad.returncode == 2 and "Traceback" not in bad.stderr and "claim-review-citations:" in bad.stderr
