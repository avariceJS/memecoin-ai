"""Produce reproducible sealed synthetic inputs for two-revision diagnostics.

``build_pair(directory)`` creates two immutable snapshots in a new or empty
directory and returns the strict API request shape. Both revisions use the
same logical row roster and review declarations. The ``after`` revision
changes one persisted target extent while keeping its row identity and review
choices fixed. No temporal comparator is imported here; callers can verify
each request member independently with :mod:`temporal_snapshot_binding`.

``build_unchanged_pair(directory)`` is a separate self/unchanged control whose
two named revisions point to the same sealed snapshot and review. Snapshot
stores contain only synthetic data and can be deleted by the caller after use.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from . import coordinate_samples
from .storage import Snapshot, build


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _row(row_id: str, origin: int, target: tuple[int, int]) -> dict:
    domain_pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    return {
        "id": row_id,
        "pool": "synthetic/temporal-revision-pair",
        "origin": {"domain_pin": domain_pin, "coordinate": origin, "position": []},
        "decision_ns": 1_000 + origin,
        "input_available_ns": 1_100 + origin,
        "availability_mode": "historical_replay",
        "input_dependencies": [{
            "artifact_sha": _sha(f"{row_id}:input"),
            "domain_pin": domain_pin,
            "start_coordinate": origin - 2,
            "end_coordinate_exclusive": origin + 1,
            "available_ns": 1_100 + origin,
        }],
        "values": [[float(origin)]],
        "targets": [1],
        "target_status": ["exact"],
        "target_windows": [{
            "domain_pin": domain_pin,
            "start_coordinate": target[0],
            "end_coordinate_exclusive": target[1],
            "maturity_coordinate_exclusive": target[1],
            "completion_status": "complete",
            "completion_evidence": [_sha(f"{row_id}:target:{target[0]}:{target[1]}")],
            "support_reasons": [],
        }],
        "target_available_ns": [2_000 + target[1]],
        "target_details": [{"synthetic": True}],
        "provenance": [_sha(f"{row_id}:source")],
    }


def _schema() -> dict:
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "synthetic_coordinate", "unit": "slot", "modality": "process"}],
        targets=[{"name": "synthetic_event_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )


def _rows(*, changed: bool) -> list[dict]:
    return [
        _row("synthetic-train", 10, (12, 16)),
        _row("synthetic-test", 14, (16, 18) if not changed else (17, 20)),
        _row("synthetic-control", 22, (24, 27)),
    ]


def _snapshot(store: Path, *, changed: bool) -> Snapshot:
    result = build(
        store,
        _rows(changed=changed),
        sources=[{"kind": "synthetic", "pin": _sha("temporal revision fixture source v1")}],
        cutoff=10_000,
        schema=_schema(),
        chunk=3,
    )
    return Snapshot(store, result["snapshot"])


def _review(snapshot: Snapshot) -> dict:
    row_ids = sorted(
        row["id"]
        for index in range(len(snapshot.parts))
        for row in snapshot.partition(index)[1]
    )
    split_by_row = {
        "synthetic-train": "train",
        "synthetic-test": "test",
        "synthetic-control": "test",
    }
    return {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin, "row_ids": row_ids},
        "decisions": [
            {"row_id": row_id, "group_id": row_id, "disposition": "included", "reason": None}
            for row_id in row_ids
        ],
        "assignments": [
            {"group_id": row_id, "split": split_by_row[row_id]}
            for row_id in row_ids
        ],
        "split_plan": {
            "plan_id": "synthetic-temporal-revision-pair-v1",
            "plan_sha256": _sha("synthetic-temporal-revision-pair-v1"),
            "declared_splits": ["train", "test"],
        },
        "strata": [],
        "row_strata": [],
    }


def _reference(snapshot: Snapshot) -> dict:
    return {"store": str(snapshot.store), "pin": snapshot.pin, "role": "train", "sources": []}


def _prepare_directory(directory: str | Path) -> Path:
    root = Path(directory)
    if root.is_symlink():
        raise ValueError("directory_must_not_be_symlink")
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise ValueError("directory_must_be_new_or_empty")
    else:
        root.mkdir(parents=True)
    return root


def build_pair(directory: str | Path) -> dict:
    """Build before/after sealed inputs with stable review declarations.

    The only authored revision difference is the exact target extent stored for
    ``synthetic-test``. The return value is the exact strict API payload:
    ``{"revisions": [{name, snapshot_ref, review, embargo}, ...]}``.
    """
    root = _prepare_directory(directory)
    before = _snapshot(root / "before-store", changed=False)
    after = _snapshot(root / "after-store", changed=True)
    review_before = _review(before)
    review_after = _review(after)
    return {"revisions": [
        {"name": "before", "snapshot_ref": _reference(before), "review": review_before, "embargo": 0},
        {"name": "after", "snapshot_ref": _reference(after), "review": review_after, "embargo": 0},
    ]}


def build_unchanged_pair(directory: str | Path) -> dict:
    """Build a named self/unchanged control over one authenticated snapshot."""
    root = _prepare_directory(directory)
    snapshot = _snapshot(root / "snapshot-store", changed=False)
    review = _review(snapshot)
    return {"revisions": [
        {"name": "unchanged-before", "snapshot_ref": _reference(snapshot), "review": review, "embargo": 0},
        {"name": "unchanged-after", "snapshot_ref": _reference(snapshot), "review": review, "embargo": 0},
    ]}
