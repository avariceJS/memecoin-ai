import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from memecoin_experience.temporal_scenario_delta_cli import main
from temporal_snapshot_consumer_fixture import build_fixture


def _root(name):
    root = Path.cwd() / f".scenario-delta-cli-{name}"
    shutil.rmtree(root, ignore_errors=True)
    root.mkdir()
    return root


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _request(root):
    _snapshot, review, old = build_fixture(root)
    second = json.loads(json.dumps(review))
    for assignment in second["assignments"]:
        if assignment["group_id"] == "synthetic-overlap-test":
            assignment["split"] = "train"
    return {"snapshot_ref": old["snapshot_ref"], "scenarios": [
        {"name": "before", "review": review, "embargo": 0},
        {"name": "after", "review": second, "embargo": 0},
    ]}


def _write_request(root, request):
    path = root / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


def _stub(monkeypatch, analyzer):
    module = ModuleType("memecoin_experience.temporal_scenario_delta")
    module.analyze_artifacts = analyzer
    monkeypatch.setitem(sys.modules, module.__name__, module)


def test_cli_runs_paired_api_and_preserves_sealed_store(monkeypatch, capsys):
    root = _root("positive")
    try:
        request = _request(root)
        source = _write_request(root, request)
        seen = []
        expected = {"schema": "synthetic-paired"}
        _stub(monkeypatch, lambda payload: seen.append(payload) or expected)
        before = _tree_hash(root / "snapshot-store")
        output = root / "report.json"
        assert main(["--input", str(source), "--output", str(output)]) == 0
        assert json.loads(output.read_text()) == expected
        assert seen == [request]
        assert _tree_hash(root / "snapshot-store") == before
        assert capsys.readouterr().err == ""
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize("raw", [
    b'{"snapshot_ref":{},"scenarios":[],"scenarios":[]}',
    b'{"snapshot_ref":{},"scenarios":NaN}',
    b'{"snapshot_ref":{},"scenarios":1e999}',
    b"\xff",
    b"{}",
])
def test_cli_rejects_malformed_duplicate_and_nonfinite_json(monkeypatch, capsys, raw):
    root = _root("invalid")
    try:
        source = root / "request.json"
        source.write_bytes(raw)
        _stub(monkeypatch, lambda _payload: pytest.fail("analyzer must not run"))
        output = root / "report.json"
        assert main(["--input", str(source), "--output", str(output)]) == 2
        assert not output.exists()
        assert "temporal scenario delta CLI:" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_oversize_request_without_output(capsys):
    root = _root("oversize")
    try:
        source = root / "request.json"
        source.write_bytes(b" " * (1024 * 1024 + 1))
        output = root / "report.json"
        assert main(["--input", str(source), "--output", str(output)]) == 2
        assert not output.exists()
        assert "request_too_large" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_request_and_output_aliases(monkeypatch, capsys):
    root = _root("aliases")
    try:
        request = _request(root)
        source = _write_request(root, request)
        _stub(monkeypatch, lambda _payload: {"ok": True})
        assert main(["--input", str(source), "--output", str(source)]) == 2
        request_hardlink = root / "request-link.json"
        os.link(source, request_hardlink)
        assert main(["--input", str(source), "--output", str(request_hardlink)]) == 2
        source_symlink = root / "request-symlink.json"
        source_symlink.symlink_to(source)
        assert main(["--input", str(source_symlink)]) == 2
        report_symlink = root / "report-symlink.json"
        report_symlink.symlink_to(root / "report-target.json")
        assert main(["--input", str(source), "--output", str(report_symlink)]) == 2
        assert not (root / "report-target.json").exists()
        assert capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_request_and_output_aliases_to_store(monkeypatch, capsys):
    root = _root("store-aliases")
    try:
        request = _request(root)
        source = _write_request(root, request)
        _stub(monkeypatch, lambda _payload: {"ok": True})
        store = root / "snapshot-store"
        store_report = store / "report.json"
        assert main(["--input", str(source), "--output", str(store_report)]) == 2
        stored = next(path for path in store.rglob("*") if path.is_file())
        store_link = root / "store-hardlink.json"
        os.link(stored, store_link)
        assert main(["--input", str(source), "--output", str(store_link)]) == 2
        request_link = root / "request-hardlink-to-store.json"
        os.link(stored, request_link)
        assert main(["--input", str(request_link)]) == 2
        report_link = root / "report-symlink-to-store.json"
        report_link.symlink_to(store / "new-report.json")
        assert main(["--input", str(source), "--output", str(report_link)]) == 2
        assert not store_report.exists() and not (store / "new-report.json").exists()
        assert capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_store_symlink_and_preserves_existing_report(monkeypatch, capsys):
    root = _root("store-symlink")
    try:
        request = _request(root)
        source = _write_request(root, request)
        store_link = root / "store-symlink"
        store_link.symlink_to(root / "snapshot-store", target_is_directory=True)
        request["snapshot_ref"]["store"] = str(store_link)
        source.write_text(json.dumps(request), encoding="utf-8")
        _stub(monkeypatch, lambda _payload: pytest.fail("symlink store must be rejected before analysis"))
        assert main(["--input", str(source)]) == 2
        assert "snapshot_store_symlink" in capsys.readouterr().err

        request["snapshot_ref"]["store"] = str(root / "snapshot-store")
        source.write_text(json.dumps(request), encoding="utf-8")
        _stub(monkeypatch, lambda _payload: (_ for _ in ()).throw(ValueError("analysis_failed")))
        report = root / "existing-report.json"
        report.write_text("preserve failed output", encoding="utf-8")
        assert main(["--input", str(source), "--output", str(report)]) == 2
        assert report.read_text() == "preserve failed output"
        assert "analysis_failed" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_snapshot_pin_tamper_without_output(capsys):
    root = _root("pin")
    try:
        request = _request(root)
        request["snapshot_ref"]["pin"] = "0" * 64
        source = _write_request(root, request)
        output = root / "report.json"
        assert main(["--input", str(source), "--output", str(output)]) == 2
        assert not output.exists()
        assert capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)
