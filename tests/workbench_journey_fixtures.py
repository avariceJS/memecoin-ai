"""Reusable real-artifact request setup for the independent journey challenge."""
from __future__ import annotations

import hashlib

from memecoin_experience.observations import Source
from memecoin_experience.storage import Snapshot
from tests.experience_sealed_fixtures import references, review_for
from tests.workbench_artifact_fixtures import CUTOFF, build_artifact


def request_for(root, *, mandatory=True):
    refs = [build_artifact(root / name) for name in ("left", "right")]
    sides = {}
    for name, ref in zip(("left", "right"), refs, strict=True):
        source = Source(ref["source_store"], ref["source_pin"], role=ref["role"])
        snapshot = Snapshot(ref["snapshot_store"], ref["snapshot_pin"], expected_schema=ref["schema"])
        source_request = {
            "schema": "senses-source-review-request-v1",
            "source": {"store": str(ref["source_store"]), "pin": ref["source_pin"], "role": ref["role"]},
            "parameters": {"cutoff_ns": CUTOFF, "profile": None, "entities": None,
                           "streams": None, "start_ns": None, "end_ns": None},
        }
        snapshot_ref = references(source, snapshot)
        snapshot_ref["role"] = ref["role"]
        for source_ref in snapshot_ref["sources"]:
            source_ref["role"] = ref["role"]
        sides[name] = {
            "mandatory": mandatory,
            "source_request": source_request,
            "snapshot_ref": snapshot_ref,
            "inspection": {"store": str(ref["snapshot_store"]), "snapshot_pin": ref["snapshot_pin"],
                           "expected_schema": ref["schema"]},
            "review": review_for(snapshot),
            "population": {"id": f"declared-{name}", "definition_sha256": hashlib.sha256(name.encode()).hexdigest()},
            "window": {"start_ns": 0, "end_ns": CUTOFF},
            "cohort": f"caller-cohort-{name}",
        }
    req = {"schema": "brain-offline-workbench-artifact-request.v1",
           "parameters": {"role": "offline_review", "profile": "sealed-synthetic", "cutoff_ns": CUTOFF},
           "sides": sides, "claims": []}
    return req, refs
