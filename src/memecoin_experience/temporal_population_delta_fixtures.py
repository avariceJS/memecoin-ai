"""Build real sealed synthetic inputs for temporal population comparisons.

``build_pair(directory, shape=...)`` returns the exact two-revision API request
shape, without importing a temporal population comparator. Each side's review
is tied to that side's actual pin and roster. Supported shapes are ``turnover``
(default), ``equal_roster``, ``reversal_ready``, ``disjoint``, ``partial``,
``unknown``, ``excluded``, and ``unassigned``. ``empty`` is deliberately
rejected: native ``storage.build`` cannot seal zero input rows.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from . import coordinate_samples, temporal_snapshot_binding
from .storage import Snapshot, build


def _sha(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _row(row_id: str, *, start: int, end: int, target: tuple[int, int], status: str = "exact") -> dict:
    domain_pin = coordinate_samples.digest(coordinate_samples.SLOT_DOMAIN)
    exact = status == "exact"
    origin = max(end - 1, target[0] - 1)
    return {
        "id": row_id, "pool": "synthetic/temporal-population-delta",
        "origin": {"domain_pin": domain_pin, "coordinate": origin, "position": []},
        "decision_ns": 1_000 + origin, "input_available_ns": 1_100 + origin,
        "availability_mode": "historical_replay",
        "input_dependencies": [{"artifact_sha": _sha(f"{row_id}:input:{start}:{end}"),
                                "domain_pin": domain_pin, "start_coordinate": start,
                                "end_coordinate_exclusive": end, "available_ns": 1_100 + origin}],
        "values": [[float(origin)]], "targets": [1 if exact else None],
        "target_status": [status],
        "target_windows": [{"domain_pin": domain_pin, "start_coordinate": target[0],
                             "end_coordinate_exclusive": target[1],
                             "maturity_coordinate_exclusive": target[1],
                             "completion_status": "complete" if exact else "unknown",
                             "completion_evidence": [_sha(f"{row_id}:target:{target}")] if exact else [],
                             "support_reasons": [] if exact else ["synthetic_pending_support"]}],
        "target_available_ns": [2_000 + target[1] if exact else None],
        "target_details": [{"synthetic": True}], "provenance": [_sha(f"{row_id}:source")],
    }


def _schema() -> dict:
    return coordinate_samples.schema(
        context=1,
        features=[{"name": "synthetic_coordinate", "unit": "slot", "modality": "process"}],
        targets=[{"name": "synthetic_event_count", "unit": "events", "kind": "observed_process_count@1slots"}],
        availability="historical_replay",
    )


def _rows(shape: str, side: str) -> tuple[list[dict], dict[str, str], str | None]:
    # Identical shared intervals on opposite review roles make real conflict
    # witnesses at the entrant/leaver endpoints.
    if shape in {"turnover", "reversal_ready"}:
        common_end = 3 if side == "before" else 2
        rows = [_row("retained-train", start=0, end=common_end, target=(20, 22)),
                _row("leaving-test" if side == "before" else "entering-test",
                     start=1, end=4, target=(24, 26))]
        if side == "before":
            rows.append(_row("retained-control", start=8, end=10, target=(30, 32)))
        else:
            rows.append(_row("retained-control", start=8, end=10, target=(30, 32)))
        splits = {"retained-train": "train", "retained-control": "test",
                  "leaving-test": "test", "entering-test": "test"}
        return rows, splits, None
    if shape == "equal_roster":
        return ([ _row("retained-train", start=0, end=3 if side == "before" else 2, target=(20, 22)),
                  _row("retained-test", start=1, end=4, target=(24, 26))],
                {"retained-train": "train", "retained-test": "test"}, None)
    if shape == "disjoint":
        ids = ("before-only",) if side == "before" else ("after-only",)
        return ([_row(ids[0], start=1, end=3, target=(10, 12))], {ids[0]: "train"}, None)
    if shape == "partial":
        return ([ _row("known-train", start=0, end=3, target=(20, 22)),
                  _row("pending-test", start=1, end=4, target=(24, 26), status="pending")],
                {"known-train": "train", "pending-test": "test"}, None)
    if shape == "unknown":
        return ([_row("undeclared-row", start=1, end=3, target=(10, 12))], {}, "unknown")
    if shape == "excluded":
        return ([_row("excluded-row", start=1, end=3, target=(10, 12))], {"excluded-row": "train"}, "excluded")
    if shape == "unassigned":
        return ([_row("unassigned-row", start=1, end=3, target=(10, 12))], {}, "unassigned")
    raise ValueError("temporal_population_delta_fixture_shape")


def _review(snapshot: Snapshot, splits: dict[str, str], disposition: str | None) -> dict:
    row_ids = sorted(row["id"] for index in range(len(snapshot.parts))
                     for row in snapshot.partition(index)[1])
    decisions = []
    assignments = []
    for row_id in row_ids:
        if disposition == "unknown":
            continue
        state = "excluded" if disposition == "excluded" else "included"
        decisions.append({"row_id": row_id, "group_id": row_id, "disposition": state,
                          "reason": "synthetic_exclusion" if state == "excluded" else None})
        if row_id in splits and disposition != "unassigned":
            assignments.append({"group_id": row_id, "split": splits[row_id]})
    return {
        "snapshot": {"snapshot_id": snapshot.pin, "snapshot_sha256": snapshot.pin, "row_ids": row_ids},
        "decisions": decisions, "assignments": assignments,
        "split_plan": {"plan_id": "synthetic-temporal-population-delta-v1",
                       "plan_sha256": _sha("synthetic-temporal-population-delta-v1"),
                       "declared_splits": ["train", "test"]},
        "strata": [], "row_strata": [],
    }


def _reference(snapshot: Snapshot) -> dict:
    return {"store": str(snapshot.store), "pin": snapshot.pin, "role": "train", "sources": []}


def _prepare(directory: str | Path) -> Path:
    root = Path(directory)
    if root.is_symlink():
        raise ValueError("directory_must_not_be_symlink")
    if root.exists():
        if not root.is_dir() or any(root.iterdir()):
            raise ValueError("directory_must_be_new_or_empty")
    else:
        root.mkdir(parents=True)
    return root


def build_pair(directory: str | Path, *, shape: str = "turnover") -> dict:
    """Create two strict native requests in a new/empty directory.

    Shape names: ``turnover``, ``equal_roster``, ``reversal_ready``,
    ``disjoint``, ``partial``, ``unknown``, ``excluded``, ``unassigned``.
    A zero-row ``empty`` snapshot is unrepresentable: ``storage.build`` raises
    ``experience_empty_or_truncated_input`` because it requires at least one
    native decision row. No analyzer report is fabricated to stand in for it.
    """
    if shape == "empty":
        raise ValueError("native_empty_snapshot_unrepresentable:experience_empty_or_truncated_input")
    if shape not in {"turnover", "equal_roster", "reversal_ready", "disjoint", "partial", "unknown", "excluded", "unassigned"}:
        raise ValueError("temporal_population_delta_fixture_shape")
    root = _prepare(directory)
    revisions = []
    for side in ("before", "after"):
        rows, splits, disposition = _rows(shape, side)
        rows.sort(key=lambda row: (row["pool"], row["origin"]["coordinate"],
                                   tuple(row["origin"]["position"]), row["id"]))
        store = root / f"{side}-store"
        built = build(store, rows,
                      sources=[{"kind": "synthetic", "pin": _sha("population delta fixture source v1")}],
                      cutoff=10_000, schema=_schema(), chunk=3)
        snapshot = Snapshot(store, built["snapshot"])
        review = _review(snapshot, splits, disposition)
        reference = _reference(snapshot)
        # Exercise the same strict native verifier consumers use. This is a
        # producer invariant check, not a fabricated/embedded report.
        temporal_snapshot_binding.analyze_artifacts({"snapshot_ref": reference,
                                                      "review": review, "embargo": 0})
        revisions.append({"name": side, "snapshot_ref": reference,
                          "review": review, "embargo": 0})
    return {"revisions": revisions}
