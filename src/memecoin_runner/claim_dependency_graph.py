"""Validate and explain explicit prerequisite graphs for claim sets.

The result is structural only. It does not inspect or infer claim evidence,
review dispositions, or whether any claim is scientifically supported.
"""

from __future__ import annotations

import heapq
from typing import Any

_MAX_CLAIMS = 1_000
_MAX_EDGES = 10_000


def _fail(where: str, message: str) -> None:
    raise ValueError(f"{where}: {message}")


def _nonempty_string(value: Any, where: str) -> str:
    if type(value) is not str or not value.strip():
        _fail(where, "expected nonempty string")
    return value


def _validate(payload: Any) -> tuple[list[str], dict[str, list[str]]]:
    if type(payload) is not dict:
        _fail("input", "expected object")
    if set(payload) != {"claim_ids", "prerequisites"}:
        _fail("input", "expected exactly claim_ids and prerequisites")

    claim_ids = payload["claim_ids"]
    if type(claim_ids) is not list:
        _fail("claim_ids", "expected array")
    if len(claim_ids) > _MAX_CLAIMS:
        _fail("claim_ids", "exceeds limit")
    known: set[str] = set()
    for index, claim_id in enumerate(claim_ids):
        claim_id = _nonempty_string(claim_id, f"claim_ids[{index}]")
        if claim_id in known:
            _fail(f"claim_ids[{index}]", "duplicate ID")
        known.add(claim_id)

    rows = payload["prerequisites"]
    if type(rows) is not list:
        _fail("prerequisites", "expected array")
    graph = {claim_id: [] for claim_id in claim_ids}
    seen_rows: set[str] = set()
    edge_count = 0
    for index, row in enumerate(rows):
        where = f"prerequisites[{index}]"
        if type(row) is not dict or set(row) != {"claim_id", "requires"}:
            _fail(where, "expected exactly claim_id and requires")
        claim_id = _nonempty_string(row["claim_id"], f"{where}.claim_id")
        if claim_id not in known:
            _fail(f"{where}.claim_id", "unknown claim ID")
        if claim_id in seen_rows:
            _fail(f"{where}.claim_id", "duplicate row")
        seen_rows.add(claim_id)

        requires = row["requires"]
        if type(requires) is not list:
            _fail(f"{where}.requires", "expected array")
        seen_edges: set[str] = set()
        for edge_index, prerequisite in enumerate(requires):
            edge_where = f"{where}.requires[{edge_index}]"
            prerequisite = _nonempty_string(prerequisite, edge_where)
            if prerequisite not in known:
                _fail(edge_where, "unknown claim ID")
            if prerequisite in seen_edges:
                _fail(edge_where, "duplicate edge")
            if prerequisite == claim_id:
                _fail(edge_where, "self prerequisite")
            seen_edges.add(prerequisite)
        edge_count += len(requires)
        if edge_count > _MAX_EDGES:
            _fail("prerequisites", "exceeds edge limit")
        graph[claim_id] = sorted(seen_edges)
    return list(claim_ids), graph


def analyze(payload: dict[str, Any]) -> dict[str, Any]:
    """Return deterministic prerequisite identities for a validated claim set.

    Claim presentation follows the caller's ``claim_ids`` order. Within graph
    explanations, IDs are sorted lexically; the topological order places every
    prerequisite before its dependents and uses lexical tie-breaking.
    """
    claim_ids, graph = _validate(payload)
    dependents = {claim_id: [] for claim_id in claim_ids}
    indegree = {claim_id: len(graph[claim_id]) for claim_id in claim_ids}
    for claim_id, requires in graph.items():
        for prerequisite in requires:
            dependents[prerequisite].append(claim_id)
    for values in dependents.values():
        values.sort()

    ready = [claim_id for claim_id, count in indegree.items() if count == 0]
    heapq.heapify(ready)
    topological_order: list[str] = []
    while ready:
        claim_id = heapq.heappop(ready)
        topological_order.append(claim_id)
        for dependent in dependents[claim_id]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, dependent)
    if len(topological_order) != len(claim_ids):
        _fail("prerequisites", "cycle detected")

    transitive: dict[str, set[str]] = {}
    roots: dict[str, set[str]] = {}
    for claim_id in topological_order:
        ancestors: set[str] = set()
        leaf_prerequisites: set[str] = set()
        for prerequisite in graph[claim_id]:
            ancestors.add(prerequisite)
            ancestors.update(transitive[prerequisite])
            if graph[prerequisite]:
                leaf_prerequisites.update(roots[prerequisite])
            else:
                leaf_prerequisites.add(prerequisite)
        transitive[claim_id] = ancestors
        roots[claim_id] = leaf_prerequisites

    return {
        "schema": "brain-claim-dependency-graph.v1",
        "kind": "claim_dependency_graph",
        "claim_ids": claim_ids,
        "prerequisites": [
            {"claim_id": claim_id, "requires": graph[claim_id]}
            for claim_id in claim_ids
        ],
        "claims": [
            {
                "claim_id": claim_id,
                "direct_prerequisites": graph[claim_id],
                "transitive_prerequisites": sorted(transitive[claim_id]),
                "prerequisite_roots": sorted(roots[claim_id]),
            }
            for claim_id in claim_ids
        ],
        "root_claim_ids": sorted(
            claim_id for claim_id in claim_ids if not graph[claim_id]
        ),
        "terminal_claim_ids": sorted(
            claim_id for claim_id in claim_ids if not dependents[claim_id]
        ),
        "topological_order": topological_order,
        "summary": {
            "claim_count": len(claim_ids),
            "edge_count": sum(len(requires) for requires in graph.values()),
        },
        "limitations": [
            "This graph describes caller-supplied prerequisite links only; it does not establish claim support or review disposition."
        ],
    }
