"""Public domain module CLI agreement, strict parsing, and write boundary checks."""

import json
import os
import subprocess
import sys

import pytest

from experience_sealed_fixtures import references, review_for, sealed_artifacts, tree_sha256


def _run(*args):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    return subprocess.run([sys.executable, "-m", "memecoin_experience.split_snapshot_binding", *args],
                          capture_output=True, text=True, env=env, check=False)


def test_artifact_api_cli_agree_and_input_stores_remain_read_only(tmp_path):
    from memecoin_experience.split_review import analyze_artifacts
    source, snapshot, *_ = sealed_artifacts(tmp_path / "artifacts")
    request = dict(snapshot_ref=references(source, snapshot), review=review_for(snapshot))
    request_path, output_path = tmp_path / "request.json", tmp_path / "result.json"
    request_path.write_text(json.dumps(request, allow_nan=False))
    before = tree_sha256(source.store), tree_sha256(snapshot.store)
    expected = analyze_artifacts(request)
    stdout = _run("--input", str(request_path))
    assert stdout.returncode == 0, stdout.stderr
    assert json.loads(stdout.stdout) == expected
    file_result = _run("--input", str(request_path), "--output", str(output_path))
    assert file_result.returncode == 0, file_result.stderr
    assert file_result.stdout == ""
    assert json.loads(output_path.read_text()) == expected
    assert (tree_sha256(source.store), tree_sha256(snapshot.store)) == before


def test_cli_rejects_duplicate_and_nonfinite_json(tmp_path):
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('{"snapshot_ref":{},"snapshot_ref":{},"review":{}}')
    result = _run("--input", str(duplicate))
    assert result.returncode == 2 and "duplicate_json_key" in result.stderr
    nonfinite = tmp_path / "nonfinite.json"
    nonfinite.write_text('{"snapshot_ref":{"n":NaN},"review":{}}')
    result = _run("--input", str(nonfinite))
    assert result.returncode == 2 and "nonfinite_json_number" in result.stderr


@pytest.mark.parametrize("store_kind", ["snapshot", "source"])
def test_cli_rejects_output_inside_each_artifact_store_without_changing_contents(tmp_path, store_kind):
    source, snapshot, *_ = sealed_artifacts(tmp_path / "artifacts")
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(dict(snapshot_ref=references(source, snapshot), review=review_for(snapshot))))
    same = _run("--input", str(request_path), "--output", str(request_path))
    assert same.returncode != 0 and "must not overwrite" in same.stderr
    store = snapshot.store if store_kind == "snapshot" else source.store
    output_path = store / "cli-output.json"
    before = tree_sha256(store)
    result = _run("--input", str(request_path), "--output", str(output_path))
    after = tree_sha256(store)
    assert after == before, f"CLI modified the supplied {store_kind} store"
    assert not output_path.exists()
    assert result.returncode == 2, result.stderr
    assert "split_snapshot_binding_output_inside_store" in result.stderr


def test_module_help_is_lazy_and_does_not_import_runtime_or_model_stack():
    result = _run("--help")
    assert result.returncode == 0 and "--input" in result.stdout and "--output" in result.stdout
    code = "import sys; import memecoin_experience.split_snapshot_binding; assert not any(x in sys.modules for x in ('memecoin_experience.storage','memecoin_experience.observations','torch','numpy'))"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    imported = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=False)
    assert imported.returncode == 0, imported.stderr
