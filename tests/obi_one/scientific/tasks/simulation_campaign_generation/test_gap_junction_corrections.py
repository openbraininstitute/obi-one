"""Stimuli relying on cell calibrations are refused on cells with gap junction corrections."""

import json
import shutil

import h5py
import numpy as np
import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.core.tuple import NamedTuple
from obi_one.scientific.blocks.neuron_sets.id import BiophysicalPopulationIDNeuronSet
from obi_one.scientific.blocks.stimuli.ornstein_uhlenbeck import (
    RelativeOrnsteinUhlenbeckConductanceSomaticStimulus,
)
from obi_one.scientific.blocks.stimuli.stimulus import (
    ConstantCurrentClampSomaticStimulus,
    HyperpolarizingCurrentClampSomaticStimulus,
    RelativeConstantCurrentClampSomaticStimulus,
)
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.gap_junction_corrections import (
    cells_with_gap_junction_corrections,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationSingleConfig,
)

from tests.obi_one.scientific.tasks.simulation_campaign_generation.conftest import (
    MULTI_POPULATION_CIRCUIT_PATH,
    build_config,
    generate,
)

POPULATION = "S1nonbarrel_neurons"
CORRECTED = [0, 1, 2, 3, 4]
UNCORRECTED = [5, 6, 7, 8, 9]


def copy_circuit(directory, *, electrical):
    """Copy the 10-neuron circuit, giving cells 0-4 gap junction corrections.

    ``electrical`` declares an electrical edge population in the circuit config. Its edges file
    is never staged by simulation generation, so it does not need to exist.
    """
    shutil.copytree(MULTI_POPULATION_CIRCUIT_PATH.parent, directory)
    with h5py.File(directory / POPULATION / "nodes.h5", "r+") as f:
        params = f[f"nodes/{POPULATION}/0/dynamics_params"]
        values = np.full(len(f[f"nodes/{POPULATION}/node_type_id"]), np.nan, dtype=np.float32)
        values[CORRECTED] = 1e-5
        params["gj_g_pas"] = values
        params["gj_holding_current"] = values
    config_path = directory / MULTI_POPULATION_CIRCUIT_PATH.name
    if electrical:
        config = json.loads(config_path.read_text())
        config["networks"]["edges"].append(
            {
                "edges_file": f"$BASE_DIR/{POPULATION}__{POPULATION}__electrical/edges.h5",
                "populations": {f"{POPULATION}__{POPULATION}__electrical": {"type": "electrical"}},
            }
        )
        config_path.write_text(json.dumps(config))
    return Circuit(name=directory.name, path=str(config_path))


@pytest.fixture
def gj_circuit(tmp_path):
    return copy_circuit(tmp_path / "gj_circuit", electrical=True)


def cells(ids):
    return BiophysicalPopulationIDNeuronSet(
        population=POPULATION, neuron_ids=NamedTuple(name="cells", elements=ids)
    )


def stimulus_on(stimulus_class, ids, **kwargs):
    neuron_set = cells(ids)
    return {
        "cells": neuron_set,
        "stimulus": lambda: stimulus_class(neuron_set=neuron_set.ref, **kwargs),
    }


class TestGapJunctionCorrections:
    def test_corrected_cells_are_found_with_electrical_edges_only(self, tmp_path, gj_circuit):
        assert cells_with_gap_junction_corrections(gj_circuit) == {POPULATION: set(CORRECTED)}
        without = copy_circuit(tmp_path / "no_electrical", electrical=False)
        assert cells_with_gap_junction_corrections(without) == {}

    @pytest.mark.parametrize(
        ("stimulus_class", "kwargs"),
        [
            (HyperpolarizingCurrentClampSomaticStimulus, {}),
            (RelativeConstantCurrentClampSomaticStimulus, {"percentage_of_threshold_current": 50}),
            (
                RelativeOrnsteinUhlenbeckConductanceSomaticStimulus,
                {
                    "mean_percentage_of_cells_input_conductance": 10,
                    "standard_deviation_percentage_of_cells_input_conductance": 5,
                },
            ),
        ],
    )
    def test_calibration_based_stimuli_on_corrected_cells_are_refused(
        self, gj_circuit, tmp_path, stimulus_class, kwargs
    ):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=gj_circuit,
            blocks=stimulus_on(stimulus_class, [3, 7], **kwargs),
        )
        with pytest.raises(ConfigValidationError, match=r"\{'stimulus': 1\}.*recalibrating"):
            generate(config, tmp_path)

    def test_absolute_stimuli_on_corrected_cells_are_allowed(self, gj_circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=gj_circuit,
            blocks=stimulus_on(ConstantCurrentClampSomaticStimulus, CORRECTED, amplitude=0.1),
        )
        result = generate(config, tmp_path)
        assert result.inputs["stimulus_0"]["module"] == "linear"

    def test_calibration_based_stimuli_on_uncorrected_cells_are_allowed(self, gj_circuit, tmp_path):
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=gj_circuit,
            blocks=stimulus_on(HyperpolarizingCurrentClampSomaticStimulus, UNCORRECTED),
        )
        result = generate(config, tmp_path)
        assert result.inputs["stimulus_0"]["module"] == "hyperpolarizing"

    def test_corrections_without_electrical_edges_do_not_restrict_stimuli(self, tmp_path):
        circuit = copy_circuit(tmp_path / "no_electrical", electrical=False)
        config = build_config(
            CircuitSimulationSingleConfig,
            circuit=circuit,
            blocks=stimulus_on(HyperpolarizingCurrentClampSomaticStimulus, CORRECTED),
        )
        result = generate(config, tmp_path)
        assert result.inputs["stimulus_0"]["module"] == "hyperpolarizing"
