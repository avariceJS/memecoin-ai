import hashlib
import json
import os
from pathlib import Path

import pytest

from memecoin_experience.temporal_population_delta import analyze_artifacts
from memecoin_experience.temporal_population_delta_cli import main
from memecoin_experience.temporal_population_delta_fixtures import build_pair


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _request(root, shape="turnover"):
    return build_pair(root, shape=shape)


def _write(root, request, name="request.json"):
    path = root / name
    path.write_text(json.dumps(request), encoding="utf-8")
    return path


def test_cli_runs_real_sealed_turnover_and_preserves_stores(tmp_path, capsys):
    root = tmp_path / "journey"
    root.mkdir()
    request = _request(root)
    source = _write(root, request)
    expected = analyze_artifacts(request)
    store_hashes = [_tree_hash(root / name) for name in ("before-store", "after-store")]
    output = root / "report.json"
    assert main(["--input", str(source), "--output", str(output)]) == 0
    encoded = json.dumps(expected, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, allow_nan=False) + "\n"
    assert output.read_text(encoding="utf-8") == encoded
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["schema"] == "brain-snapshot-temporal-population-delta.v1"
    assert report["population"]["entering"] == ["entering-test"]
    assert report["population"]["leaving"] == ["leaving-test"]
    assert report["denominators"]["before"] == 3
    assert report["denominators"]["after"] == 3
    assert [_tree_hash(root / name) for name in ("before-store", "after-store")] == store_hashes
    assert capsys.readouterr().err == ""


def test_cli_stdout_reversal_and_strict_duplicate_json(tmp_path, capsys):
    root = tmp_path / "stdout"
    root.mkdir()
    request = _request(root)
    source = _write(root, request)
    assert main(["--input", str(source)]) == 0
    captured = capsys.readouterr()
    assert captured.out == json.dumps(analyze_artifacts(request), sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, allow_nan=False) + "\n"
    reverse = {"revisions": list(reversed(request["revisions"]))}
    reversed_path = _write(root, reverse, "reverse.json")
    reversed_report = analyze_artifacts(reverse)
    assert main(["--input", str(reversed_path)]) == 0
    output = capsys.readouterr()
    assert json.loads(output.out) == reversed_report
    assert [item["name"] for item in reversed_report["revisions"]] == ["after", "before"]
    malformed = root / "duplicate.json"
    malformed.write_text('{"revisions":[],"revisions":[]}', encoding="utf-8")
    assert main(["--input", str(malformed)]) == 2
    assert "duplicate_json_key" in capsys.readouterr().err


@pytest.mark.parametrize("raw", [b'{"revisions":NaN}', b'{"revisions":1e999}', b"\xff", b"{}"])
def test_cli_rejects_non_strict_json(tmp_path, capsys, raw):
    path = tmp_path / "bad.json"
    path.write_bytes(raw)
    assert main(["--input", str(path)]) == 2
    assert "temporal population delta CLI:" in capsys.readouterr().err


def test_cli_rejects_input_output_and_store_aliases(tmp_path, capsys):
    root = tmp_path / "aliases"
    root.mkdir()
    source = _write(root, _request(root))
    assert main(["--input", str(source), "--output", str(source)]) == 2
    hardlink = root / "hardlink.json"
    os.link(source, hardlink)
    assert main(["--input", str(source), "--output", str(hardlink)]) == 2
    store_output = root / "before-store" / "report.json"
    assert main(["--input", str(source), "--output", str(store_output)]) == 2
    link = root / "input-link.json"
    link.symlink_to(source)
    assert main(["--input", str(link)]) == 2
    assert capsys.readouterr().err


def test_cli_api_failure_does_not_replace_existing_output(tmp_path, capsys):
    root = tmp_path / "failure"
    root.mkdir()
    request = _request(root)
    request["revisions"][1]["review"]["snapshot"]["snapshot_id"] = "0" * 64
    source = _write(root, request)
    output = root / "report.json"
    output.write_text("previous complete report\n", encoding="utf-8")
    assert main(["--input", str(source), "--output", str(output)]) == 2
    assert output.read_text(encoding="utf-8") == "previous complete report\n"
    assert capsys.readouterr().err
