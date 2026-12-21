"""Tests for the config-validation endpoint's state-key wiring."""

import pytest
from pydantic import ValidationError

from app.endpoints.config_validation import (
    _VALIDATION_CONFIG,
    EModelOptimizationScanConfig,
    SharedStatePartial,
)

# Task 2 needs the optional `emodel` extra (bluepyemodel). CI installs it; local checkouts
# often do not, in which case the key is absent by design and these tests skip. The
# bluepyemodel-absent branch is covered by
# tests/obi_one/scientific/unions_and_references/test_optional_emodel_optimization.py.
requires_emodel_extra = pytest.mark.skipif(
    EModelOptimizationScanConfig is None,
    reason="requires the optional `emodel` extra (bluepyemodel)",
)

# Parsed through SharedStatePartial only, which is what the endpoint does first and
# before db_client is touched — so nothing here reaches entitycore. The recording UUID
# is stored, not resolved; resolution happens later during generation.
VALID_FITTING_CONFIG = {
    "info": {"campaign_name": "Kv3.1 fit", "campaign_description": "From traces."},
    "initialize": {
        "recordings": [{"id_str": "00000000-0000-0000-0000-000000000000"}],
        "model_properties": {"ion_channel_name": "Kv3_1"},
    },
    "model_type": {
        "type": "HodgkinHuxleyIonChannelModel",
        "minf_eq": "sig_fit_minf",
        "mtau_eq": "sig_fit_mtau",
        "hinf_eq": "sig_fit_hinf",
        "htau_eq": "sig_fit_htau",
        "m_power": 1,
        "h_power": 1,
    },
}

# Minimal valid Task-2 config: only info, initialize, target_efeatures, morphology and
# emodel_optimisation_parameters are required; morphology_settings / optimization_settings /
# optimization_params all default.
# The entity UUIDs are stored, not resolved — resolution happens during generation.
VALID_OPTIMIZATION_CONFIG = {
    "info": {
        "campaign_name": "L5PC optimization",
        "campaign_description": "Optimize an L5PC e-model.",
    },
    "initialize": {
        "emodel": "L5PC",
        "etype": {"id_str": "00000000-0000-0000-0000-000000000000"},
    },
    "target_efeatures": {"task_result": {"id_str": "11111111-1111-1111-1111-111111111111"}},
    "morphology": {"cell_morphology": {"id_str": "22222222-2222-2222-2222-222222222222"}},
    "emodel_optimisation_parameters": {
        "mechanisms": {
            "ion_channel_models": [{"id_str": "33333333-3333-3333-3333-333333333333"}],
            "mechanism_regions": {
                "somatic": [
                    {"ion_channel_model": {"id_str": "33333333-3333-3333-3333-333333333333"}}
                ]
            },
        }
    },
}


def test_valid_fitting_config_parses():
    state = SharedStatePartial(ion_channel_fitting_config=VALID_FITTING_CONFIG)

    assert state.ion_channel_fitting_config.initialize.model_properties.ion_channel_name == "Kv3_1"


def test_invalid_fitting_config_is_rejected():
    """Bad input fails at parse time; the endpoint turns this into HTTP 422."""
    # ion_channel_name becomes the NEURON SUFFIX, so it must be a valid identifier.
    bad = {
        **VALID_FITTING_CONFIG,
        "initialize": {
            **VALID_FITTING_CONFIG["initialize"],
            "model_properties": {"ion_channel_name": "3bad-name"},
        },
    }

    with pytest.raises(ValidationError):
        SharedStatePartial(ion_channel_fitting_config=bad)


def test_invented_equation_variant_is_rejected():
    """Guards against the model making up a plausible-sounding equation key."""
    bad = {
        **VALID_FITTING_CONFIG,
        "model_type": {**VALID_FITTING_CONFIG["model_type"], "mtau_eq": "sigmoidal_fit_mtau"},
    }

    with pytest.raises(ValidationError):
        SharedStatePartial(ion_channel_fitting_config=bad)


def test_validation_config_covers_every_shared_state_field():
    """A field with no _VALIDATION_CONFIG entry is parsed and then never validated,
    so /validate returns valid=True having checked nothing.
    """
    fields = set(SharedStatePartial.model_fields)

    assert fields == set(_VALIDATION_CONFIG)


def test_ion_channel_fitting_does_not_execute_the_task():
    """Must stay False: the fitting task downloads NWB assets and runs nrnivmodl."""
    assert _VALIDATION_CONFIG["ion_channel_fitting_config"] is False


@requires_emodel_extra
def test_valid_optimization_config_parses():
    state = SharedStatePartial(emodel_optimization_config=VALID_OPTIMIZATION_CONFIG)

    assert state.emodel_optimization_config.initialize.emodel == "L5PC"


@requires_emodel_extra
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target_efeatures", None),
        ("target_efeatures", {}),
        ("target_efeatures", {"task_result": "not-an-object"}),
        ("morphology", None),
        ("morphology", {}),
        ("morphology", {"cell_morphology": "not-an-object"}),
    ],
)
def test_optimization_config_rejects_bad_inputs_at_new_path(field, value):
    """Missing or malformed inputs fail at their top-level field path."""
    bad = {k: v for k, v in VALID_OPTIMIZATION_CONFIG.items() if k != field}
    if value is not None:
        bad[field] = value

    with pytest.raises(ValidationError) as exc_info:
        SharedStatePartial(emodel_optimization_config=bad)
    assert any(
        error["loc"][:2] == ("emodel_optimization_config", field)
        for error in exc_info.value.errors()
    )


@requires_emodel_extra
@pytest.mark.parametrize("field", ["target_efeatures", "morphology"])
def test_optimization_config_rejects_inputs_under_initialize(field):
    bad = {k: v for k, v in VALID_OPTIMIZATION_CONFIG.items() if k != field}
    bad["initialize"] = {
        **VALID_OPTIMIZATION_CONFIG["initialize"],
        field: VALID_OPTIMIZATION_CONFIG[field],
    }

    with pytest.raises(ValidationError):
        SharedStatePartial(emodel_optimization_config=bad)


@requires_emodel_extra
def test_optimization_config_rejects_empty_mechanisms():
    """`ion_channel_models` and `mechanism_regions` both have min_length=1."""
    bad = {
        **VALID_OPTIMIZATION_CONFIG,
        "emodel_optimisation_parameters": {
            "mechanisms": {"ion_channel_models": [], "mechanism_regions": {}}
        },
    }

    with pytest.raises(ValidationError):
        SharedStatePartial(emodel_optimization_config=bad)


@requires_emodel_extra
def test_emodel_optimization_does_not_execute_the_task():
    """Must stay False: the task runs a BluePyEModel/NEURON optimisation.

    Registration also calls `upload_directory`, which the validator's write interception
    does not cover, so executing it would perform a real write during validation.
    """
    assert _VALIDATION_CONFIG["emodel_optimization_config"] is False


VALID_CIRCUIT_EXTRACTION_CONFIG = {
    "info": {"campaign_name": "Sub-circuit", "campaign_description": "Extract a subset."},
    "initialize": {
        "circuit": {"type": "CircuitFromID", "id_str": "00000000-0000-0000-0000-000000000000"},
        "neuron_set": {
            "type": "BiophysicalNeuronSetReference",
            "block_dict_name": "neuron_sets",
            "block_name": "Target",
        },
    },
    "neuron_sets": {"Target": {"type": "AllBiophysicalNeurons"}},
}

VALID_EFEATURE_EXTRACTION_CONFIG = {
    "info": {"campaign_name": "L5PC e-features", "campaign_description": "From traces."},
    "initialize": {
        "electrical_cell_recording": [{"id_str": "00000000-0000-0000-0000-000000000000"}]
    },
}


def test_valid_circuit_extraction_config_parses():
    state = SharedStatePartial(circuit_extraction_config=VALID_CIRCUIT_EXTRACTION_CONFIG)

    assert state.circuit_extraction_config is not None


def test_circuit_extraction_config_rejects_missing_circuit():
    bad = {**VALID_CIRCUIT_EXTRACTION_CONFIG, "initialize": {}}

    with pytest.raises(ValidationError):
        SharedStatePartial(circuit_extraction_config=bad)


@pytest.mark.parametrize("neuron_set", [None, "missing"])
def test_circuit_extraction_config_rejects_missing_neuron_set(neuron_set):
    """The target neuron set has no default: it must be given."""
    initialize = {**VALID_CIRCUIT_EXTRACTION_CONFIG["initialize"]}
    if neuron_set is None:
        initialize["neuron_set"] = None
    else:
        del initialize["neuron_set"]
    bad = {**VALID_CIRCUIT_EXTRACTION_CONFIG, "initialize": initialize}

    with pytest.raises(ValidationError, match="neuron_set"):
        SharedStatePartial(circuit_extraction_config=bad)


def test_valid_efeature_extraction_config_parses():
    state = SharedStatePartial(emodel_efeature_extraction_config=VALID_EFEATURE_EXTRACTION_CONFIG)

    assert len(state.emodel_efeature_extraction_config.initialize.electrical_cell_recording) == 1


@pytest.mark.parametrize("count", [0, 4])
def test_efeature_extraction_config_rejects_recording_count_out_of_range(count):
    """`electrical_cell_recording` takes 1 to 3 recordings."""
    bad = {
        **VALID_EFEATURE_EXTRACTION_CONFIG,
        "initialize": {
            "electrical_cell_recording": [
                {"id_str": f"0000000{i}-0000-0000-0000-000000000000"} for i in range(count)
            ]
        },
    }

    with pytest.raises(ValidationError):
        SharedStatePartial(emodel_efeature_extraction_config=bad)


@pytest.mark.parametrize("key", ["circuit_extraction_config", "emodel_efeature_extraction_config"])
def test_extraction_does_not_execute_the_task(key):
    """Must stay False: both tasks download assets and upload via `upload_directory`,
    which the validator's write interception does not cover.
    """
    assert _VALIDATION_CONFIG[key] is False
