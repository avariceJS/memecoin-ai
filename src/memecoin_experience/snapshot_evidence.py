"""Strict, bounded readback of an explicitly located sealed Snapshot."""

import hashlib
import json
from pathlib import Path

from . import observations
from .storage import PIN, Snapshot, canonical

SCHEMA = "brain-snapshot-evidence.v1"
DEFAULT_MAX_ROWS = 100_000
MAX_ROWS = 100_000
DEFAULT_MAX_PARTITIONS = 4096
MAX_PARTITIONS = 4096


def _content_hash(body):
    encoded = json.dumps(
        body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _reference(value):
    if not isinstance(value, dict) or set(value) != {"store", "pin", "role", "sources"} and set(
        value
    ) != {"store", "pin", "role", "sources", "max_rows"} and set(value) != {
        "store", "pin", "role", "sources", "max_partitions"
    } and set(value) != {"store", "pin", "role", "sources", "max_rows", "max_partitions"}:
        raise ValueError("snapshot_evidence_reference")
    if value.get("role") not in {"train", "research_evaluation"}:
        raise ValueError("snapshot_evidence_role")
    if not isinstance(value.get("pin"), str) or not PIN.fullmatch(value["pin"]):
        raise ValueError("snapshot_evidence_pin")
    if not isinstance(value.get("store"), (str, Path)):
        raise ValueError("snapshot_evidence_store")
    max_rows = value.get("max_rows", DEFAULT_MAX_ROWS)
    max_partitions = value.get("max_partitions", DEFAULT_MAX_PARTITIONS)
    if type(max_rows) is not int or not 0 <= max_rows <= MAX_ROWS:
        raise ValueError("snapshot_evidence_row_limit")
    if type(max_partitions) is not int or not 0 <= max_partitions <= MAX_PARTITIONS:
        raise ValueError("snapshot_evidence_partition_limit")
    refs = value.get("sources")
    if not isinstance(refs, list):
        raise ValueError("snapshot_evidence_sources")
    normalized = []
    identities = set()
    for ref in refs:
        if not isinstance(ref, dict) or set(ref) != {"kind", "store", "pin", "role"}:
            raise ValueError("snapshot_evidence_source_reference")
        if ref["kind"] != "observations" or ref["role"] not in {
            "train", "research_evaluation"
        } or not isinstance(ref["store"], (str, Path)) or not isinstance(
            ref["pin"], str
        ) or not PIN.fullmatch(ref["pin"]):
            raise ValueError("snapshot_evidence_source_reference")
        identity = (ref["kind"], ref["pin"])
        if identity in identities:
            raise ValueError("snapshot_evidence_duplicate_source")
        identities.add(identity)
        normalized.append(ref)
    return value["role"], max_rows, max_partitions, normalized


def read(reference):
    """Verify one sealed snapshot and its explicitly supplied observation artifacts.

    The snapshot and source stores are read only. A declared source without an explicit
    supported observation reference is retained as unresolved evidence.
    """
    role, max_rows, max_partitions, source_refs = _reference(reference)
    snapshot = Snapshot(reference["store"], reference["pin"])
    binding = snapshot.manifest.get("binding")
    if not isinstance(binding, dict) or binding.get("role", "train") != role:
        raise ValueError("snapshot_evidence_role_mismatch")
    parts = snapshot.parts
    decisions = snapshot.manifest.get("decisions")
    if type(decisions) is not int or decisions < 0 or decisions > max_rows:
        raise ValueError("snapshot_evidence_row_limit")
    if len(parts) > max_partitions:
        raise ValueError("snapshot_evidence_partition_limit")
    if sum(p.get("count", -1) for p in parts) != decisions:
        raise ValueError("snapshot_evidence_count")

    declared = binding.get("sources", [])
    if not isinstance(declared, list):
        raise ValueError("snapshot_evidence_binding_sources")
    declarations = []
    for source in declared:
        if not isinstance(source, dict):
            raise ValueError("snapshot_evidence_binding_sources")
        declarations.append(source)
    declared_obs = {
        source["pin"]
        for source in declarations
        if source.get("kind") == "observations" and isinstance(source.get("pin"), str)
    }
    supplied_by_pin = {ref["pin"]: ref for ref in source_refs}
    if set(supplied_by_pin) - declared_obs:
        raise ValueError("snapshot_evidence_unbound_source")

    verified_sources = []
    for source in declarations:
        if source.get("kind") != "observations" or not isinstance(source.get("pin"), str):
            verified_sources.append(dict(declaration=source, status="unresolved_unsupported"))
            continue
        ref = supplied_by_pin.get(source["pin"])
        if ref is None:
            verified_sources.append(dict(declaration=source, status="unresolved_missing_reference"))
            continue
        native = observations.Source(ref["store"], ref["pin"], role=ref["role"])
        if native.pin != source["pin"]:
            raise ValueError("snapshot_evidence_source_pin_mismatch")
        count = sum(1 for _ in native.rows())
        verified_sources.append(
            dict(
                declaration=source,
                status="verified_artifact_bytes",
                source_pin=native.pin,
                role=native.schema["role"],
                records=native.manifest["records"],
                partitions=[dict(p) for p in native.parts],
                verified_records=count,
            )
        )

    rows = []
    identities = set()
    partition_pins = []
    for index, entry in enumerate(parts):
        _path, partition_rows = snapshot.partition(index)
        if len(partition_rows) != entry["count"]:
            raise ValueError("snapshot_evidence_count")
        partition_pins.append(dict(pin=entry["pin"], count=entry["count"]))
        for persisted in partition_rows:
            identity = persisted.get("id")
            if not isinstance(identity, str) or not identity or identity in identities:
                raise ValueError("snapshot_evidence_duplicate_identity")
            identities.add(identity)
            rows.append({k: v for k, v in persisted.items() if k not in {"values", "targets"}})
    if len(rows) != decisions:
        raise ValueError("snapshot_evidence_count")
    rows.sort(key=lambda row: row["id"])
    ordered_ids = [row["id"] for row in rows]

    body = dict(
        schema=SCHEMA,
        snapshot=dict(snapshot_id=snapshot.pin, snapshot_sha256=snapshot.pin, row_ids=ordered_ids),
        binding={
            **binding,
            "snapshot_role": role,
            "coordinate_domains": snapshot.schema.get("coordinate_domains", {}),
        },
        rows=rows,
        partitions=partition_pins,
        sources=verified_sources,
        denominators=dict(snapshot_rows=decisions, snapshot_partitions=len(parts)),
        limitations=[
            "Snapshot and supplied source artifact bytes were checked by native readers; this does not establish provider truth.",
            "Unresolved ancestry remains declared and is not treated as verified.",
        ],
    )
    body["content_sha256"] = _content_hash(body)
    return body
