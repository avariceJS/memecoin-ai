import hashlib
import json

from memecoin_experience.temporal_revision_delta import analyze_artifacts
from memecoin_experience.temporal_revision_delta_cli import main as cli_main
from memecoin_experience.temporal_revision_delta_example import main as example_main


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def test_example_produces_two_snapshot_request_and_replayable_report(tmp_path, capsys):
    root = tmp_path / "example"
    assert example_main(["--directory", str(root)]) == 0
    output = capsys.readouterr()
    assert "temporal_revision_delta_cli" in output.out
    request = json.loads((root / "request.json").read_text(encoding="utf-8"))
    assert len(request["revisions"]) == 2
    expected = analyze_artifacts(request)
    report_path = root / "report.json"
    assert json.loads(report_path.read_text(encoding="utf-8")) == expected
    before = [_tree_hash(root / "before-store"), _tree_hash(root / "after-store")]
    replay = root / "replayed-report.json"
    assert cli_main(["--input", str(root / "request.json"), "--output", str(replay)]) == 0
    assert replay.read_bytes() == report_path.read_bytes()
    assert [_tree_hash(root / "before-store"), _tree_hash(root / "after-store")] == before


def test_example_repeated_and_relocated_runs_have_same_semantic_report(tmp_path, capsys):
    first, second, moved = (tmp_path / label for label in ("first", "second", "moved"))
    assert example_main(["--directory", str(first)]) == 0
    capsys.readouterr()
    assert example_main(["--directory", str(second)]) == 0
    capsys.readouterr()
    assert example_main(["--directory", str(moved)]) == 0
    capsys.readouterr()
    reports = [json.loads((root / "report.json").read_text(encoding="utf-8"))
               for root in (first, second, moved)]
    assert [report["content_sha256"] for report in reports].count(reports[0]["content_sha256"]) == 3
    assert reports[0] == reports[1] == reports[2]


def test_example_requires_new_or_empty_non_symlink_directory(tmp_path, capsys):
    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep").write_text("keep", encoding="utf-8")
    assert example_main(["--directory", str(occupied)]) == 2
    assert (occupied / "keep").read_text(encoding="utf-8") == "keep"
    target = tmp_path / "target"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    assert example_main(["--directory", str(link)]) == 2
    assert "directory_must_be_new_or_empty" in capsys.readouterr().err
