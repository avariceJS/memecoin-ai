import hashlib
import json
import os
import shutil
import sys
from pathlib import Path
from types import ModuleType

import pytest

from memecoin_experience.temporal_revision_delta import analyze_artifacts
from memecoin_experience.temporal_revision_delta_cli import main
from memecoin_experience.temporal_revision_delta_fixtures import build_pair


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _request(root):
    return build_pair(root)


def _write_request(root, request):
    path = root / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


def _stub(monkeypatch, analyzer):
    module = ModuleType("memecoin_experience.temporal_revision_delta")
    module.analyze_artifacts = analyzer
    monkeypatch.setitem(sys.modules, module.__name__, module)


def test_cli_reproduces_strict_api_and_preserves_both_stores(tmp_path, capsys):
    root = tmp_path / "consumer"
    root.mkdir()
    request = _request(root)
    source = _write_request(root, request)
    expected = analyze_artifacts(request)
    before = [_tree_hash(root / "before-store"), _tree_hash(root / "after-store")]
    output = root / "report.json"
    assert main(["--input", str(source), "--output", str(output)]) == 0
    assert json.loads(output.read_text()) == expected
    assert output.read_text() == json.dumps(expected, sort_keys=True, separators=(",", ":"),
                                            ensure_ascii=False, allow_nan=False) + "\n"
    assert [_tree_hash(root / "before-store"), _tree_hash(root / "after-store")] == before
    assert capsys.readouterr().err == ""


def test_cli_stdout_is_canonical_and_rejects_bad_revision_shape(tmp_path, capsys):
    root = tmp_path / "stdout"
    root.mkdir()
    request = _request(root)
    source = _write_request(root, request)
    assert main(["--input", str(source)]) == 0
    captured = capsys.readouterr()
    assert captured.out == json.dumps(analyze_artifacts(request), sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, allow_nan=False) + "\n"
    malformed = root / "bad.json"
    malformed.write_text('{"revisions": [], "revisions": []}', encoding="utf-8")
    assert main(["--input", str(malformed), "--output", str(root / "bad-report.json")]) == 2
    assert "duplicate_json_key" in capsys.readouterr().err


def test_cli_preserves_explicit_reversal_order_and_semantics(tmp_path, capsys):
    root = tmp_path / "reversal"
    root.mkdir()
    request = _request(root)
    forward_path = _write_request(root, request)
    reverse = {"revisions": list(reversed(request["revisions"]))}
    reverse_path = root / "reverse.json"
    reverse_path.write_text(json.dumps(reverse), encoding="utf-8")
    expected = analyze_artifacts(reverse)
    output = root / "reverse-report.json"
    assert main(["--input", str(reverse_path), "--output", str(output)]) == 0
    assert json.loads(output.read_text(encoding="utf-8")) == expected
    assert [revision["name"] for revision in expected["revisions"]] == ["after", "before"]
    assert main(["--input", str(forward_path)]) == 0
    assert json.loads(capsys.readouterr().out)["revisions"][0]["name"] == "before"


@pytest.mark.parametrize("raw", [b'{"revisions":[],"revisions":[]}', b'{"revisions":NaN}',
                                   b'{"revisions":1e999}', b"\xff", b"{}"])
def test_cli_rejects_malformed_duplicate_and_nonfinite_json(tmp_path, capsys, raw):
    root = tmp_path / "invalid"
    root.mkdir()
    source = root / "request.json"
    source.write_bytes(raw)
    output = root / "report.json"
    assert main(["--input", str(source), "--output", str(output)]) == 2
    assert not output.exists()
    assert "temporal revision delta CLI:" in capsys.readouterr().err


def test_cli_rejects_oversize_input_and_all_request_output_aliases(tmp_path, capsys):
    root = tmp_path / "aliases"
    root.mkdir()
    request = _request(root)
    source = _write_request(root, request)
    assert main(["--input", str(source), "--output", str(source)]) == 2
    hardlink = root / "request-hardlink.json"
    os.link(source, hardlink)
    assert main(["--input", str(source), "--output", str(hardlink)]) == 2
    symlink = root / "request-symlink.json"
    symlink.symlink_to(source)
    assert main(["--input", str(symlink)]) == 2
    store_output = root / "before-store" / "report.json"
    assert main(["--input", str(source), "--output", str(store_output)]) == 2
    over = root / "large.json"
    over.write_bytes(b" " * (1024 * 1024 + 1))
    assert main(["--input", str(over), "--output", str(root / "large-report.json")]) == 2
    assert not (root / "large-report.json").exists()
    assert capsys.readouterr().err


def test_cli_rejects_snapshot_store_source_aliases(tmp_path, monkeypatch, capsys):
    root = tmp_path / "store-alias"
    root.mkdir()
    request = _request(root)
    store_member = next((root / "before-store").rglob("*"))
    alias = root / "request-store-hardlink.json"
    os.link(store_member, alias)
    _stub(monkeypatch, lambda _payload: pytest.fail("analyzer must not run"))
    assert main(["--input", str(alias), "--output", str(root / "report.json")]) == 2
    assert capsys.readouterr().err


def test_cli_refuses_symlink_output_without_touching_target(tmp_path, monkeypatch, capsys):
    root = tmp_path / "output-link"
    root.mkdir()
    source = _write_request(root, _request(root))
    target = root / "target.json"
    target.write_text("keep", encoding="utf-8")
    link = root / "report-link.json"
    link.symlink_to(target)
    _stub(monkeypatch, lambda _payload: {"ok": True})
    assert main(["--input", str(source), "--output", str(link)]) == 2
    assert target.read_text(encoding="utf-8") == "keep"
    assert capsys.readouterr().err


def test_cli_api_failure_does_not_partially_replace_existing_report(tmp_path, capsys):
    root = tmp_path / "atomic-failure"
    root.mkdir()
    request = _request(root)
    request["revisions"][1]["review"]["decisions"][0]["disposition"] = "excluded"
    source = _write_request(root, request)
    output = root / "report.json"
    output.write_text("previous complete report\n", encoding="utf-8")
    assert main(["--input", str(source), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == "previous complete report\n"
    assert capsys.readouterr().err
