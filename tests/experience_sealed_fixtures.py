"""Small real sealed artifacts shared by independent snapshot/API/CLI regressions."""

import hashlib
import shutil

from memecoin_experience import observations, sparse
from memecoin_experience.schema import checked_samples
from memecoin_experience.storage import Snapshot

NS = 10**9


def sealed_artifacts(root, *, availability="historical_replay", rows=2):
    entity = "fixture/market/one"
    evidence = hashlib.sha256(b"public-synthetic-support").hexdigest()
    facts = [dict(kind="enrollment", entity=entity, start_ns=0, end_ns=40 * NS,
                  available_ns=0, evidence=[evidence])]
    for index in range(rows):
        facts.append(dict(kind="event", entity=entity, stream="ticks", id=f"event-{index}",
                          event_ns=(3 + 10 * index) * NS, available_ns=(3 + 10 * index) * NS,
                          values=[10.0 + index], evidence=[hashlib.sha256(f"event-{index}".encode()).hexdigest()]))
    facts.append(dict(kind="support", entity=entity, stream="ticks", start_ns=0, end_ns=40 * NS,
                      available_ns=50 * NS, status="complete", evidence=[evidence]))
    source_store = root / "source"
    source_pin = observations.publish(
        source_store, sorted(facts, key=observations.key),
        schema=dict(version="market-observations-v1", role="train", availability=availability,
                    streams={"ticks": dict(process="synthetic ticks", features=[dict(name="price", unit="USD", modality="price")])}),
        cutoff=50 * NS, sources=[dict(synthetic=True)],
    )
    source = observations.Source(source_store, source_pin, role="train")
    plan = dict(stream="ticks", context=1, max_history_ns=40 * NS, lifecycle=[],
                lifecycle_origins=False, relative_features=[],
                targets=[dict(name="return", kind="endpoint_log_return", horizon_ns=5 * NS, feature="price")])
    index = source.index(root / "index.sqlite")
    try:
        produced = list(sparse.samples(index, source, plan))
    finally:
        index.close()
    checked = list(checked_samples(produced, sparse.schema(source, plan), 50 * NS))
    result = sparse.materialize(source.store, source.pin, root / "snapshot", plan=plan, chunk=1)
    snapshot = Snapshot(root / "snapshot", result["snapshot"])
    return source, snapshot, produced, checked


def references(source, snapshot):
    return dict(store=str(snapshot.store), pin=snapshot.pin, role="train", sources=[
        dict(kind="observations", store=str(source.store), pin=source.pin, role="train")])


def review_for(snapshot, *, complete=True):
    from test_experience_split_review_population import PLAN
    ids = sorted(row["id"] for part in range(len(snapshot.parts)) for row in snapshot.partition(part)[1])
    decisions = [dict(row_id=row_id, group_id=f"group-{i}", disposition="included", reason=None)
                 for i, row_id in enumerate(ids)]
    assignments = [dict(group_id=f"group-{i}", split="train") for i, _ in enumerate(ids)]
    if not complete:
        assignments = assignments[:-1]
    return dict(snapshot=dict(snapshot_id=snapshot.pin, snapshot_sha256=snapshot.pin, row_ids=ids),
                decisions=decisions, assignments=assignments, split_plan=PLAN,
                strata=[], row_strata=[])


def tree_sha256(root):
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def relocated(source, snapshot, target):
    new_source, new_snapshot = target / "source", target / "snapshot"
    shutil.copytree(source.store, new_source)
    shutil.copytree(snapshot.store, new_snapshot)
    return observations.Source(new_source, source.pin, role="train"), Snapshot(new_snapshot, snapshot.pin)
