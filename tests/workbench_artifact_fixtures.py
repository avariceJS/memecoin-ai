"""Explicit sealed synthetic Source -> sparse Snapshot artifacts for integration tests.

Generation is deliberately an explicit test helper. Importing this module has no
filesystem effects and does not call any model, learning, scoring, or network code.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import struct
from pathlib import Path

from memecoin_experience import observations, sparse
from memecoin_experience.observations import Source
from memecoin_experience.storage import Snapshot, object_path

NS = 10**9
ENTITY = "synthetic/market/fixture"
CUTOFF = 50 * NS
PLAN = {
    "stream": "ticks", "context": 2, "max_history_ns": 40 * NS,
    "lifecycle": [], "lifecycle_origins": False, "relative_features": [],
    "targets": [
        {"name": "return", "kind": "endpoint_log_return", "horizon_ns": 10 * NS, "feature": "price"},
        {"name": "count", "kind": "observed_process_count", "horizon_ns": 10 * NS, "feature": None},
    ],
}
SCHEMA = {
    "version": "market-observations-v1", "role": "train", "availability": "historical_replay",
    "streams": {"ticks": {"process": "synthetic observed ticks; missing bars do not certify inactivity",
        "features": [{"name": "price", "unit": "USD", "modality": "price"}]}},
}

CANDLE_STREAM = "qualified_price_bar"
PROFILES = ("legacy-v1", "candle-context-v1", "candle-volume-context-v1")


def tree_sha256(root):
    """Hash relative paths and bytes, including manifests, without locator dependence."""
    root = Path(root)
    h = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix().encode()
        data = path.read_bytes()
        h.update(len(rel).to_bytes(8, "big")); h.update(rel)
        h.update(len(data).to_bytes(8, "big")); h.update(data)
    return h.hexdigest()


def _evidence(name):
    return hashlib.sha256(name.encode()).hexdigest()


def build_artifact(root, *, include_endpoint=True, role="train", availability="historical_replay"):
    """Publish a real Source and materialize its strict Snapshot; returns explicit refs."""
    root = Path(root)
    source_store, snapshot_store = root / "source", root / "snapshot"
    evidence = [_evidence("fixture-support")]
    events = [(3, 20, "base-revised", 10.0), (3, 25, "base-late-revision", 11.0)]
    if include_endpoint:
        events.append((13, 50, "endpoint", 20.0))
    rows = [dict(kind="enrollment", entity=ENTITY, start_ns=0, end_ns=40*NS,
                 available_ns=0, evidence=evidence)]
    rows += [dict(kind="event", entity=ENTITY, stream="ticks", id=ident,
                  event_ns=t*NS, available_ns=available*NS, values=[value],
                  evidence=[_evidence(ident)]) for t, available, ident, value in events]
    rows.append(dict(kind="support", entity=ENTITY, stream="ticks", start_ns=0,
                     end_ns=40*NS, available_ns=CUTOFF, status="complete", evidence=evidence))
    source_pin = observations.publish(source_store, sorted(rows, key=observations.key),
        schema=dict(SCHEMA, role=role, availability=availability), cutoff=CUTOFF,
        sources=[{"kind": "synthetic", "id": "immutable-fixture"}])
    source = Source(source_store, source_pin, role=role)
    snap = sparse.materialize(source_store, source_pin, snapshot_store, plan=PLAN, role=role, chunk=1)
    snapshot = Snapshot(snapshot_store, snap["snapshot"], expected_schema=sparse.schema(source, PLAN))
    return {"source_store": source_store, "source_pin": source_pin,
            "snapshot_store": snapshot_store, "snapshot_pin": snap["snapshot"],
            "schema": snapshot.schema, "role": role, "cutoff_ns": CUTOFF,
            "row_ids": [r["id"] for r in source.rows() if r["kind"] == "event"],
            "source": source, "snapshot": snapshot}


def copy_and_corrupt(reference, destination, relative_path, replacement):
    """Corrupt an owned copy, never the referenced original store."""
    source = Path(reference)
    destination = Path(destination)
    shutil.copytree(source, destination)
    target = destination / relative_path
    target.write_bytes(replacement)
    return destination


def inspect_snapshot(reference):
    """Read each actual partition and independently validate persisted sample rows."""
    snapshot = Snapshot(reference["snapshot_store"], reference["snapshot_pin"],
                        expected_schema=reference["schema"])
    result = []
    for i in range(len(snapshot.parts)):
        _, rows = snapshot.partition(i)
        result.extend(rows)
    return result


def _candle_contract(profile, role, source_pin, cutoff):
    """Build the exact existing adapter-v1..v4 profile contract for synthetic rows."""
    from memecoin_experience import sparse as domain

    process = "qualified_provider_bar_closes; missing bars do not certify inactivity"
    stream_process = process
    legacy = domain._LEGACY_FEATURES
    morphology = domain._MORPHOLOGY_FEATURES
    context = domain._CONTEXT_FEATURES
    volume = domain._VOLUME_CONTEXT_FEATURES
    if profile == "legacy-v1":
        producer = dict(producer="continuous-observation-adapter-v1",
                         implementation=hashlib.sha256(b"fixture implementation").hexdigest(),
                         numerics=hashlib.sha256(b"fixture numerics").hexdigest())
        features = legacy
        stream_process = process
    elif profile in {"candle-context-v1", "candle-volume-context-v1"}:
        producer_name = "continuous-observation-adapter-v3" if profile == "candle-context-v1" else "continuous-observation-adapter-v4"
        implementation = hashlib.sha256(b"fixture implementation").hexdigest()
        numerics = hashlib.sha256(b"fixture numerics").hexdigest()
        parameters = dict(domain._CONTEXT_PARAMETERS)
        formulas = dict(
            prior_close_log_return=("log(current.close / immediately_preceding_retained.close) only "
                "when immediately_preceding_retained.open == current.open-300s"),
            recent_close_position=("(current.close-min(contributor.low))/(max(contributor.high)-"
                "min(contributor.low)) when range positive"),
            context_count="retained observed contributor count including current",
            context_span_s="latest contributor open minus earliest contributor open",
            context_max_gap_s="maximum consecutive contributor open-time difference; missing for singleton",
            context_contiguous="one iff count>=2 and all consecutive gaps equal 300s; missing for singleton",
            context_ready="one iff count=12 and context_contiguous=1, otherwise zero",
            context_zero_range="one iff count>=2 and max(high)==min(low); missing below count two",
        )
        if profile == "candle-context-v1":
            features = legacy + morphology + context
            profile_record = dict(name=profile, version=1, features=features,
                parameters=parameters,
                revision_selection="geckoterminal/usd/base/5min/first-qualified-receipt",
                formulas=formulas, morphology_rules=domain._MORPHOLOGY_RULES,
                rules=domain._CONTEXT_RULES,
                identity=dict(source_pin=source_pin, cutoff_ns=cutoff,
                    implementation_sha256=implementation, numerics_sha256=numerics))
            stream_process += "; candle-morphology-v1: " + domain._MORPHOLOGY_RULES
            stream_process += "; candle-context-v1: " + domain._CONTEXT_RULES
        else:
            features = legacy + morphology + context + volume
            parameters["min_prior_volume_count"] = 2
            formulas.update(
                prior_volume_count="retained observed contributor count excluding current",
                volume_log1p_delta=("log1p(current.volume_usd) - mean(log1p(prior.volume_usd)); "
                    "missing unless prior_volume_count>=2 and all consecutive gaps through current equal 300s"))
            profile_record = dict(name=profile, version=1, features=features,
                parameters=parameters,
                revision_selection="geckoterminal/usd/base/5min/first-qualified-receipt",
                formulas=formulas, morphology_rules=domain._MORPHOLOGY_RULES,
                rules=domain._CONTEXT_RULES + " " + domain._VOLUME_CONTEXT_RULE,
                identity=dict(source_pin=source_pin, cutoff_ns=cutoff,
                    implementation_sha256=implementation, numerics_sha256=numerics))
            stream_process += "; candle-morphology-v1: " + domain._MORPHOLOGY_RULES
            stream_process += "; candle-context-v1: " + domain._CONTEXT_RULES
            stream_process += "; candle-volume-context-v1: " + domain._VOLUME_CONTEXT_RULE
        producer = dict(producer=producer_name, implementation=implementation,
                        numerics=numerics, profile=profile_record)
    else:
        raise ValueError("fixture_profile")
    schema = dict(version="market-observations-v1", role=role,
        availability="historical_replay",
        streams={CANDLE_STREAM: dict(process=stream_process, features=features)})
    return schema, producer


def _candle_values(profile, history, current):
    """Derive actual supported candle features for the retained interval history."""
    o, high, low, close, volume_value = current
    values = [close, math.log(high / low), math.log(close / o), math.log1p(volume_value)]
    if profile != "legacy-v1":
        span = high - low
        if span == 0:
            values.extend((0.0, 0.0, 0.0, None, 1.0))
        else:
            values.extend(((high - max(o, close)) / span, (min(o, close) - low) / span,
                           (close - o) / span, (close - low) / span, 0.0))
        if profile in {"candle-context-v1", "candle-volume-context-v1"}:
            count = len(history)
            gaps = [300] * (count - 1)
            prior_return = math.log(close / history[-2][1][3]) if count >= 2 else None
            range_low = min(item[1][2] for item in history)
            range_high = max(item[1][1] for item in history)
            if count < 2:
                position = zero_range = None
            elif range_high == range_low:
                position, zero_range = None, 1.0
            else:
                position, zero_range = (close - range_low) / (range_high - range_low), 0.0
            values.extend((prior_return, position, count, 300 * (count - 1),
                           max(gaps) if gaps else None,
                           float(count >= 2) if count >= 2 else None,
                           float(count == 12), zero_range))
            if profile == "candle-volume-context-v1":
                priors = history[:-1]
                delta = None if len(priors) < 2 else math.log1p(volume_value) - math.fsum(
                    math.log1p(item[1][4]) for item in priors) / len(priors)
                values.extend((len(priors), delta))
    return values


def build_candle_artifact(root, *, profile="candle-volume-context-v1", invalid_unselected=False):
    """Publish real profile-qualified Sources and sparse Snapshots for gap/reset cases."""
    if profile not in PROFILES:
        raise ValueError("fixture_profile")
    root = Path(root)
    cutoff = 10_000 * NS
    role = "train"
    continuous_pin = _evidence("synthetic-continuous-candle-source")
    schema, producer = _candle_contract(profile, role, continuous_pin, cutoff)
    segments = {
        "synthetic/market/touching": [(0, 1200), (1200, 2400)],
        "synthetic/market/gapped": [(0, 1200), (1800, 3000)],
    }
    bars = {
        "synthetic/market/touching": [(300, (10., 12., 8., 11., 0.)),
            (600, (11., 13., 9., 12., 8.)), (1500, (12., 14., 10., 13., 0.)),
            (1800, (13., 15., 11., 14., 4.))],
        "synthetic/market/gapped": [(300, (10., 12., 8., 11., 0.)),
            (600, (11., 13., 9., 12., 8.)), (2100, (12., 14., 10., 13., 0.)),
            (2400, (13., 15., 11., 14., 4.))],
    }
    evidence = [_evidence("fixture-support")]
    rows = []
    for entity, intervals in segments.items():
        for start, end in intervals:
            rows.append(dict(kind="enrollment", entity=entity, start_ns=start*NS,
                end_ns=end*NS, available_ns=0, evidence=evidence))
            rows.append(dict(kind="support", entity=entity, stream=CANDLE_STREAM,
                start_ns=start*NS, end_ns=end*NS, available_ns=end*NS,
                status="complete", evidence=evidence))
        for at_s, candle in bars[entity]:
            interval = next((pair for pair in intervals if pair[0] < at_s <= pair[1]), None)
            if interval is None:
                continue
            prior = [(t, value) for t, value in bars[entity]
                     if interval[0] < t <= at_s]
            values = _candle_values(profile, prior, candle)
            rows.append(dict(kind="event", entity=entity, stream=CANDLE_STREAM,
                id=f"bar-{at_s}", event_ns=at_s*NS, available_ns=at_s*NS,
                values=values, evidence=[_evidence(f"{entity}:{at_s}")]))
        if invalid_unselected and entity.endswith("gapped"):
            malformed = [10.0, math.log(2), math.log(1.1), math.log1p(1.0)]
            if profile != "legacy-v1": malformed.extend([0., 0., .1, .5, 0.])
            if profile in {"candle-context-v1", "candle-volume-context-v1"}:
                malformed.extend([None, None, 0, 0, None, None, 0., None])
                if profile == "candle-volume-context-v1": malformed.extend([0, None])
            # Generic Source rows are valid, but strict profile admission must reject
            # the impossible zero contributor count even outside the selected plan.
            rows.append(dict(kind="event", entity=entity, stream=CANDLE_STREAM,
                id="malformed-unselected", event_ns=3200*NS, available_ns=3200*NS,
                values=malformed, evidence=[_evidence("malformed-unselected")]))
    if invalid_unselected:
        # Keep the corruption outside the declared selected interval population.
        segments["synthetic/market/gapped"][-1] = (1800, 2600)
        rows = [row for row in rows if not (
            row["kind"] == "enrollment" and row["entity"].endswith("gapped") and row["start_ns"] == 1800*NS)] + [
            dict(kind="enrollment", entity="synthetic/market/gapped", start_ns=1800*NS,
                 end_ns=2600*NS, available_ns=0, evidence=evidence)]
        rows = [row for row in rows if not (
            row["kind"] == "support" and row["entity"].endswith("gapped") and row["start_ns"] == 1800*NS)] + [
            dict(kind="support", entity="synthetic/market/gapped", stream=CANDLE_STREAM,
                 start_ns=1800*NS, end_ns=2600*NS, available_ns=2600*NS,
                 status="complete", evidence=evidence)]
    source_store, snapshot_store = root / "source", root / "snapshot"
    source_pin = observations.publish(source_store, sorted(rows, key=observations.key),
        schema=schema, cutoff=cutoff,
        sources=[dict(kind="continuous", id="synthetic-candle-source", pin=continuous_pin), producer])
    source = Source(source_store, source_pin, role=role)
    plan = dict(stream=CANDLE_STREAM, context=1, max_history_ns=3600*NS,
        lifecycle=[], lifecycle_origins=False, relative_features=[],
        targets=[dict(name="count", kind="observed_process_count", horizon_ns=300*NS, feature=None)])
    snapshot = None
    snapshot_pin = None
    if not invalid_unselected:
        built = sparse.materialize(source_store, source_pin, snapshot_store, plan=plan, role=role,
            chunk=2, profile=profile)
        snapshot_pin = built["snapshot"]
        snapshot = Snapshot(snapshot_store, snapshot_pin,
            expected_schema=sparse.schema(source, plan))
    return dict(source_store=source_store, source_pin=source_pin,
        snapshot_store=snapshot_store, snapshot_pin=snapshot_pin,
        schema=snapshot.schema if snapshot is not None else None,
        role=role, cutoff_ns=cutoff, profile=profile, source=source, snapshot=snapshot,
        plan=plan, row_ids=[(row["entity"], row["id"]) for row in rows
            if row["kind"] == "event"], invalid_unselected=invalid_unselected)


def inspect_partition_columns(reference):
    """Read exact persisted row metadata and binary x/y cells without model code."""
    snapshot = Snapshot(reference["snapshot_store"], reference["snapshot_pin"],
                        expected_schema=reference["schema"])
    reports = []
    for i in range(len(snapshot.parts)):
        path, rows = snapshot.partition(i)
        feature_count = len(snapshot.schema["features"])
        with (path / "x.f64").open("rb") as stream:
            x = struct.unpack(f"<{len(rows)*feature_count*snapshot.schema['context']}d",
                              stream.read())
        with (path / "y.f64").open("rb") as stream:
            y = struct.unpack(f"<{len(rows)*len(snapshot.schema['targets'])}d", stream.read())
        reports.extend((row, x[j*feature_count:(j+1)*feature_count],
                        y[j*len(snapshot.schema["targets"]):(j+1)*len(snapshot.schema["targets"])])
                       for j, row in enumerate(rows))
    return reports


def build_status_artifact(root):
    """Build real observed, missing_future, and pending endpoint mask controls."""
    root = Path(root)
    cutoff = 50 * NS
    schema = dict(version="market-observations-v1", role="train",
        availability="historical_replay", streams={"ticks": dict(process="synthetic ticks",
            features=[dict(name="price", unit="USD", modality="price")])})
    entity = "synthetic/market/status-masks"
    evidence = [_evidence("status-control")]
    rows = [dict(kind="enrollment", entity=entity, start_ns=0, end_ns=60*NS,
                  available_ns=0, evidence=evidence)]
    for at, price in ((3, 10.), (13, 11.), (45, 12.)):
        rows.append(dict(kind="event", entity=entity, stream="ticks", id=f"event-{at}",
            event_ns=at*NS, available_ns=at*NS, values=[price],
            evidence=[_evidence(f"status-event-{at}")]))
    rows.append(dict(kind="support", entity=entity, stream="ticks", start_ns=0,
        end_ns=60*NS, available_ns=0, status="unknown", evidence=evidence))
    source_store, snapshot_store = root / "source", root / "snapshot"
    source_pin = observations.publish(source_store, sorted(rows, key=observations.key),
        schema=schema, cutoff=cutoff, sources=[dict(kind="synthetic", id="status-masks")])
    plan = dict(stream="ticks", context=1, max_history_ns=60*NS, lifecycle=[],
        lifecycle_origins=False, relative_features=[], targets=[dict(name="return",
            kind="endpoint_log_return", horizon_ns=10*NS, feature="price")])
    built = sparse.materialize(source_store, source_pin, snapshot_store, plan=plan, chunk=2)
    snapshot = Snapshot(snapshot_store, built["snapshot"], expected_schema=sparse.schema(
        Source(source_store, source_pin, role="train"), plan))
    return dict(source_store=source_store, source_pin=source_pin,
        snapshot_store=snapshot_store, snapshot_pin=snapshot.pin,
        schema=snapshot.schema, role="train", cutoff_ns=cutoff, source=Source(
            source_store, source_pin, role="train"), snapshot=snapshot)
