import hashlib
import json
import shutil
from pathlib import Path

from memecoin_experience.temporal_scenario_delta_cli import main as cli_main
from memecoin_experience.temporal_scenario_delta_example import main as example_main
from memecoin_experience.storage import Snapshot


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_example_builds_and_consumes_real_paired_sealed_fixture(capsys):
    root = Path.cwd() / ".temporal-scenario-example-a"
    relocated = Path.cwd() / ".temporal-scenario-example-b"
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(relocated, ignore_errors=True)
    try:
        assert example_main(["--directory", str(root)]) == 0
        example_out = capsys.readouterr().out
        assert "temporal_scenario_delta_cli --input" in example_out
        request = json.loads((root / "request.json").read_text())
        assert set(request) == {"snapshot_ref", "scenarios"}
        assert [item["name"] for item in request["scenarios"]] == ["declared-before", "declared-after"]
        snap = Snapshot(request["snapshot_ref"]["store"], request["snapshot_ref"]["pin"])
        assert snap.manifest["decisions"] == 3
        assert (root / "scenario-a.json").is_file() and (root / "scenario-b.json").is_file()
        store_hash = _tree_hash(root / "snapshot-store")
        expected = json.loads((root / "report.json").read_text())
        assert expected["schema"] == "brain-snapshot-temporal-scenario-delta.v1"
        assert expected["denominators"]["snapshot_rows"] == 3
        assert expected["conflict_changes"]["row_pairs"]["removed"]
        assert cli_main(["--input", str(root / "request.json"), "--output", str(root / "replayed.json")]) == 0
        assert json.loads((root / "replayed.json").read_text()) == expected
        assert _tree_hash(root / "snapshot-store") == store_hash

        assert example_main(["--directory", str(relocated)]) == 0
        capsys.readouterr()
        moved = json.loads((relocated / "report.json").read_text())
        assert moved == expected
        assert _tree_hash(relocated / "snapshot-store") == _tree_hash(root / "snapshot-store")
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(relocated, ignore_errors=True)


def test_example_refuses_nonempty_and_symlink_directories(capsys):
    root = Path.cwd() / ".temporal-scenario-example-nonempty"
    target = Path.cwd() / ".temporal-scenario-example-target"
    link = Path.cwd() / ".temporal-scenario-example-link"
    for path in (root, target, link):
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    root.mkdir()
    marker = root / "keep.txt"
    marker.write_text("unchanged")
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    try:
        assert example_main(["--directory", str(root)]) == 2
        assert marker.read_text() == "unchanged"
        assert example_main(["--directory", str(link)]) == 2
        assert not any(target.iterdir())
        assert capsys.readouterr().err
    finally:
        shutil.rmtree(root, ignore_errors=True)
        link.unlink(missing_ok=True)
        shutil.rmtree(target, ignore_errors=True)
