"""Pure membership binding and strict-artifact adapter regression tests."""

import copy
import hashlib
import json

import pytest

from memecoin_experience import split_review, split_snapshot_binding


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def evidence(ids=("r1", "r2", "r3")):
    pin = "a" * 64
    body = {
        "schema": "brain-snapshot-evidence.v1",
        "snapshot": {"snapshot_id": pin, "snapshot_sha256": pin, "row_ids": sorted(ids)},
        "binding": {"role": "research_evaluation", "cutoff_ns": 123},
        "rows": [{"id": row_id, "group_id": "g1" if row_id != "r3" else "g2", "label_status": "available"} for row_id in sorted(ids)],
        "partitions": [], "sources": [],
        "denominators": {"snapshot_rows": len(ids), "snapshot_partitions": 0},
        "limitations": [],
    }
    return {**body, "content_sha256": digest(body)}


def review(ids=("r1", "r2", "r3")):
    pin = "a" * 64
    return {
        "snapshot": {"snapshot_id": pin, "snapshot_sha256": pin, "row_ids": list(ids)},
        "decisions": [
            {"row_id": "r1", "group_id": "g1", "disposition": "included", "reason": None},
            {"row_id": "r2", "group_id": "g1", "disposition": "included", "reason": None},
            {"row_id": "r3", "group_id": "g2", "disposition": "included", "reason": None},
        ],
        "assignments": [{"group_id": "g1", "split": "train"}, {"group_id": "g2", "split": "test"}],
        "split_plan": {"plan_id": "p1", "plan_sha256": "b" * 64, "declared_splits": ["train", "test"]},
        "strata": [{"id": "all", "supported_splits": ["train", "test"]}],
        "row_strata": [{"row_id": row_id, "stratum_id": "all"} for row_id in ids],
    }


def test_binds_verified_membership_and_composes_existing_review():
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": review()})
    assert result["schema"] == "brain-snapshot-split-review.v1"
    assert result["verification"]["snapshot_membership"] == "supplied"
    assert result["row_accounting"]["counts"] == {"assigned": 3, "unassigned": 0, "excluded": 0, "unknown": 0, "snapshot_rows": 3}
    assert result["review"]["status"] == "available"
    assert result["review"]["result"]["schema"] == "brain-split-review.v1"
    assert result["content_sha256"] == digest({k: v for k, v in result.items() if k != "content_sha256"})


@pytest.mark.parametrize("partial", [False, True])
def test_pure_binder_normalizes_unordered_declarations_without_mutating_input(partial):
    ev, rv = evidence(), review()
    if partial:
        rv["decisions"] = rv["decisions"][:2]
        rv["assignments"] = rv["assignments"][:1]
        rv["row_strata"] = rv["row_strata"][:2]
    request = {"snapshot_evidence": ev, "review": rv}
    original = copy.deepcopy(request)
    permuted = copy.deepcopy(request)
    for key in ("decisions", "assignments", "strata", "row_strata"):
        permuted["review"][key].reverse()
    permuted["review"]["snapshot"]["row_ids"].reverse()
    permuted["review"]["split_plan"]["declared_splits"].reverse()
    for stratum in permuted["review"]["strata"]:
        stratum["supported_splits"].reverse()

    first = split_snapshot_binding.analyze(request)
    second = split_snapshot_binding.analyze(permuted)
    assert first == second
    assert first["content_sha256"] == second["content_sha256"]
    assert request == original
    assert sum(first["row_accounting"]["counts"][key] for key in ("assigned", "unassigned", "excluded", "unknown")) == first["row_accounting"]["counts"]["snapshot_rows"]


def test_duplicate_and_extra_declarations_are_retained_stably_and_accounted_conservatively():
    rv = review()
    duplicate_decision = {"row_id": "r1", "group_id": "g1", "disposition": "excluded", "reason": "conflicting"}
    rv["decisions"].append(duplicate_decision)
    rv["decisions"].append({"row_id": "outsider", "group_id": "ghost", "disposition": "included", "reason": None})
    rv["split_plan"]["declared_splits"].append("train")
    rv["strata"][0]["supported_splits"].append("train")
    request = {"snapshot_evidence": evidence(), "review": rv}
    permuted = copy.deepcopy(request)
    for key in ("decisions", "assignments", "strata", "row_strata"):
        permuted["review"][key].reverse()
    permuted["review"]["snapshot"]["row_ids"].reverse()
    permuted["review"]["split_plan"]["declared_splits"].reverse()
    permuted["review"]["strata"][0]["supported_splits"].reverse()

    first = split_snapshot_binding.analyze(request)
    second = split_snapshot_binding.analyze(permuted)
    assert first == second
    assert first["review_declarations"]["decisions"].count(duplicate_decision) == 1
    assert first["review_declarations"]["split_plan"]["declared_splits"].count("train") == 2
    assert first["review_declarations"]["strata"][0]["supported_splits"].count("train") == 2
    assert {"duplicate_decision_row", "extra_decision_row", "duplicate_declared_split", "duplicate_supported_split"} <= set(first["findings"]["incompatibilities"])
    assert first["row_accounting"]["unknown"] == ["r1"]
    assert first["row_accounting"]["counts"]["assigned"] + first["row_accounting"]["counts"]["unassigned"] + first["row_accounting"]["counts"]["excluded"] + first["row_accounting"]["counts"]["unknown"] == 3
    assert first["content_sha256"] == second["content_sha256"]


def test_duplicate_strata_nested_permutations_are_stable_and_remain_incompatible():
    rv = review()
    rv["strata"] = [
        {"id": "all", "supported_splits": ["validation", "test"]},
        {"id": "all", "supported_splits": ["train", "validation"]},
    ]
    request = {"snapshot_evidence": evidence(), "review": rv}
    permuted = copy.deepcopy(request)
    for stratum in permuted["review"]["strata"]:
        stratum["supported_splits"].reverse()
    permuted["review"]["strata"].reverse()

    first = split_snapshot_binding.analyze(request)
    second = split_snapshot_binding.analyze(permuted)
    assert first == second
    assert first["review_declarations"]["strata"] == [
        {"id": "all", "supported_splits": ["test", "validation"]},
        {"id": "all", "supported_splits": ["train", "validation"]},
    ]
    assert len(first["review_declarations"]["strata"]) == 2
    assert "duplicate_stratum_id" in first["findings"]["incompatibilities"]
    assert first["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}
    counts = first["row_accounting"]["counts"]
    assert sum(counts[key] for key in ("assigned", "unassigned", "excluded", "unknown")) == counts["snapshot_rows"]


@pytest.mark.parametrize("bad_review,reason", [
    (None, "split_snapshot_binding_review_snapshot"),
    ([], "split_snapshot_binding_review_snapshot"),
    (1, "split_snapshot_binding_review_snapshot"),
    ({**review(), "decisions": None}, "split_snapshot_binding_review_shape"),
    ({**review(), "strata": {}}, "split_snapshot_binding_review_shape"),
    ({**review(), "split_plan": None}, "split_snapshot_binding_review_split_plan"),
])
def test_pure_binder_rejects_malformed_review_shapes_with_stable_value_error(bad_review, reason):
    with pytest.raises(ValueError, match=reason):
        split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": bad_review})


@pytest.mark.parametrize("bad_request", [[], None, {"review": review()}, {"snapshot_evidence": [], "review": review()}])
def test_pure_binder_rejects_malformed_request_and_evidence_roots(bad_request):
    with pytest.raises(ValueError, match="split_snapshot_binding_(request_keys|evidence_schema)"):
        split_snapshot_binding.analyze(bad_request)


@pytest.mark.parametrize("field,declaration", [
    ("decisions", {"row_id": "r1", "group_id": "g1", "disposition": "included", "extra": float("nan")}),
    ("assignments", {"group_id": "g1", "split": "train", "extra": float("nan")}),
    ("strata", {"id": "all", "supported_splits": ["train", "test"], "extra": float("nan")}),
    ("row_strata", {"row_id": "r1", "stratum_id": "all", "extra": float("nan")}),
])
def test_pure_binder_rejects_non_json_values_in_each_normalized_declaration_collection(field, declaration):
    rv = review()
    rv[field] = [*rv[field], declaration]
    with pytest.raises(ValueError, match="split_snapshot_binding_review_json_value"):
        split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": rv})


def test_partial_decisions_and_unassigned_rows_are_preserved_without_forging_review():
    req = review()
    req["decisions"] = req["decisions"][:2]
    req["assignments"] = [{"group_id": "g1", "split": "train"}]
    req["row_strata"] = req["row_strata"][:2]
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": req})
    assert result["row_accounting"]["unknown"] == ["r3"]
    assert result["row_accounting"]["counts"]["unknown"] == 1
    assert result["review"] == {"status": "unavailable", "reason": "incomplete_decisions"}
    assert result["snapshot_evidence"]["snapshot"]["row_ids"] == ["r1", "r2", "r3"]


def test_group_exclusion_applies_to_entire_group_and_incompatible_extra_declaration_stays_visible():
    req = review()
    req["decisions"][1] = {"row_id": "r2", "group_id": "g1", "disposition": "excluded", "reason": "declared"}
    req["decisions"].append({"row_id": "outsider", "group_id": "ghost", "disposition": "included", "reason": None})
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": req})
    assert result["row_accounting"]["excluded"] == ["r1", "r2"]
    assert "extra_decision_row" in result["findings"]["incompatibilities"]
    assert result["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}
    assert result["snapshot_evidence"]["rows"][0]["id"] == "r1"


@pytest.mark.parametrize("mutation,reason", [
    (lambda ev, rv: rv["snapshot"].update(snapshot_id="c" * 64), "snapshot_pin_mismatch"),
    (lambda ev, rv: rv["snapshot"].update(row_ids=["r1", "r2"]), "snapshot_row_set_mismatch"),
    (lambda ev, rv: ev["rows"].pop(), "evidence_content_hash_mismatch"),
])
def test_rejects_pin_row_set_and_content_hash_mismatch(mutation, reason):
    ev, rv = evidence(), review()
    mutation(ev, rv)
    with pytest.raises(ValueError, match=reason):
        split_snapshot_binding.analyze({"snapshot_evidence": ev, "review": rv})


def test_strict_adapter_calls_reader_and_marks_only_membership_verified(monkeypatch):
    calls = []
    monkeypatch.setitem(__import__("sys").modules, "memecoin_experience.snapshot_evidence", type("Reader", (), {"read": staticmethod(lambda ref: calls.append(ref) or evidence())})())
    result = split_review.analyze_artifacts({"snapshot_ref": {"store": "sealed", "pin": "a" * 64, "role": "research_evaluation", "sources": []}, "review": review()})
    assert calls == [{"store": "sealed", "pin": "a" * 64, "role": "research_evaluation", "sources": []}]
    assert result["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert result["verification"]["decisions"] == "declared"
    assert result["content_sha256"] == digest({k: v for k, v in result.items() if k != "content_sha256"})


def test_strict_artifact_api_result_and_hash_are_permutation_stable(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-permutation")
    request = {"snapshot_ref": references(source, snapshot), "review": review_for(snapshot)}
    permuted = copy.deepcopy(request)
    for key in ("decisions", "assignments", "strata", "row_strata"):
        permuted["review"][key].reverse()
    permuted["review"]["snapshot"]["row_ids"].reverse()
    permuted["review"]["split_plan"]["declared_splits"].reverse()
    for stratum in permuted["review"]["strata"]:
        stratum["supported_splits"].reverse()

    original = copy.deepcopy(request)
    first = split_review.analyze_artifacts(request)
    second = split_review.analyze_artifacts(permuted)
    assert first == second
    assert first["content_sha256"] == second["content_sha256"]
    assert request == original
    counts = first["row_accounting"]["counts"]
    assert counts["assigned"] + counts["unassigned"] + counts["excluded"] + counts["unknown"] == counts["snapshot_rows"]


def test_strict_artifact_api_duplicate_strata_nested_permutations_are_stable(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-duplicate-strata")
    rv = review_for(snapshot)
    rv["strata"] = [
        {"id": "all", "supported_splits": ["validation", "test"]},
        {"id": "all", "supported_splits": ["train", "validation"]},
    ]
    request = {"snapshot_ref": references(source, snapshot), "review": rv}
    permuted = copy.deepcopy(request)
    for stratum in permuted["review"]["strata"]:
        stratum["supported_splits"].reverse()
    permuted["review"]["strata"].reverse()

    original = copy.deepcopy(request)
    first = split_review.analyze_artifacts(request)
    second = split_review.analyze_artifacts(permuted)
    assert first == second
    assert request == original
    assert len(first["review_declarations"]["strata"]) == 2
    assert "duplicate_stratum_id" in first["findings"]["incompatibilities"]
    assert first["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}
    counts = first["row_accounting"]["counts"]
    assert sum(counts[key] for key in ("assigned", "unassigned", "excluded", "unknown")) == counts["snapshot_rows"]


def test_strict_artifact_api_rejects_malformed_review_shape_with_stable_value_error(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-bad-review")
    rv = review_for(snapshot)
    rv["strata"] = None
    with pytest.raises(ValueError, match="split_snapshot_binding_review_shape"):
        split_review.analyze_artifacts({"snapshot_ref": references(source, snapshot), "review": rv})


@pytest.mark.parametrize("bad_assignment", [
    {"group_id": "g1", "split": "train", "unexpected": True},
    {"group_id": "g1", "split": "undeclared"},
    {"group_id": "missing-group", "split": "train"},
])
def test_invalid_assignments_do_not_count_as_assigned_support(bad_assignment):
    req = review()
    req["assignments"] = [bad_assignment, {"group_id": "g2", "split": "test"}]
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": req})
    assert result["binding_status"] == "incompatible_declarations"
    assert result["row_accounting"]["assigned"] == ["r3"]
    assert result["row_accounting"]["unassigned"] == ["r1", "r2"]
    assert result["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}


def test_duplicate_assignment_invalidates_that_groups_support():
    req = review()
    req["assignments"].append({"group_id": "g1", "split": "test"})
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": req})
    assert "duplicate_assignment_group" in result["findings"]["incompatibilities"]
    assert result["row_accounting"]["assigned"] == ["r3"]
    assert result["row_accounting"]["unassigned"] == ["r1", "r2"]


def test_valid_assignment_does_not_hide_a_malformed_declaration_for_same_group():
    req = review()
    req["assignments"].append({"group_id": "g1", "split": "train", "unexpected": True})
    result = split_snapshot_binding.analyze({"snapshot_evidence": evidence(), "review": req})
    assert "invalid_assignment_declaration" in result["findings"]["incompatibilities"]
    assert result["row_accounting"]["assigned"] == ["r3"]
    assert result["row_accounting"]["unassigned"] == ["r1", "r2"]


def test_strict_adapter_preserves_reader_source_identity_and_declaration_disposition(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "sealed")
    request = {"snapshot_ref": references(source, snapshot), "review": review_for(snapshot)}
    request["review"]["assignments"][0]["split"] = "undeclared"
    result = split_review.analyze_artifacts(request)
    identity = result["verification"]["sources"][0]
    assert identity["kind"] == "observations"
    assert identity["pin"] == source.pin
    assert identity["source_pin"] == source.pin
    assert identity["status"] == "verified_artifact_bytes"
    assert result["lineage"]["sources"] == result["verification"]["sources"]
    assert result["lineage"]["snapshot_pin"] == snapshot.pin
    assert result["binding_status"] == "incompatible_declarations"
    assert result["review"]["reason"] == "incompatible_declarations"


@pytest.mark.parametrize("partial", [False, True])
def test_strict_adapter_rejects_unknown_but_declared_split_before_accounting(tmp_path, partial):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / f"unknown-split-{partial}")
    review = review_for(snapshot)
    review["split_plan"] = {
        **review["split_plan"],
        "declared_splits": [*review["split_plan"]["declared_splits"], "mystery"],
    }
    review["assignments"][0]["split"] = "mystery"
    if partial:
        review["decisions"] = review["decisions"][:1]
        review["assignments"] = review["assignments"][:1]
        review["row_strata"] = review["row_strata"][:1]
    with pytest.raises(ValueError, match="split_snapshot_binding_review_split_plan"):
        split_review.analyze_artifacts({"snapshot_ref": references(source, snapshot), "review": review})


def test_strict_adapter_rejects_malformed_split_plan_before_assignment_accounting(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "null-split-plan")
    review = review_for(snapshot)
    review["split_plan"] = None
    with pytest.raises(ValueError, match="split_snapshot_binding_review_split_plan"):
        split_review.analyze_artifacts({"snapshot_ref": references(source, snapshot), "review": review})


def test_strict_sealed_nested_duplicate_declarations_are_order_independent(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-nested-duplicates")
    rv = review_for(snapshot)
    rv["strata"] = [
        {"id": "same", "supported_splits": ["validation", "train", "validation"]},
        {"id": "same", "supported_splits": ["test", "train"]},
    ]
    # review_for shares its module-level plan fixture, so isolate this mutation.
    rv["split_plan"] = copy.deepcopy(rv["split_plan"])
    rv["split_plan"]["declared_splits"].append("train")
    request = {"snapshot_ref": references(source, snapshot), "review": rv}
    permuted = copy.deepcopy(request)
    permuted["review"]["strata"].reverse()
    for stratum in permuted["review"]["strata"]:
        stratum["supported_splits"].reverse()
    permuted["review"]["split_plan"]["declared_splits"].reverse()

    original = copy.deepcopy(request)
    first = split_review.analyze_artifacts(request)
    second = split_review.analyze_artifacts(permuted)
    assert first == second
    assert first["content_sha256"] == second["content_sha256"]
    assert request == original
    declarations = first["review_declarations"]
    assert len(declarations["strata"]) == 2
    assert any(stratum["supported_splits"].count("validation") == 2 for stratum in declarations["strata"])
    assert declarations["split_plan"]["declared_splits"].count("train") == 2
    assert {
        "duplicate_stratum_id", "duplicate_supported_split", "duplicate_declared_split",
    } <= set(first["findings"]["incompatibilities"])
    assert first["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}
    counts = first["row_accounting"]["counts"]
    assert sum(counts[key] for key in ("assigned", "unassigned", "excluded", "unknown")) == counts["snapshot_rows"]


def test_strict_sealed_row_accounting_separates_excluded_from_unassigned(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-excluded-unassigned")
    rv = review_for(snapshot)
    excluded_row = rv["decisions"][0]["row_id"]
    unassigned_row = rv["decisions"][1]["row_id"]
    rv["decisions"][0]["disposition"] = "excluded"
    rv["assignments"] = []

    result = split_review.analyze_artifacts({"snapshot_ref": references(source, snapshot), "review": rv})
    assert result["verification"]["snapshot_membership"] == "strict_reader_verified"
    assert result["row_accounting"]["excluded"] == [excluded_row]
    assert result["row_accounting"]["unassigned"] == [unassigned_row]
    assert result["row_accounting"]["unknown"] == []
    assert result["review"] == {"status": "unavailable", "reason": "incomplete_assignments"}
    counts = result["row_accounting"]["counts"]
    assert counts == {"assigned": 0, "unassigned": 1, "excluded": 1, "unknown": 0, "snapshot_rows": 2}


def test_strict_sealed_invalid_assignment_shape_is_visible_and_not_counted(tmp_path):
    from experience_sealed_fixtures import references, review_for, sealed_artifacts

    source, snapshot, *_ = sealed_artifacts(tmp_path / "strict-invalid-assignment")
    rv = review_for(snapshot)
    rv["assignments"][0]["extra"] = "invalid"
    result = split_review.analyze_artifacts({"snapshot_ref": references(source, snapshot), "review": rv})
    assert "invalid_assignment_declaration" in result["findings"]["incompatibilities"]
    assert result["row_accounting"]["assigned"] == [rv["decisions"][1]["row_id"]]
    assert result["row_accounting"]["unassigned"] == [rv["decisions"][0]["row_id"]]
    assert result["review"] == {"status": "unavailable", "reason": "incompatible_declarations"}


def test_strict_cli_rejects_aliases_into_both_immutable_stores_and_preserves_hardlink(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    from experience_sealed_fixtures import references, review_for, sealed_artifacts, tree_sha256

    source, snapshot, *_ = sealed_artifacts(tmp_path / "sealed")
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"snapshot_ref": references(source, snapshot), "review": review_for(snapshot)}))
    before = tree_sha256(source.store), tree_sha256(snapshot.store)
    source_object = source.store / "objects" / source.pin[:2] / source.pin
    snapshot_object = snapshot.store / "objects" / snapshot.pin[:2] / snapshot.pin
    alias = tmp_path / "snapshot-alias"
    alias.symlink_to(snapshot.store, target_is_directory=True)
    targets = [
        snapshot.store / "result.json",
        snapshot_object / "result.json",
        source.store / "result.json",
        source_object / "result.json",
        alias / "result.json",
        os.path.relpath(snapshot.store / "result.json", Path.cwd()),
    ]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    for target in targets:
        result = subprocess.run([sys.executable, "-m", "memecoin_experience.split_snapshot_binding", "--input", str(request), "--output", str(target)], capture_output=True, text=True, env=env, check=False)
        assert result.returncode == 2, result.stderr
        assert "split_snapshot_binding_output_inside_store" in result.stderr
    assert not (snapshot.store / "result.json").exists()
    assert (tree_sha256(source.store), tree_sha256(snapshot.store)) == before

    linked_output = tmp_path / "hardlink-output.json"
    protected_file = snapshot.store / "manifest.json"
    if not protected_file.exists():
        protected_file = next(path for path in snapshot.store.rglob("*") if path.is_file())
    protected_bytes = protected_file.read_bytes()
    os.link(protected_file, linked_output)
    success = subprocess.run([sys.executable, "-m", "memecoin_experience.split_snapshot_binding", "--input", str(request), "--output", str(linked_output)], capture_output=True, text=True, env=env, check=False)
    assert success.returncode == 0, success.stderr
    assert json.loads(linked_output.read_text()) == split_review.analyze_artifacts(json.loads(request.read_text()))
    assert protected_file.read_bytes() == protected_bytes
    assert (tree_sha256(source.store), tree_sha256(snapshot.store)) == before


def test_strict_cli_help_is_lazy_and_duplicate_json_is_rejected(tmp_path):
    import os
    import subprocess
    import sys

    env = {**os.environ, "PYTHONPATH": os.pathsep.join(("src", os.environ.get("PYTHONPATH", "")))}
    help_result = subprocess.run([sys.executable, "-m", "memecoin_experience.split_snapshot_binding", "--help"], capture_output=True, text=True, env=env)
    assert help_result.returncode == 0
    assert "--input" in help_result.stdout and "--output" in help_result.stdout
    help_text = " ".join(help_result.stdout.split())
    assert "writes JSON to stdout" in help_text
    assert "atomically replaces" in help_text
    assert "resolve inside the snapshot/source stores, including aliases" in help_text
    bad = tmp_path / "bad.json"
    bad.write_text('{"snapshot_ref":{},"snapshot_ref":{},"review":{}}')
    result = subprocess.run([sys.executable, "-m", "memecoin_experience.split_snapshot_binding", "--input", str(bad)], capture_output=True, text=True, env=env)
    assert result.returncode == 2
    assert "duplicate_json_key" in result.stderr
