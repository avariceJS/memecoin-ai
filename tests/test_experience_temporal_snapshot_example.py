import shutil
from pathlib import Path

from memecoin_experience.temporal_snapshot_example import main
from memecoin_experience.storage import Snapshot


def test_example_builds_real_sealed_synthetic_snapshot(capsys):
    directory = Path.cwd() / ".temporal-example-test"
    shutil.rmtree(directory, ignore_errors=True)
    try:
        assert main(["--directory", str(directory)]) == 0
        output = capsys.readouterr().out
        assert "temporal_snapshot_cli --input" in output
        assert "synthetic-train overlaps synthetic-overlap-test" in output
        request = __import__("json").loads((directory / "request.json").read_text())
        snapshot_ref = request["snapshot_ref"]
        snapshot = Snapshot(snapshot_ref["store"], snapshot_ref["pin"])
        assert snapshot.manifest["decisions"] == 3
        assert (directory / "review.json").is_file()
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def test_example_refuses_nonempty_directory_without_changing_contents(capsys):
    directory = Path.cwd() / ".temporal-example-nonempty-test"
    shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir()
    marker = directory / "keep.txt"
    marker.write_text("unrelated", encoding="utf-8")
    try:
        assert main(["--directory", str(directory)]) == 2
        assert marker.read_text() == "unrelated"
        assert "directory_must_be_new_or_empty" in capsys.readouterr().err
    finally:
        shutil.rmtree(directory, ignore_errors=True)
