"""Focused synthetic tests for the sealed observation source review API and CLI."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from memecoin_experience import observations, source_review

NS = 10**9
ENTITY = "test/market/source-review"
PYTHON = Path(".runtime/python").resolve()


def _evidence(name: str) -> str:
    return hashlib.sha256(name.encode()).hexdigest()


def _schema() -> dict:
    return {
        "version": "market-observations-v1",
        "role": "train",
        "availability": "historical_replay",
        "streams": {
            "ticks": {
                "process": "synthetic qualified ticks",
                "features": [{"name": "value", "unit": "u", "modality": "m"}],
            }
        },
    }


def _source(tmp_path: Path, *, entities=None, support_rows=None, events=None):
    entities = entities or [ENTITY]
    support_rows = support_rows if support_rows is not None else [
        {"entity": ENTITY, "start_ns": 0, "end_ns": 20 * NS, "available_ns": 20 * NS,
         "status": "complete", "id": "support"}
    ]
    events = events if events is not None else [
        {"entity": ENTITY, "stream": "ticks", "id": "zero", "event_ns": NS,
         "available_ns": 2 * NS, "values": [0]},
        {"entity": ENTITY, "stream": "ticks", "id": "missing", "event_ns": 3 * NS,
         "available_ns": 15 * NS, "values": [None]},
    ]
    rows = []
    for entity in entities:
        rows.append({"kind": "enrollment", "entity": entity, "start_ns": 0, "end_ns": 20 * NS,
                     "available_ns": 0, "evidence": [_evidence(f"enrollment:{entity}")]})
    for index, raw in enumerate(events):
        rows.append({"kind": "event", **raw, "evidence": [_evidence(raw["id"])]})
    for index, raw in enumerate(support_rows):
        support = dict(raw)
        evidence_id = support.pop("id", f"support-{index}")
        rows.append({"kind": "support", "stream": "ticks", **support,
                     "evidence": [_evidence(evidence_id)]})
    pin = observations.publish(
        tmp_path / "store", sorted(rows, key=observations.key), schema=_schema(),
        cutoff=30 * NS, sources=[{"synthetic": True}],
    )
    return tmp_path / "store", pin


def _request(store: Path, pin: str, *, parameters=None):
    return {
        "schema": "senses-source-review-request-v1",
        "source": {"store": str(store), "pin": pin, "role": "train"},
        "parameters": parameters or {
            "cutoff_ns": 5 * NS, "profile": None, "entities": None,
            "streams": None, "start_ns": None, "end_ns": None,
        },
    }


def _store_hashes(store: Path):
    return {
        str(path.relative_to(store)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(store.rglob("*")) if path.is_file()
    }


def _cli(request_path: Path, output: Path | None, tmp_path: Path):
    env = dict(os.environ)
    env.update({"PYTHONPATH": "src", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp_path / "runtime-tmp")})
    Path(env["TMPDIR"]).mkdir(exist_ok=True)
    command = [str(PYTHON), "-m", "memecoin_experience.source_review", "--input", str(request_path)]
    if output is not None:
        command.extend(["--output", str(output)])
    return subprocess.run(command, cwd=Path.cwd(), env=env, text=True, capture_output=True, check=False)


def test_declared_report_preserves_zero_null_cutoff_and_expected_event_with_unknown_receipt():
    schema = _schema()
    records = [
        {"kind": "event", "entity": ENTITY, "available_ns": 2 * NS, "evidence": [_evidence("a")],
         "stream": "ticks", "id": "zero", "event_ns": NS, "values": [0]},
        {"kind": "event", "entity": ENTITY, "available_ns": 8 * NS, "evidence": [_evidence("b")],
         "stream": "ticks", "id": "missing", "event_ns": 3 * NS, "values": [None]},
    ]
    interval = {"id": "slot", "stream": "ticks", "start_ns": NS, "end_ns": 2 * NS,
                "slot_width_ns": NS, "deadline_ns": 4 * NS}
    result = source_review.analyze({
        "schema": "senses-source-review-declared-v1", "contract": schema, "records": records,
        "parameters": {"cutoff_ns": 5 * NS, "profile": None, "entities": None,
                       "streams": None, "start_ns": None, "end_ns": None},
        "expectations": [interval],
    })
    stream = result["support"]["streams"]["ticks"]
    assert result["verification"]["status"] == "declared"
    assert stream["event_count"] == 2
    assert stream["available_by_cutoff_count"] == 1 and stream["late_count"] == 1
    assert stream["missing_value_count"] == 1 and stream["value_count"] == 2
    assert stream["missing_value_fraction"] == 0.5
    assert result["support"]["expectations"]["summary"]["absent_slot_count"] == 0
    assert result["support"]["expectations"]["summary"]["missing_receipt_ns_count"] == 2
    assert result["support"]["expectations"]["details"]["intervals"][0]["missing_receipt_ns_count"] == 1
    assert result["support"]["expectations"]["summary"]["usable_slot_count"] == 0
    assert result["reasons"]["profile_context_eligibility_unknown"] == 1
    assert result["details"]["records"][0]["values"] in ([0], [None])
    assert result == source_review.analyze({
        "schema": "senses-source-review-declared-v1", "contract": schema, "records": records,
        "parameters": {"cutoff_ns": 5 * NS, "profile": None, "entities": None,
                       "streams": None, "start_ns": None, "end_ns": None},
        "expectations": [interval],
    })


def test_inspect_retains_original_rows_missingness_and_raw_vs_logical_pins(tmp_path):
    store, pin = _source(tmp_path)
    before = _store_hashes(store)
    report = source_review.inspect(_request(store, pin))
    after = _store_hashes(store)
    events = [row for row in report["details"]["records"] if row["kind"] == "event"]
    by_id = {row["id"]: row for row in events}
    assert by_id["zero"]["values"] == [0]
    assert by_id["missing"]["values"] == [None]
    assert by_id["zero"]["event_ns"] == NS and by_id["zero"]["available_ns"] == 2 * NS
    assert by_id["zero"]["evidence"] == [_evidence("zero")]
    assert report["details"]["source_identity"]["logical_source_pin"] == pin
    assert len(report["details"]["source_identity"]["manifest_raw_sha256"]) == 64
    assert all(len(shard["facts_jsonl_raw_sha256"]) == 64 for shard in report["details"]["source_identity"]["shards"])
    assert report["support"]["context_eligibility"]["status"] == "unknown"
    assert report["support"]["context_eligibility"]["eligible_count"] is None
    assert report["support"]["volume_eligibility"]["eligible_fraction"] is None
    volume = report["support"]["volume_eligibility"]
    assert volume["denominator_event_count"] == volume["counts"]["unknown"] == 2
    assert volume["counts"]["eligible"] is None
    coverage = report["support"]["support_assertions"]["coverage_by_enrollment_stream"]
    assert coverage["denominator_enrollment_stream_count"] == 1
    assert coverage["complete_count"] == 0 and coverage["coverage"][0]["complete"] is False
    assert "unasserted_gap" in coverage["coverage"][0]["reasons"]
    assert before == after


def test_inspect_rejects_unbound_profile_before_selection(tmp_path):
    store, pin = _source(tmp_path)
    request = _request(store, pin, parameters={
        "cutoff_ns": 5 * NS, "profile": "candle-context-v1", "entities": [],
        "streams": None, "start_ns": None, "end_ns": None,
    })
    with pytest.raises(ValueError, match="observation_profile"):
        source_review.inspect(request)


def test_source_wide_cross_row_validation_precedes_empty_selection(tmp_path):
    unselected = "test/market/source-review-unselected"
    support = [{"entity": unselected, "start_ns": 0, "end_ns": 20 * NS,
                "available_ns": 20 * NS, "status": "complete", "id": "complete"}]
    events = [{"entity": unselected, "stream": "ticks", "id": "late", "event_ns": NS,
               "available_ns": 25 * NS, "values": [1]}]
    store, pin = _source(tmp_path, entities=[unselected], support_rows=support, events=events)
    request = _request(store, pin, parameters={
        "cutoff_ns": 30 * NS, "profile": None, "entities": [ENTITY],
        "streams": None, "start_ns": None, "end_ns": None,
    })
    with pytest.raises(ValueError, match="observation_premature_completeness"):
        source_review.inspect(request)


def test_support_status_counts_keep_late_and_empty_denominators_explicit(tmp_path):
    statuses = ["complete", "unknown", "failed", "stopped", "unsupported"]
    entities = [f"test/market/support-{index}" for index in range(len(statuses))]
    support = [
        {"entity": entity, "start_ns": 0, "end_ns": 20 * NS,
         "available_ns": (20 if status == "complete" else 2) * NS,
         "status": status, "id": f"status-{status}"}
        for entity, status in zip(entities, statuses)
    ]
    store, pin = _source(tmp_path, entities=entities, support_rows=support, events=[])
    result = source_review.inspect(_request(store, pin))
    summary = result["support"]["support_assertions"]
    assert summary["interval_count"] == 5
    assert summary["counts_by_status"]["complete"]["late_count"] == 1
    for status in statuses[1:]:
        assert summary["counts_by_status"][status]["available_by_cutoff_count"] == 1
    assert summary["status"] == "available_assertions"
    assert summary["complete_by_cutoff_count"] == 0
    assert result["support"]["selected_event_count"] == 0
    assert result["support"]["streams"]["ticks"]["available_fraction"] is None


def test_cli_rejects_request_and_manifest_alias_without_mutating_inputs(tmp_path):
    store, pin = _source(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(_request(store, pin)), encoding="utf-8")
    request_bytes = request_path.read_bytes()
    request_hardlink = tmp_path / "request-hardlink.json"
    os.link(request_path, request_hardlink)
    request_symlink = tmp_path / "request-symlink.json"
    request_symlink.symlink_to(request_path)
    store_alias = tmp_path / "store-alias"
    store_alias.symlink_to(store, target_is_directory=True)
    before = _store_hashes(store)
    for output, reason in [
        (request_path, "source_review_output_aliases_request"),
        (request_hardlink, "source_review_output_aliases_request"),
        (request_symlink, "source_review_output_aliases_request"),
        (store / "observation-sources" / f"{pin}.json", "source_review_output_inside_source_store"),
        (store_alias / "new-report.json", "source_review_output_inside_source_store"),
        (store, "source_review_output_is_directory"),
    ]:
        completed = _cli(request_path, output, tmp_path)
        assert completed.returncode != 0 and completed.stdout == ""
        assert reason in completed.stderr
        assert request_path.read_bytes() == request_bytes
        assert _store_hashes(store) == before


def test_cli_rejects_symlink_and_hardlink_shard_aliases_without_mutation(tmp_path):
    store, pin = _source(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(_request(store, pin)), encoding="utf-8")
    facts = next(store.rglob("facts.jsonl"))
    symlink_alias = tmp_path / "facts-symlink.jsonl"
    symlink_alias.symlink_to(facts)
    hardlink_alias = tmp_path / "facts-hardlink.jsonl"
    os.link(facts, hardlink_alias)
    before = _store_hashes(store)
    for output in (symlink_alias, hardlink_alias):
        content = output.read_bytes()
        completed = _cli(request_path, output, tmp_path)
        assert completed.returncode != 0 and completed.stdout == ""
        assert any(reason in completed.stderr for reason in (
            "source_review_output_inside_source_store", "source_review_output_aliases_source_file"
        ))
        assert output.read_bytes() == content
        assert _store_hashes(store) == before


def test_cli_writes_deterministic_external_output_only(tmp_path):
    store, pin = _source(tmp_path)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(_request(store, pin)), encoding="utf-8")
    output = tmp_path / "reports" / "report.json"
    before = _store_hashes(store)
    request_before = request_path.read_bytes()
    first = _cli(request_path, output, tmp_path)
    assert first.returncode == 0 and first.stdout == ""
    output_before = output.read_bytes()
    second = _cli(request_path, output, tmp_path)
    assert second.returncode == 0 and second.stdout == ""
    assert output.read_bytes() == output_before
    assert request_path.read_bytes() == request_before
    assert _store_hashes(store) == before
    report = json.loads(output_before)
    assert report["verification"]["status"] == "verified"
    assert "content_sha256" in report


def test_cli_rejects_boolean_times_duplicate_json_keys_and_unknown_keys(tmp_path):
    store, pin = _source(tmp_path)
    request = _request(store, pin)
    request["parameters"]["cutoff_ns"] = True
    request_path = tmp_path / "bad.json"
    request_path.write_text(json.dumps(request), encoding="utf-8")
    result = _cli(request_path, None, tmp_path)
    assert result.returncode == 2 and result.stdout == ""
    assert "source_review_cutoff" in result.stderr
    request_path.write_text('{"schema":"x","schema":"y"}', encoding="utf-8")
    result = _cli(request_path, None, tmp_path)
    assert result.returncode == 2 and "source_review_duplicate_json_key" in result.stderr
    request_path.write_text(json.dumps({**_request(store, pin), "surprise": 1}), encoding="utf-8")
    result = _cli(request_path, None, tmp_path)
    assert result.returncode == 2 and "source_review_payload" in result.stderr
    malformed = {
        "schema": "senses-source-review-declared-v1", "contract": _schema(),
        "parameters": {"cutoff_ns": 5 * NS, "profile": None, "entities": None,
                       "streams": None, "start_ns": None, "end_ns": None},
        "records": [{"kind": "event", "entity": ENTITY, "available_ns": 2 * NS,
                     "evidence": [_evidence("bad")], "stream": "ticks", "id": "bad",
                     "event_ns": 3 * NS, "values": [0]}],
    }
    with pytest.raises(ValueError, match="observation_event_time"):
        source_review.analyze(malformed)


def test_context_and_volume_eligibility_counts_cover_singleton_gap_reset_and_ready_rows():
    context_names = [
        "context_count", "context_span_s", "context_max_gap_s", "context_contiguous",
        "context_ready", "recent_close_position", "context_zero_range",
        "prior_volume_count", "volume_log1p_delta",
    ]
    definitions = [{"name": name, "unit": "u", "modality": "m"} for name in context_names]
    states = [
        ("singleton-reset", [1, 0, None, None, 0, None, None, 0, None]),
        ("one-prior-reset", [2, 300, 300, 1, 0, 0.5, 0, 1, None]),
        ("gapped-reset", [3, 900, 600, 0, 0, 0.5, 0, 2, None]),
        ("full-ready-window", [12, 3300, 300, 1, 1, 0.5, 0, 11, 0.25]),
    ]
    records = [
        {"kind": "event", "entity": ENTITY, "stream": "qualified_price_bar", "id": identity,
         "event_ns": index, "available_ns": index, "evidence": [_evidence(identity)], "values": values}
        for index, (identity, values) in enumerate(states)
    ]
    schema = {"version": "market-observations-v1", "role": "train", "availability": "historical_replay",
              "streams": {"qualified_price_bar": {"process": "synthetic", "features": definitions}}}
    params = {"cutoff_ns": 10, "profile": "candle-volume-context-v1", "entities": None,
              "streams": None, "start_ns": None, "end_ns": None}
    report = source_review._report([(row, None) for row in records], schema, params,
                                   {"status": "declared"}, [])
    assert report["support"]["context_eligibility"]["status"] == "declared"
    assert report["support"]["volume_eligibility"]["status"] == "declared"
    assert report["details"]["authenticated_profile"] is None
    context = report["support"]["context_eligibility"]
    volume = report["support"]["volume_eligibility"]
    assert context["denominator_event_count"] == 4
    assert context["eligible_count"] == 1 and context["ineligible_count"] == 3
    assert volume["denominator_event_count"] == 4
    assert volume["counts"] == {"eligible": 1, "insufficient_prior": 2, "gapped_history": 1}
    assert [row["id"] for row in report["details"]["records"]] == [state[0] for state in states]
    empty = source_review._report([], schema, params, {"status": "declared"}, [])
    assert empty["support"]["context_eligibility"]["status"] == "no_selected_events"
    assert empty["support"]["context_eligibility"]["eligible_fraction"] is None
    assert empty["support"]["volume_eligibility"]["status"] == "no_selected_events"


def test_empty_selection_does_not_claim_zero_activity_or_complete_support(tmp_path):
    store, pin = _source(tmp_path)
    report = source_review.inspect(_request(store, pin, parameters={
        "cutoff_ns": 5 * NS, "profile": None, "entities": [], "streams": [],
        "start_ns": None, "end_ns": None,
    }))
    assert report["support"]["selected_event_count"] == 0
    support = report["support"]["support_assertions"]
    assert support["status"] == "unknown"
    assert support["interval_count"] == 0
    assert support["complete_fraction"] is None
    coverage = support["coverage_by_enrollment_stream"]
    assert coverage["status"] == "unknown"
    assert coverage["complete_fraction"] is None
    assert report["reasons"]["support_unknown"] == 1


def test_report_identity_excludes_request_and_store_paths(tmp_path):
    store, pin = _source(tmp_path)
    copied = tmp_path / "copied-store"
    import shutil
    shutil.copytree(store, copied)
    first = source_review.inspect(_request(store, pin))
    second = source_review.inspect(_request(copied, pin))
    assert first == second
