import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from memecoin_experience.temporal_snapshot_cli import main
from temporal_snapshot_consumer_fixture import build_fixture


def _workdir(name):
    path = Path.cwd() / f".temporal-cli-test-{name}"
    shutil.rmtree(path, ignore_errors=True)
    path.mkdir()
    return path


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _stub(monkeypatch, analyzer):
    from types import ModuleType

    module = ModuleType("memecoin_experience.temporal_snapshot_binding")
    module.analyze_artifacts = analyzer
    monkeypatch.setitem(sys.modules, module.__name__, module)


def test_cli_reads_bounded_strict_json_and_calls_strict_entry_point(monkeypatch, capsys):
    root = _workdir("strict")
    try:
        _snapshot, _review, request = build_fixture(root)
        input_path = root / "request.json"
        input_path.write_text(json.dumps(request), encoding="utf-8")
        seen = []
        expected = {"schema": "synthetic-report", "rows": ["train", "test"]}
        _stub(monkeypatch, lambda payload: seen.append(payload) or expected)
        before = _tree_hash(root / "snapshot-store")

        assert main(["--input", str(input_path)]) == 0
        assert json.loads(capsys.readouterr().out) == expected
        output = root / "report.json"
        assert main(["--input", str(input_path), "--output", str(output)]) == 0
        assert json.loads(output.read_text()) == expected
        assert seen == [request, request]
        assert _tree_hash(root / "snapshot-store") == before
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.parametrize(
    "content",
    [
        b'{"snapshot_ref":{},"review":{},"embargo":0,"embargo":0}',
        b'{"snapshot_ref":{},"review":{},"embargo":NaN}',
        b'{"snapshot_ref":{},"review":{},"embargo":1e999}',
        b"\xff",
        b"{}",
    ],
)
def test_cli_rejects_malformed_requests_without_output(monkeypatch, capsys, content):
    root = _workdir("invalid")
    try:
        path = root / "request.json"
        path.write_bytes(content)
        _stub(monkeypatch, lambda _payload: pytest.fail("analyzer must not run"))
        output = root / "report.json"
        assert main(["--input", str(path), "--output", str(output)]) == 2
        assert not output.exists()
        assert "temporal snapshot CLI:" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_oversize_request_without_creating_output(capsys):
    root = _workdir("oversize")
    try:
        path = root / "request.json"
        path.write_bytes(b" " * (1024 * 1024 + 1))
        output = root / "report.json"
        assert main(["--input", str(path), "--output", str(output)]) == 2
        assert not output.exists()
        assert "request_too_large" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_request_and_store_aliases_and_keeps_failed_output(monkeypatch, capsys):
    root = _workdir("aliases")
    try:
        _snapshot, _review, request = build_fixture(root)
        input_path = root / "request.json"
        input_path.write_text(json.dumps(request), encoding="utf-8")
        _stub(monkeypatch, lambda _payload: {"result": "ok"})

        assert main(["--input", str(input_path), "--output", str(input_path)]) == 2
        hardlink = root / "request-hardlink.json"
        os.link(input_path, hardlink)
        assert main(["--input", str(input_path), "--output", str(hardlink)]) == 2
        store_report = root / "snapshot-store" / "report.json"
        assert main(["--input", str(input_path), "--output", str(store_report)]) == 2
        assert not store_report.exists()
        stored_file = next(path for path in (root / "snapshot-store").rglob("*") if path.is_file())
        store_hardlink = root / "store-hardlink.json"
        os.link(stored_file, store_hardlink)
        assert main(["--input", str(input_path), "--output", str(store_hardlink)]) == 2
        assert os.path.samefile(stored_file, store_hardlink)

        existing = root / "existing.json"
        existing.write_text("preserve on analyzer error", encoding="utf-8")
        _stub(monkeypatch, lambda _payload: (_ for _ in ()).throw(ValueError("analysis_failed")))
        assert main(["--input", str(input_path), "--output", str(existing)]) == 2
        assert existing.read_text() == "preserve on analyzer error"
        assert "output_is_input" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_cli_rejects_symlink_output_into_store(monkeypatch, capsys):
    root = _workdir("symlink")
    try:
        _snapshot, _review, request = build_fixture(root)
        input_path = root / "request.json"
        input_path.write_text(json.dumps(request), encoding="utf-8")
        link = root / "report-link.json"
        link.symlink_to(root / "snapshot-store" / "report.json")
        _stub(monkeypatch, lambda _payload: {"result": "ok"})
        assert main(["--input", str(input_path), "--output", str(link)]) == 2
        assert not (root / "snapshot-store" / "report.json").exists()
        assert "output_inside_snapshot_store" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_strict_artifact_cli_is_repeatable_relocatable_and_keeps_stores_unchanged(capsys):
    from memecoin_experience.temporal_snapshot_binding import analyze_artifacts

    first_root = _workdir("real-first")
    second_root = _workdir("real-relocated")
    try:
        _snapshot, _review, request = build_fixture(first_root)
        _snapshot2, _review2, relocated = build_fixture(second_root)
        first_store = first_root / "snapshot-store"
        relocated_store = second_root / "snapshot-store"
        first_before = _tree_hash(first_store)
        relocated_before = _tree_hash(relocated_store)

        expected = analyze_artifacts(request)
        first_request = first_root / "request.json"
        first_request.write_text(json.dumps(request), encoding="utf-8")
        first_output = first_root / "report.json"
        assert main(["--input", str(first_request), "--output", str(first_output)]) == 0
        assert json.loads(first_output.read_text(encoding="utf-8")) == expected
        assert main(["--input", str(first_request), "--output", str(first_output)]) == 0
        assert json.loads(first_output.read_text(encoding="utf-8")) == expected

        relocated_request = second_root / "request.json"
        relocated_request.write_text(json.dumps(relocated), encoding="utf-8")
        relocated_output = second_root / "report.json"
        assert main(["--input", str(relocated_request), "--output", str(relocated_output)]) == 0
        assert json.loads(relocated_output.read_text(encoding="utf-8")) == expected
        pairs = {(item["train_row_id"], item["test_row_id"]) for item in expected["conflicts"]}
        assert pairs == {("synthetic-train", "synthetic-overlap-test")}
        assert ("synthetic-train", "synthetic-touch-test") not in pairs
        assert _tree_hash(first_store) == first_before
        assert _tree_hash(relocated_store) == relocated_before
        assert capsys.readouterr().err == ""
    finally:
        shutil.rmtree(first_root, ignore_errors=True)
        shutil.rmtree(second_root, ignore_errors=True)


def test_strict_artifact_cli_rejects_snapshot_pin_tamper_without_output(capsys):
    root = _workdir("real-tamper")
    try:
        _snapshot, _review, request = build_fixture(root)
        request["snapshot_ref"]["pin"] = "0" * 64
        input_path = root / "tampered-request.json"
        input_path.write_text(json.dumps(request), encoding="utf-8")
        output = root / "report.json"
        assert main(["--input", str(input_path), "--output", str(output)]) == 2
        assert not output.exists()
        assert "temporal snapshot CLI:" in capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)
