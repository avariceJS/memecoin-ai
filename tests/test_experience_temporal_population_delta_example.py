import hashlib
import json
import subprocess
import sys
from pathlib import Path

from memecoin_experience.temporal_population_delta_cli import main as cli_main
from memecoin_experience.temporal_population_delta_example import main as example_main


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_example_builds_conflict_turnover_report_and_cli_replays_exactly(tmp_path, capsys):
    root = tmp_path / "example"
    assert example_main(["--directory", str(root)]) == 0
    printed = capsys.readouterr()
    assert "retained 2; entering 1; leaving 1" in printed.out.lower()
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    report_bytes = (root / "report.json").read_bytes()
    report = json.loads(report_bytes)
    assert report["population"]["retained"] == ["retained-control", "retained-train"]
    assert report["population"]["entering"] == ["entering-test"]
    assert report["population"]["leaving"] == ["leaving-test"]
    assert report["witnesses"]["by_revision"]["before"]["touching_entering_or_leaving"]
    assert report["witnesses"]["by_revision"]["after"]["touching_entering_or_leaving"]
    assert "disappearance or turnover is not conflict resolution" in " ".join(report["limitations"])
    hashes = [_tree_hash(root / name) for name in ("before-store", "after-store")]
    replay = root / "replayed-report.json"
    assert cli_main(["--input", str(root / "request.json"), "--output", str(replay)]) == 0
    assert replay.read_bytes() == report_bytes
    assert [_tree_hash(root / name) for name in ("before-store", "after-store")] == hashes
    assert len(request["revisions"]) == 2
    capsys.readouterr()


def test_example_entrypoint_and_relocated_semantics(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        completed = subprocess.run(
            [sys.executable, "-m", "memecoin_experience.temporal_population_delta_example",
             "--directory", str(root)], cwd=repo, text=True, capture_output=True, check=False)
        assert completed.returncode == 0, completed.stderr
    reports = [json.loads((root / "report.json").read_text(encoding="utf-8")) for root in roots]
    for report in reports:
        assert report["population"] == reports[0]["population"]
        assert report["partitions"] == reports[0]["partitions"]
        assert report["rows"] == reports[0]["rows"]
        assert report["witnesses"] == reports[0]["witnesses"]
        assert report["retained_metadata_changes"] == reports[0]["retained_metadata_changes"]


def test_example_requires_new_or_empty_non_symlink_directory(tmp_path, capsys):
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    keep = occupied / "keep"
    keep.write_text("keep", encoding="utf-8")
    assert example_main(["--directory", str(occupied)]) == 2
    assert keep.read_text(encoding="utf-8") == "keep"
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert example_main(["--directory", str(link)]) == 2
    assert "directory_must_not_be_symlink" in capsys.readouterr().err
