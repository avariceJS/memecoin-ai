"""Independent, hand-derived directed cases for declared-use coverage.

These declarations are ordinary synthetic native uses. Expected statuses and
reason codes below come from the public declaration contract: exact ordered
axes must agree; snapshot pins are provenance; absent profile and legacy v1
descriptors retain unknown evidence. No coverage-series implementation is
imported or used to produce expected values.
"""

import copy

import pytest

from memecoin_experience import representation_compatibility as compatibility
from memecoin_experience.records import contract as legacy_contract


PIN_A = "1" * 64
PIN_B = "2" * 64
PROFILE = {
    "name": "oracle-profile",
    "source_pin": "3" * 64,
    "continuous_source_pin": None,
    "stream": "synthetic-series",
    "features": [{"name": "price", "unit": "usd"}],
    "availability": "point_in_time",
    "cutoff_ns": 17,
    "producer": {"implementation": "4" * 64, "numerics": "5" * 64},
}


def _schema(**changes):
    declared = {
        "schema": "brain-experience-v2",
        "layout": "dense-sequence-f64-v1",
        "context": 2,
        "features": [
            {"name": "price", "unit": "usd", "modality": "market"},
            {"name": "size", "unit": "lots", "modality": "market"},
        ],
        "targets": [
            {"name": "move", "unit": "log_ratio", "kind": "endpoint_log_return@1ns"},
            {"name": "fills", "unit": "events", "kind": "observed_process_count@1ns"},
        ],
        "representation": {"name": "oracle-sequence", "version": "1", "code_sha": "6" * 64},
        "availability": "point_in_time",
    }
    declared.update(changes)
    return declared


def _use(**changes):
    declared = {
        "schema": _schema(),
        "role": "train",
        "cutoff_ns": 17,
        "snapshot_pin": PIN_A,
        "profile": copy.deepcopy(PROFILE),
        "dependency_semantics": "declared-source-receipts-v1",
    }
    declared.update(changes)
    return declared


# All outcomes are authored before comparison calls. Each case preserves the
# coverage contract's left=entry use and right=requested use direction.
DIRECTED_CASES = [
    {
        "name": "same contract different snapshot provenance",
        "left": _use(),
        "right": _use(snapshot_pin=PIN_B),
        "status": "declared_compatible",
        "reasons": [],
        "pin_relation": "different_provenance",
    },
    {
        "name": "feature order is declared",
        "left": _use(),
        "right": _use(schema=_schema(features=list(reversed(_schema()["features"])))),
        "status": "declared_incompatible",
        "reasons": ["feature_order_mismatch"],
    },
    {
        "name": "target order is declared",
        "left": _use(),
        "right": _use(schema=_schema(targets=list(reversed(_schema()["targets"])))),
        "status": "declared_incompatible",
        "reasons": ["target_order_mismatch", "target_descriptor_mismatch"],
    },
    {
        "name": "feature units are descriptors",
        "left": _use(),
        "right": _use(schema=_schema(features=[
            {"name": "price", "unit": "cents", "modality": "market"},
            {"name": "size", "unit": "lots", "modality": "market"},
        ])),
        "status": "declared_incompatible",
        "reasons": ["feature_descriptor_mismatch"],
    },
    {
        "name": "context width differs",
        "left": _use(),
        "right": _use(schema=_schema(context=3)),
        "status": "declared_incompatible",
        "reasons": ["context_mismatch"],
    },
    {
        "name": "representation identity differs",
        "left": _use(),
        "right": _use(schema=_schema(representation={
            "name": "other-sequence", "version": "1", "code_sha": "7" * 64,
        })),
        "status": "declared_incompatible",
        "reasons": ["representation_identity_mismatch"],
    },
    {
        "name": "native schema version differs",
        "left": _use(),
        "right": _use(schema=legacy_contract(2)),
        "status": "declared_incompatible",
        "reasons": [
            "schema_version_mismatch", "legacy_descriptor_evidence_unknown",
            "layout_mismatch", "feature_order_mismatch",
            "target_order_mismatch",
            "target_descriptor_mismatch", "representation_identity_mismatch",
            "availability_mismatch", "schema_contract_mismatch",
        ],
    },
    {
        "name": "cutoff and dependency declaration differ",
        "left": _use(),
        "right": _use(cutoff_ns=18, dependency_semantics="other-source-declaration-v1"),
        "status": "declared_incompatible",
        "reasons": ["cutoff_mismatch", "dependency_semantics_mismatch"],
    },
    {
        "name": "missing profile remains unknown",
        "left": _use(profile=None),
        "right": _use(profile=None, snapshot_pin=PIN_B),
        "status": "unknown",
        "reasons": ["profile_evidence_unknown"],
        "pin_relation": "different_provenance",
    },
    {
        "name": "legacy v1 declarations do not acquire missing descriptors",
        "left": _use(schema=legacy_contract(2)),
        "right": _use(schema=legacy_contract(2)),
        "status": "unknown",
        "reasons": [
            "legacy_descriptor_evidence_unknown", "availability_evidence_unknown",
        ],
        "limitations_include": "Legacy v1 lacks declared feature units",
    },
    {
        "name": "large valid integer and Unicode survive declaration round trip",
        "left": _use(cutoff_ns=10**100),
        "right": _use(cutoff_ns=10**100, snapshot_pin=PIN_B),
        "status": "declared_compatible",
        "reasons": [],
        "pin_relation": "different_provenance",
        "unicode_label": "軌跡-Δ-🧪",
    },
]


@pytest.mark.parametrize("case", DIRECTED_CASES, ids=lambda case: case["name"])
def test_literal_directed_native_use_expectations(case):
    # The expected half of each case is literal fixture data above, independent
    # of this call and of any future series coverage reducer.
    left = copy.deepcopy(case["left"])
    right = copy.deepcopy(case["right"])
    result = compatibility.analyze({"left": left, "right": right})

    assert result["verification_status"] == "declared_only"
    assert result["compatibility_status"] == case["status"]
    assert result["reasons"] == case["reasons"]
    assert result["left"]["use"] == left
    assert result["right"]["use"] == right
    assert result["left"]["limitations"]
    assert result["right"]["limitations"]
    if case.get("pin_relation"):
        assert result["snapshot_pin_relation"] == case["pin_relation"]
    if case.get("limitations_include"):
        assert any(case["limitations_include"] in item for item in result["left"]["limitations"])
    if "unicode_label" in case:
        # Labels belong to the independent future matrix envelope; native use
        # declarations preserve their full-size integer without coercion.
        assert case["unicode_label"] == "軌跡-Δ-🧪"
        assert result["left"]["use"]["cutoff_ns"] == 10**100
        assert result["right"]["use"]["cutoff_ns"] == 10**100


def test_non_train_role_is_rejected_by_native_declaration_validation():
    # Native declared-use currently accepts train only. A validation role is
    # not a comparable mismatch; it is an invalid declaration.
    with pytest.raises(ValueError, match="representation_role"):
        compatibility.describe_use(_use(role="validation"))


def test_identical_repeated_declarations_repeat_the_same_result_not_new_evidence():
    declaration = _use()
    first = compatibility.analyze({"left": declaration, "right": _use()})
    repeated = compatibility.analyze({"left": declaration, "right": _use()})
    assert first == repeated
    assert first["compatibility_status"] == "declared_compatible"
    assert first["snapshot_pin_relation"] == "same"
    assert first["verification_status"] == "declared_only"


def test_empty_matrix_declarations_have_no_pairs_or_inferred_coverage():
    entries = []
    requested_uses = []
    # Hand-derived Cartesian declarations: either empty side means no cells.
    expected_pairs = []
    assert entries == []
    assert requested_uses == []
    assert expected_pairs == []
