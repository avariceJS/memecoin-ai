"""Sealed CLI regressions for impossible candle context states.

The malformed-state tests deliberately fail on baseline 2cd8104 after verifying
successful CLI JSON, readable strict Snapshots and unchanged input stores.
The fixed admission path rejects these states before indexing or output.
"""

import json
import math
import struct
import sys
from pathlib import Path

import pytest

from memecoin_experience import __main__ as experience_cli, observations, sparse
from memecoin_experience import volume_eligibility
from memecoin_experience.storage import Snapshot, file_hash
from test_experience_candle_context_integration import _sparse_plan
from test_experience_candle_volume_context import _bars, _volume_source

NS = 10**9
PROFILES = ("candle-context-v1", "candle-volume-context-v1")
MUTATIONS = ((300600, 15, 1.0), (300600, 16, 1.0), (300000, 10, 0.5))
ADVERSARIAL_MUTATIONS = (
    (300600, 11, 2.5),       # fractional contributor count
    (300000, 12, 300.0),     # impossible singleton span
    (300000, 13, 300.0),     # impossible singleton gap
    (300600, 10, 1.5),       # range-position domain overflow
    (300600, 14, None),      # missing contiguity with multiple contributors
    (300600, 16, None),      # missing range state with multiple contributors
    (300600, 11, 0),
    (300600, 11, 13),
    (300600, 14, 0.5),
    (300600, 14, 2),
    (300600, 15, None),
    (300600, 15, 0.5),
    (300600, 15, 2),
    (300600, 16, -1),
    (300600, 16, 0.5),
    (300600, 16, 2),
    (300600, 10, -0.1),
    (300600, 10, None),
    (300000, 16, 0),
    (300000, 15, 1),
    (300600, 12, 900),       # span cannot exceed two max gaps of 300
    (300600, 13, 600),       # span cannot fit a 600 gap plus another 300
)


def _job(action, payload, path, capsys):
    job = path / (action + ".json")
    job.write_text(json.dumps(payload, sort_keys=True))
    old = sys.argv
    try:
        sys.argv = ["memecoin_experience", action, "--job", str(job)]
        experience_cli.main()
    finally:
        sys.argv = old
    return capsys.readouterr().out


def _hashes(store):
    return {str(p.relative_to(store)): file_hash(p) for p in store.rglob("*") if p.is_file()}


def _rejection_or_baseline_acceptance(tmp_path, capsys, original_store, store, pin,
                                     profile, *, decisions=3):
    """Require semantic rejection; on baseline, verify actual effects before failing."""
    original_before, sealed_before = _hashes(original_store), _hashes(store)
    output = tmp_path / "snapshot"
    try:
        rendered = _job("build-sparse", dict(
            store=str(store), pin=pin, output=str(output), plan=_sparse_plan(),
            profile=profile, chunk=7,
        ), tmp_path, capsys)
    except ValueError as error:
        assert str(error).startswith("volume_eligibility_"), str(error)
        assert capsys.readouterr().out == ""
        assert not output.exists() or not any(output.iterdir())
        if profile == "candle-volume-context-v1":
            with pytest.raises(ValueError) as diagnostic:
                volume_eligibility.inspect(store, pin, role="train")
            assert str(diagnostic.value) == str(error)
        accepted = False
    else:
        receipt = json.loads(rendered)
        source = observations.Source(store, pin, role="train")
        snapshot = Snapshot(output, receipt["snapshot"],
                            expected_schema=sparse.schema(source, _sparse_plan()))
        persisted = _snapshot_rows(snapshot)
        assert receipt["decisions"] == len(persisted) == decisions
        if decisions == 3:
            assert receipt["target_statuses"] == {"observed": 2, "missing_future": 1}
        accepted = True
    assert _hashes(original_store) == original_before
    assert _hashes(store) == sealed_before
    if accepted:
        pytest.fail(f"baseline accepted malformed {profile}; decisions={decisions}; "
                    "strict Snapshot readable; original/resealed stores unchanged")


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("event_s,index,value", MUTATIONS)
def test_cli_rejects_resealed_impossible_context_state(
    tmp_path, capsys, profile, event_s, index, value
):
    """Read real Source rows, alter one state, and reseal with identical lineage."""
    pool = "V" * 32
    bars = _bars([300000, 300300, 300600], [0.0, 0.0, 0.0])
    reference, original_store, original_pin = _volume_source(
        tmp_path / "build", [dict(pool=pool, bars=bars)], profile=profile
    )
    source = observations.Source(original_store, original_pin, role="train")
    original_before = {
        p.relative_to(original_store): file_hash(p)
        for p in Path(original_store).rglob("*") if p.is_file()
    }
    rows = list(source.rows())
    target = next(row for row in rows if row["kind"] == "event" and int(row["id"]) == event_s)
    target["values"][index] = value

    store = tmp_path / "resealed"
    # publish validates the ordinary record envelope, but preserves schema,
    # cutoff, and all source bindings from the original immutable Source.
    bad_pin = observations.publish(
        store, rows, schema=source.schema,
        cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"], chunk=7,
    )
    bad_source = observations.Source(store, bad_pin, role="train")
    assert bad_source.manifest["binding"]["contract"] == source.manifest["binding"]["contract"]
    assert bad_source.manifest["binding"]["cutoff_ns"] == source.manifest["binding"]["cutoff_ns"]
    assert bad_source.manifest["binding"]["sources"] == source.manifest["binding"]["sources"]

    _rejection_or_baseline_acceptance(
        tmp_path, capsys, original_store, store, bad_pin, profile
    )
    assert reference["pin"] in json.dumps(bad_source.manifest["binding"]["sources"])
    assert original_pin != bad_pin
    assert file_hash(Path(original_store) / "observation-sources" / f"{original_pin}.json")
    assert {p.relative_to(original_store): file_hash(p)
            for p in Path(original_store).rglob("*") if p.is_file()} == original_before


@pytest.mark.parametrize("profile", PROFILES)
def test_cli_admits_no_malformed_source_row_omitted_by_downstream_selection(
    tmp_path, capsys, monkeypatch, profile
):
    """Malformed rows outside a consumer's chosen samples still block admission."""
    pool = "O" * 32
    _reference, original_store, original_pin = _volume_source(
        tmp_path / "source", [dict(pool=pool, bars=_bars([300000, 300300, 300600], [0.0] * 3))],
        profile=profile,
    )
    original = observations.Source(original_store, original_pin, role="train")
    rows = list(original.rows())
    target = next(row for row in rows if row["kind"] == "event" and int(row["id"]) == 300600)
    target["values"][15] = 1.0
    store = tmp_path / "resealed-omitted"
    bad_pin = observations.publish(
        store, rows, schema=original.schema,
        cutoff=original.manifest["binding"]["cutoff_ns"],
        sources=original.manifest["binding"]["sources"], chunk=7,
    )
    actual_samples = sparse.samples

    def omit_mutated_origin(db, source, plan, counts=None):
        return (sample for sample in actual_samples(db, source, plan, counts)
                if sample["observation_origin"]["event_ns"] != 300900 * NS)

    monkeypatch.setattr(sparse, "samples", omit_mutated_origin)
    _rejection_or_baseline_acceptance(
        tmp_path, capsys, original_store, store, bad_pin, profile, decisions=2
    )



@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("event_s,index,value", ADVERSARIAL_MUTATIONS)
def test_cli_rejects_adversarial_context_count_gap_readiness_and_missingness(
    tmp_path, capsys, profile, event_s, index, value
):
    """Count, clock-domain, range-domain and missing-state contradictions are rejected."""
    pool = "D" * 32
    _reference, original_store, original_pin = _volume_source(
        tmp_path / "origin", [dict(pool=pool, bars=_bars([300000, 300300, 300600], [0.0] * 3))],
        profile=profile,
    )
    source = observations.Source(original_store, original_pin, role="train")
    rows = list(source.rows())
    target = next(row for row in rows if row["kind"] == "event" and int(row["id"]) == event_s)
    target["values"][index] = value
    store = tmp_path / "resealed-adversarial"
    pin = observations.publish(
        store, rows, schema=source.schema,
        cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"], chunk=7,
    )
    _rejection_or_baseline_acceptance(
        tmp_path, capsys, original_store, store, pin, profile
    )



def _snapshot_rows(snapshot):
    width = len(snapshot.schema["features"])
    rows = []
    for index in range(len(snapshot.parts)):
        part, metadata = snapshot.partition(index)
        tensor = struct.unpack(f"<{len(metadata) * width}d", (part / "x.f64").read_bytes())
        rows.extend((row, tensor[offset * width:(offset + 1) * width])
                    for offset, row in enumerate(metadata))
    return rows


@pytest.mark.parametrize("profile", PROFILES)
def test_valid_context_states_survive_real_sparse_cli(profile, tmp_path, capsys):
    """Valid edge histories retain values, masks, targets and sealed lineage."""
    pool_a, pool_b = "A" * 32, "B" * 32
    ready_opens = [300000 + 300 * index for index in range(12)]
    ready = _bars(ready_opens, [0.0, 8.0, 0.0, 4.0, 0.0, 2.0, 0.0, 1.0, 0.0, 3.0, 0.0, 5.0])
    # An observed zero-range candle remains a valid source row with a defined
    # zero-range state; the later gap resets contiguous readiness naturally.
    flat = list(ready[4])
    flat[2] = flat[3] = flat[4] = flat[1]
    ready[4] = tuple(flat)
    gapped_opens = [300000, 300300, 300900, 301200]
    gapped = [tuple([bar[0], 10.0, 10.0, 10.0, 10.0, bar[5]])
              for bar in _bars(gapped_opens, [0.0, 0.0, 7.0, 0.0])]
    _reference, store, pin = _volume_source(
        tmp_path / "source",
        [dict(pool=pool_a, bars=ready), dict(pool=pool_b, bars=gapped)],
        profile=profile,
    )
    source = observations.Source(store, pin, role="train")
    events = {(row["entity"], int(row["id"])): row for row in source.rows() if row["kind"] == "event"}
    entity_a, entity_b = f"solana/pool/{pool_a}", f"solana/pool/{pool_b}"

    # Singleton, one prior, true zeros, 12-bar readiness, and an observed gap.
    assert events[(entity_a, 300000)]["values"][11] == 1
    assert events[(entity_a, 300000)]["values"][13:17] == [None, None, 0, None]
    if profile.endswith("volume-context-v1"):
        assert events[(entity_a, 300000)]["values"][17:19] == [0, None]
        assert events[(entity_a, 300300)]["values"][17:19] == [1, None]
        assert events[(entity_a, 300600)]["values"][17] == 2
        assert events[(entity_a, 300600)]["values"][18] == pytest.approx(-math.log(3))
    assert events[(entity_a, 303300)]["values"][11] == 12
    assert events[(entity_a, 303300)]["values"][15] == 1
    assert events[(entity_a, 301200)]["values"][8] == 1
    assert events[(entity_b, 300300)]["values"][8] == 1
    assert events[(entity_b, 300900)]["values"][11] == 3
    assert events[(entity_b, 300900)]["values"][13] == 600
    assert events[(entity_b, 300900)]["values"][14:16] == [0, 0]
    assert events[(entity_b, 301200)]["values"][11] == 4
    assert events[(entity_b, 301200)]["values"][14:16] == [0, 0]  # the gap prevents readiness
    assert events[(entity_b, 301200)]["values"][9] == 0  # latest gap is contiguous
    assert events[(entity_b, 301200)]["values"][10] is None
    assert events[(entity_b, 301200)]["values"][16] == 1
    before = _hashes(store)

    output = tmp_path / "snapshot"
    rendered = _job("build-sparse", dict(
        store=str(store), pin=pin, output=str(output), plan=_sparse_plan(),
        profile=profile, chunk=7,
    ), tmp_path, capsys)
    receipt = json.loads(rendered)
    snapshot = Snapshot(output, receipt["snapshot"], expected_schema=sparse.schema(source, _sparse_plan()))
    assert snapshot.schema["availability"] == "historical_replay"
    assert receipt["decisions"] == 16
    assert receipt["target_statuses"] == {"observed": 13, "missing_future": 3}
    assert {"kind": "observations", "pin": pin} in snapshot.manifest["binding"]["sources"]
    assert snapshot.manifest["binding"]["selection"]["observation_profile"]["source_pin"] == pin
    assert snapshot.manifest["binding"]["selection"]["observation_profile"]["continuous_source_pin"] == _reference["pin"]
    assert [item["name"] for item in source.schema["streams"]["qualified_price_bar"]["features"]] == [
        "close_usd", "log_high_low", "log_close_open", "log_volume_usd",
        "upper_wick_fraction", "lower_wick_fraction", "signed_body_fraction",
        "close_position", "zero_range", "prior_close_log_return",
        "recent_close_position", "context_count", "context_span_s",
        "context_max_gap_s", "context_contiguous", "context_ready",
        "context_zero_range",
    ] + (["prior_volume_count", "volume_log1p_delta"] if profile.endswith("volume-context-v1") else [])
    assert [(item["name"], item["unit"]) for item in source.schema["streams"]["qualified_price_bar"]["features"]][10:17] == [
        ("recent_close_position", "fraction_of_observed_range"),
        ("context_count", "observed_bar_count"), ("context_span_s", "seconds"),
        ("context_max_gap_s", "seconds"), ("context_contiguous", "indicator"),
        ("context_ready", "indicator"), ("context_zero_range", "indicator"),
    ]
    materialized = _snapshot_rows(snapshot)
    assert len(materialized) == receipt["decisions"]
    assert all(row["input_dependencies"] for row, _values in materialized)
    assert all(row["decision_ns"] == row["observation_origin"]["event_ns"] for row, _values in materialized)
    assert {tuple(row["target_status"]) for row, _values in materialized} == {("observed",), ("missing_future",)}
    by_origin = {(row["pool"], row["observation_origin"]["event_ns"]): (row, values)
                 for row, values in materialized}
    first, _first_x = by_origin[entity_a, 300300 * NS]
    source_by_event = {(row["entity"], row["event_ns"]): row for row in source.rows() if row["kind"] == "event"}
    for row, values in materialized:
        fact = source_by_event[(row["pool"], row["observation_origin"]["event_ns"])]
        assert row["input_available_ns"] == fact["available_ns"]
        assert set(fact["evidence"]) <= {d["artifact_sha"] for d in row["input_dependencies"]}
        for index, (actual, original) in enumerate(zip(values[:len(fact["values"])], fact["values"], strict=True)):
            assert (math.isnan(actual) if original is None else actual == original), (
                row["observation_origin"]["event_ns"], index, actual, original
            )
    assert first["target_status"] == ["observed"]
    assert first["target_details"][0]["reason"] == "exact_observed_endpoint"
    assert by_origin[entity_a, 303600 * NS][0]["target_status"] == ["missing_future"]
    assert by_origin[entity_b, 301500 * NS][0]["target_status"] == ["missing_future"]
    _assert_exact_targets(snapshot, source)
    # Explicit admission changes selection binding, not consumer metadata/tensors.
    default_output = tmp_path / "default-snapshot"
    default_receipt = json.loads(_job("build-sparse", dict(
        store=str(store), pin=pin, output=str(default_output), plan=_sparse_plan(), chunk=7,
    ), tmp_path, capsys))
    default = Snapshot(default_output, default_receipt["snapshot"], expected_schema=snapshot.schema)
    for index in range(len(snapshot.parts)):
        explicit_part, explicit_rows = snapshot.partition(index)
        default_part, default_rows = default.partition(index)
        assert explicit_rows == default_rows
        for name in ("x.f64", "y.f64"):
            assert (explicit_part / name).read_bytes() == (default_part / name).read_bytes()
    assert _hashes(store) == before


def _assert_exact_targets(snapshot, source):
    facts = {(r["entity"], r["event_ns"]): r for r in source.rows() if r["kind"] == "event"}
    ends = {r["entity"]: r["end_ns"] for r in source.rows() if r["kind"] == "enrollment"}
    for index in range(len(snapshot.parts)):
        part, rows = snapshot.partition(index)
        ys = struct.unpack(f"<{len(rows)}d", (part / "y.f64").read_bytes())
        for row, y in zip(rows, ys, strict=True):
            key = row["pool"], row["decision_ns"]
            endpoint = facts.get((key[0], key[1] + 300 * NS))
            if endpoint is None:
                expected_status = "censored" if key[1] + 300 * NS >= ends[key[0]] else "missing_future"
                assert row["target_status"] == [expected_status]
                assert math.isnan(y)
            else:
                assert row["target_status"] == ["observed"]
                assert y == math.log(endpoint["values"][0] / facts[key]["values"][0])
                assert row["target_details"][0]["reason"] == "exact_observed_endpoint"


@pytest.mark.parametrize("profile", PROFILES)
def test_touching_intervals_reset_shared_context_in_cli_snapshot(tmp_path, capsys, profile):
    left, right = "L" * 32, "R" * 32
    opens = [300000, 300300, 300600, 300900]
    _, store, pin = _volume_source(
        tmp_path / "source", [dict(pool=p, bars=_bars(opens, [0.0] * 4)) for p in (left, right)],
        profile=profile, end_s=301200,
        intervals={left: [[300000, 300600], [300600, 301200]], right: [[300000, 301200]]},
    )
    source = observations.Source(store, pin, role="train")
    facts = {(r["entity"], int(r["id"])): r for r in source.rows() if r["kind"] == "event"}
    reset = facts[f"solana/pool/{left}", 300600]["values"]
    continuing = facts[f"solana/pool/{right}", 300600]["values"]
    assert reset[9:17] == [None, None, 1, 0, None, None, 0, None]
    assert continuing[11:17] == [3, 600, 300, 1, 0, 0]
    if profile == "candle-volume-context-v1":
        assert reset[17:19] == [0, None]
        assert continuing[17:19] == [2, 0.0]
    before = _hashes(store)
    output = tmp_path / "snapshot"
    receipt = json.loads(_job("build-sparse", dict(
        store=str(store), pin=pin, output=str(output), plan=_sparse_plan(), profile=profile, chunk=7,
    ), tmp_path, capsys))
    snapshot = Snapshot(output, receipt["snapshot"], expected_schema=sparse.schema(source, _sparse_plan()))
    assert receipt["decisions"] == 8
    for row, values in _snapshot_rows(snapshot):
        fact = facts[row["pool"], row["observation_origin"]["event_ns"] // NS - 300]
        assert row["input_available_ns"] == fact["available_ns"]
        assert row["input_dependencies"]
        for actual, expected in zip(values, fact["values"]):
            assert math.isnan(actual) if expected is None else actual == expected
    _assert_exact_targets(snapshot, source)
    assert _hashes(store) == before


@pytest.mark.parametrize("profile", PROFILES)
@pytest.mark.parametrize("gapped", [False, True])
def test_full_window_readiness_is_exact_for_contiguous_and_gapped_history(
    tmp_path, capsys, profile, gapped
):
    opens = [300000 + 300 * index for index in range(12)]
    if gapped:
        opens[-1] += 300
    _, original_store, original_pin = _volume_source(
        tmp_path / "origin", [dict(pool="W" * 32, bars=_bars(opens, [0.0] * 12))],
        profile=profile,
    )
    source = observations.Source(original_store, original_pin, role="train")
    rows = list(source.rows())
    last = next(r for r in rows if r["kind"] == "event" and int(r["id"]) == opens[-1])
    assert last["values"][11] == 12
    assert last["values"][14:16] == [int(not gapped), int(not gapped)]
    output = tmp_path / "valid-snapshot"
    receipt = json.loads(_job("build-sparse", dict(
        store=str(original_store), pin=original_pin, output=str(output),
        plan=_sparse_plan(), profile=profile, chunk=7,
    ), tmp_path, capsys))
    snapshot = Snapshot(output, receipt["snapshot"], expected_schema=sparse.schema(source, _sparse_plan()))
    assert receipt["decisions"] == 12
    _assert_exact_targets(snapshot, source)
    last["values"][15] = int(gapped)
    store = tmp_path / "resealed"
    pin = observations.publish(
        store, rows, schema=source.schema, cutoff=source.manifest["binding"]["cutoff_ns"],
        sources=source.manifest["binding"]["sources"], chunk=7,
    )
    _rejection_or_baseline_acceptance(
        tmp_path, capsys, original_store, store, pin, profile, decisions=12
    )
