"""Independent regressions for the authenticated sealed observation reader.

The source-review module is intentionally absent at this accepted base. These
tests pin down the consumer contract for the combined implementation candidate;
they must fail clearly until that module is merged.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from memecoin_experience.observations import Source, publish
from test_experience_candle_volume_context import _bars, _qualified_source
from memecoin_experience.observation_adapters import from_continuous

NS = 10**9
CONTEXT = "candle-context-v1"
VOLUME = "candle-volume-context-v1"


def _fixture(tmp_path, *, profile=VOLUME, opens=(300000, 300300, 300600), volumes=(0.0, 8.0, 0.0)):
    pool = "E" * 32
    continuous = _qualified_source(
        tmp_path / "producer",
        [dict(pool=pool, bars=_bars(list(opens), list(volumes)))],
    )
    store = tmp_path / "sealed-observations"
    pin = from_continuous(continuous, store, role="train", profile=profile)
    return store, pin


def _request(store, pin, *, profile=VOLUME, **overrides):
    parameters = dict(
        cutoff_ns=10**18,
        profile=profile,
        entities=None,
        streams=None,
        start_ns=None,
        end_ns=None,
    )
    parameters.update(overrides)
    return dict(
        schema="senses-source-review-request-v1",
        source=dict(store=str(store), pin=pin, role="train"),
        parameters=parameters,
    )


def _file_digest_map(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _rows(store, pin):
    source = Source(store, pin, role="train")
    return source, list(source.rows())


def _content_hash(result):
    body = {key: value for key, value in result.items() if key != "content_sha256"}
    encoded = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _cli(request_path, *arguments):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "memecoin_experience.source_review",
            "--input",
            str(request_path),
            *map(str, arguments),
        ],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
        check=False,
    )


def _contains_mapping(value, expected):
    if isinstance(value, dict):
        if all(key in value and value[key] == item for key, item in expected.items()):
            return True
        return any(_contains_mapping(item, expected) for item in value.values())
    if isinstance(value, list):
        return any(_contains_mapping(item, expected) for item in value)
    return False


def _contains_ordered_sequence(value, expected):
    if isinstance(value, list):
        if value == expected:
            return True
        return any(_contains_ordered_sequence(item, expected) for item in value)
    if isinstance(value, dict):
        return any(_contains_ordered_sequence(item, expected) for item in value.values())
    return False


@pytest.mark.parametrize("profile", [CONTEXT, VOLUME])
def test_authenticated_reader_preserves_profile_and_input_bytes(tmp_path, profile):
    store, pin = _fixture(tmp_path, profile=profile)
    before = _file_digest_map(store)

    from memecoin_experience import source_review

    result = source_review.inspect(_request(store, pin, profile=profile))

    assert result["schema"] == "senses-source-review-v1"
    assert result["verification"]["status"] == "verified"
    assert pin in json.dumps(result["input_pins"], sort_keys=True)
    assert result["details"]
    assert result["limitations"]
    assert result["content_sha256"] == _content_hash(result)
    assert _file_digest_map(store) == before


def test_declaration_analysis_never_authenticates_caller_rows_or_status(tmp_path):
    store, pin = _fixture(tmp_path)
    source, rows = _rows(store, pin)
    from memecoin_experience import source_review

    payload = dict(
        schema="senses-source-review-declared-v1",
        contract=source.schema,
        records=rows,
        parameters=_request(store, pin)["parameters"],
    )
    with pytest.raises(ValueError):
        source_review.analyze(dict(payload, verification={"status": "verified"}))

    result = source_review.analyze(payload)
    assert result["schema"] == "senses-source-review-v1"
    assert result["verification"]["status"] == "declared"
    assert result["content_sha256"] == _content_hash(result)


def test_api_and_real_module_cli_match_deterministically(tmp_path):
    store, pin = _fixture(tmp_path)
    request = _request(store, pin)
    from memecoin_experience import source_review

    api_result = source_review.inspect(request)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request, sort_keys=True))
    first = _cli(request_path)
    second = _cli(request_path)
    assert first.returncode == second.returncode == 0, first.stderr
    assert json.loads(first.stdout) == json.loads(second.stdout) == api_result


def test_manifest_content_pin_role_and_request_mismatches_fail_without_report(tmp_path):
    store, pin = _fixture(tmp_path)
    before = _file_digest_map(store)
    from memecoin_experience import source_review

    for request in (
        dict(_request(store, pin), source=dict(store=str(store), pin=pin, role="research_evaluation")),
        _request(store, pin, cutoff_ns=True),
        _request(store, pin, cutoff_ns=10**18 + 1),
        dict(_request(store, pin), unexpected=True),
    ):
        with pytest.raises((ValueError, TypeError)):
            source_review.inspect(request)

    # A missing source object is an I/O failure at this public boundary, not a
    # malformed-request ValueError. It must not create or change any source data.
    with pytest.raises(OSError):
        source_review.inspect(_request(store, "0" * 64))
    assert _file_digest_map(store) == before

    missing_request = tmp_path / "missing-pin-request.json"
    missing_request.write_text(json.dumps(_request(store, "0" * 64), sort_keys=True))
    missing_cli = _cli(missing_request)
    assert missing_cli.returncode != 0
    assert not missing_cli.stdout.strip()
    assert _file_digest_map(store) == before

    manifest = store / "observation-sources" / f"{pin}.json"
    original = manifest.read_bytes()
    altered_manifest = json.loads(original)
    altered_manifest["binding"]["cutoff_ns"] -= 1
    manifest.write_text(json.dumps(altered_manifest))
    request_path = tmp_path / "tampered-request.json"
    request_path.write_text(json.dumps(_request(store, pin)))
    cli_result = _cli(request_path)
    assert cli_result.returncode != 0
    assert not cli_result.stdout.strip()

    # Restore the manifest, then corrupt a pinned shard to exercise the raw
    # object-byte check independently of the manifest digest.
    manifest.write_bytes(original)
    parts = Source(store, pin, role="train").parts
    shard = store / "objects" / parts[0]["pin"][:2] / parts[0]["pin"]
    facts = shard / "facts.jsonl"
    facts.write_bytes(facts.read_bytes() + b" ")
    with pytest.raises(ValueError):
        source_review.inspect(_request(store, pin))


@pytest.mark.parametrize("bad_kind", ["overlap", "premature_complete", "context", "volume"])
def test_authentication_rejects_source_wide_contradictions_before_filters(tmp_path, bad_kind):
    store, pin = _fixture(tmp_path)
    input_before = _file_digest_map(store)
    original, rows = _rows(store, pin)
    broken = [dict(row, **({"available_ns": 10**18} if row["kind"] == "event" else {})) for row in rows]
    if bad_kind == "overlap":
        support = next(row for row in broken if row["kind"] == "support")
        broken.append(dict(support, start_ns=support["start_ns"] + 1, end_ns=support["end_ns"] + 1))
    elif bad_kind == "premature_complete":
        support = next(row for row in broken if row["kind"] == "support")
        event = next(
            row
            for row in broken
            if row["kind"] == "event"
            and support["start_ns"] <= row["event_ns"] < support["end_ns"]
        )
        support["status"] = "complete"
        support["available_ns"] = support["end_ns"]
        event["available_ns"] = support["end_ns"] + 1
    elif bad_kind in {"context", "volume"}:
        event = next(row for row in broken if row["kind"] == "event")
        names = [item["name"] for item in original.schema["streams"][event["stream"]]["features"]]
        feature = "context_ready" if bad_kind == "context" else "prior_volume_count"
        event["values"][names.index(feature)] = 99

    target = tmp_path / f"broken-{bad_kind}"
    cutoff = 10**18
    # Keep the producer's schema and binding while creating a fresh sealed copy.
    from memecoin_experience.observations import key, publish

    bad_pin = publish(
        target,
        sorted(broken, key=key),
        schema=original.schema,
        cutoff=cutoff,
        sources=original.manifest["binding"]["sources"],
    )

    if bad_kind == "premature_complete":
        # Exercise the underlying source-wide invariant first, then ensure the
        # public reader enforces it before downstream selection can hide rows.
        with pytest.raises(ValueError, match="observation_premature_completeness"):
            Source(target, bad_pin, role="train").index(tmp_path / "invalid-source.sqlite")
    from memecoin_experience import source_review

    request = _request(
        target,
        bad_pin,
        entities=[],
        streams=[],
        start_ns=10**18 - 1,
    )
    with pytest.raises(ValueError):
        source_review.inspect(request)
    assert _file_digest_map(store) == input_before


def test_valid_sparse_singleton_gaps_zero_and_unknown_support_controls(tmp_path):
    store, pin = _fixture(
        tmp_path,
        opens=(300000, 300900),
        volumes=(0.0, 0.0),
    )
    before = _file_digest_map(store)
    from memecoin_experience import source_review

    result = source_review.inspect(_request(store, pin))
    assert result["verification"]["status"] == "verified"
    assert result["support"]
    assert _file_digest_map(store) == before

    source, rows = _rows(store, pin)
    names = [feature["name"] for feature in source.schema["streams"]["qualified_price_bar"]["features"]]
    events = [row for row in rows if row["kind"] == "event"]
    first_values = events[0]["values"]
    assert first_values[names.index("log_volume_usd")] == 0  # observed zero, not missing
    assert first_values[names.index("volume_log1p_delta")] is None  # no prior history
    assert events[1]["values"][names.index("volume_log1p_delta")] is None  # gap reset


def test_true_zero_and_absent_volume_are_distinct_in_valid_profile_rows(tmp_path):
    store, pin = _fixture(tmp_path, opens=(300000,), volumes=(0.0,))
    source, rows = _rows(store, pin)
    names = [feature["name"] for feature in source.schema["streams"]["qualified_price_bar"]["features"]]
    event = next(row for row in rows if row["kind"] == "event")
    values = event["values"]
    assert values[names.index("log_volume_usd")] == 0
    assert values[names.index("prior_volume_count")] == 0
    assert values[names.index("volume_log1p_delta")] is None
    from memecoin_experience import source_review

    result = source_review.inspect(_request(store, pin))
    assert result["verification"]["status"] == "verified"
    # The authenticated report retains the source facts, including their
    # feature order and None-vs-zero distinction, without prescribing where
    # optional detail records live in the response.
    fact_values = dict(zip(names, values, strict=True))
    assert _contains_mapping(result, {"id": event["id"], "values": values})
    assert _contains_mapping(result, {"name": "log_volume_usd"})
    assert _contains_mapping(result, {"name": "volume_log1p_delta"})
    feature_contract = source.schema["streams"][event["stream"]]["features"]
    assert _contains_ordered_sequence(result, feature_contract)
    for feature in feature_contract:
        assert _contains_mapping(result, feature)
    assert fact_values["log_volume_usd"] == 0
    assert fact_values["volume_log1p_delta"] is None
    assert pin in json.dumps(result.get("input_pins"), sort_keys=True)


def test_report_exposes_all_source_support_status_counts_even_when_empty_selected(tmp_path):
    store, pin = _fixture(tmp_path)
    source, rows = _rows(store, pin)
    support = next(row for row in rows if row["kind"] == "support")
    start, end = support["start_ns"], support["end_ns"]
    width = (end - start) // 4
    statuses = ["unknown", "failed", "stopped", "unsupported"]
    rows = [row for row in rows if row["kind"] != "support"]
    for index, status in enumerate(statuses):
        left = start + index * width
        right = end if index == len(statuses) - 1 else start + (index + 1) * width
        rows.append(
            dict(
                support,
                start_ns=left,
                end_ns=right,
                status=status,
            )
        )

    from memecoin_experience.observations import key, publish

    status_store = tmp_path / "support-statuses"
    status_pin = publish(
        status_store,
        sorted(rows, key=key),
        schema=source.schema,
        cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"],
    )
    before = _file_digest_map(status_store)
    from memecoin_experience import source_review

    # Null selectors select every support assertion in this four-status control.
    result = source_review.inspect(_request(status_store, status_pin))
    assert result["verification"]["status"] == "verified"
    counts = result["support"]["support_assertions"]["counts_by_status"]
    for status in ("unknown", "failed", "stopped", "unsupported"):
        assert counts[status]["interval_count"] == 1

    # Empty filters must not masquerade as zero/complete source coverage.
    empty = source_review.inspect(
        _request(status_store, status_pin, entities=[], streams=[])
    )
    assert empty["verification"]["status"] == "verified"
    assertions = empty["support"]["support_assertions"]
    assert assertions["interval_count"] == 0
    assert assertions["status"] == "unknown"
    assert assertions["complete_fraction"] is None
    assert _file_digest_map(status_store) == before


def test_cutoff_retains_late_event_clock_and_expectation_missing_receipt(tmp_path):
    store, pin = _fixture(tmp_path)
    source, rows = _rows(store, pin)
    events = [row for row in rows if row["kind"] == "event"]
    cutoff = events[1]["event_ns"]
    events[0]["available_ns"] = cutoff
    events[1]["available_ns"] = cutoff + 1
    events[2]["available_ns"] = events[2]["event_ns"]
    # The caller declares the one expected interval only. Event facts and the
    # absent receipt timestamp must be derived from the authenticated Source.
    expectations = [
        {
            "id": "one-slot",
            "stream": events[0]["stream"],
            "start_ns": events[0]["event_ns"],
            "end_ns": events[0]["event_ns"] + 1,
            "slot_width_ns": 1,
            "deadline_ns": events[0]["event_ns"] + 2,
        }
    ]
    from memecoin_experience.observations import key, publish

    late_store = tmp_path / "late-event"
    late_pin = publish(
        late_store,
        sorted(rows, key=key),
        schema=source.schema,
        cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"],
    )
    before = _file_digest_map(late_store)
    from memecoin_experience import source_review

    request = _request(late_store, late_pin, cutoff_ns=cutoff)
    request["expectations"] = expectations
    result = source_review.inspect(request)
    assert result["verification"]["status"] == "verified"
    assert _contains_mapping(
        result,
        {
            "id": events[1]["id"],
            "event_ns": events[1]["event_ns"],
            "available_ns": events[1]["available_ns"],
        },
    )
    assert _contains_mapping(
        result,
        {"available_by_cutoff_count": 1, "late_count": 2},
    )
    stream = result["support"]["streams"][events[0]["stream"]]
    assert stream["event_count"] == 3
    assert stream["available_by_cutoff_count"] == 1
    assert stream["late_count"] == 2
    assert stream["denominators"]["availability_event_count"] == 3
    assert stream["denominators"]["feature_cell_count"] == stream["value_count"]
    assert _contains_mapping(
        result,
        {
            "absent_slot_count": 0,
            "missing_receipt_ns_count": 1,
            "usable_slot_count": 0,
        },
    )
    expectation_summary = result["support"]["expectations"]["summary"]
    assert expectation_summary["expected_slot_count"] == 1
    assert expectation_summary["unclassifiable_observation_count"] == 2
    assert expectation_summary["missing_receipt_ns_count"] == 3
    assert expectation_summary["late_availability_count"] == 1
    assert expectation_summary["absent_slot_count"] == 0
    interval_counts = result["support"]["expectations"]["details"]["intervals"][0]
    assert interval_counts["missing_receipt_ns_count"] == 1
    assert interval_counts["late_availability_count"] == 1
    assert expectation_summary["usable_slot_count"] == 0
    assert expectation_summary["usable_fraction"] == 0

    # Malformed expectation shapes must fail via the public CLI before any
    # partial report is written. Its error response stays a bounded one-line
    # diagnostic rather than echoing the request or Source contents.
    malformed_request = _request(late_store, late_pin, cutoff_ns=cutoff)
    malformed_request["expectations"] = [{"id": "incomplete"}]
    malformed_path = tmp_path / "malformed-expectations.json"
    malformed_path.write_text(json.dumps(malformed_request, sort_keys=True))
    malformed_result = _cli(malformed_path)
    assert malformed_result.returncode == 2
    assert malformed_result.stdout == ""
    assert len(malformed_result.stderr.encode("utf-8")) <= 256
    assert _file_digest_map(late_store) == before


def test_cli_rejects_output_aliases_and_allows_deterministic_external_output(tmp_path):
    store, pin = _fixture(tmp_path)
    request = _request(store, pin)
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request, sort_keys=True))
    manifest = store / "observation-sources" / f"{pin}.json"
    parts = Source(store, pin, role="train").parts
    shard = store / "objects" / parts[0]["pin"][:2] / parts[0]["pin"] / "facts.jsonl"
    symlink_alias = tmp_path / "manifest-symlink.json"
    symlink_alias.symlink_to(manifest)
    hardlink_alias = tmp_path / "shard-hardlink.jsonl"
    os.link(shard, hardlink_alias)
    targets = [request_path, manifest, shard, symlink_alias, hardlink_alias]
    before = _file_digest_map(store)

    for target in targets:
        rejected = _cli(request_path, "--output", target)
        assert rejected.returncode != 0
        assert not rejected.stdout.strip()
        assert _file_digest_map(store) == before

    from memecoin_experience import source_review

    api_result = source_review.inspect(request)
    output_path = tmp_path / "external-report.json"
    first = _cli(request_path, "--output", output_path)
    assert first.returncode == 0, first.stderr
    first_bytes = output_path.read_bytes()
    assert json.loads(first_bytes) == api_result
    second = _cli(request_path, "--output", output_path)
    assert second.returncode == 0, second.stderr
    assert output_path.read_bytes() == first_bytes
    assert _file_digest_map(store) == before


def test_valid_source_with_no_selected_events_remains_unknown_not_zero(tmp_path):
    store, pin = _fixture(tmp_path)
    source, rows = _rows(store, pin)
    no_events = [row for row in rows if row["kind"] != "event"]
    from memecoin_experience.observations import key, publish

    empty_store = tmp_path / "valid-no-event-source"
    empty_pin = publish(
        empty_store,
        sorted(no_events, key=key),
        schema=source.schema,
        cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"],
    )
    from memecoin_experience import source_review

    result = source_review.inspect(_request(empty_store, empty_pin))
    assert result["verification"]["status"] == "verified"
    assert result["support"]


def test_missing_module_is_the_expected_accepted_base_failure_shape():
    probe = subprocess.run(
        [sys.executable, "-m", "memecoin_experience.source_review", "--help"],
        cwd=Path(__file__).resolve().parents[1],
        text=True,
        capture_output=True,
        check=False,
    )
    if probe.returncode:
        assert "No module named memecoin_experience.source_review" in probe.stderr
        assert not probe.stdout.strip()
