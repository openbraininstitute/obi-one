"""A Brian2 campaign replays spikes from the circuit's virtual populations.

The Brian2 runner (``obi_one/scientific/library/simulation/brian2/simulate_brian2.py``) simulates
``brian2_point`` populations and replays spikes from ``virtual`` ones, as the ``sonata_brian2``
spec describes. The circuit is the runner tests' (see ``_brian2_circuits.py``): population
``cortex`` (2 ``brian2_point`` neurons) and population ``thalamus`` (2 ``virtual`` nodes), which
projects one-to-one onto it.
"""

import re
import typing
from unittest.mock import MagicMock

import libsonata
import numpy as np
import pytest

from obi_one.core.exception import ConfigValidationError
from obi_one.scientific.blocks.neuron_sets.population import (
    PointPopulationNeuronSet,
    VirtualPopulationNeuronSet,
)
from obi_one.scientific.blocks.neuron_sets.specific import AllVirtualNeurons
from obi_one.scientific.blocks.stimuli.spike.fully_synchronous import FullySynchronousSpikeStimulus
from obi_one.scientific.blocks.timestamps.single import SingleTimestamp
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.tasks.generate_simulations.config.brian2.brian2_circuit import (
    Brian2CircuitSimulationSingleConfig,
)
from obi_one.scientific.unions_and_references.combined_neuron_sets import (
    Brian2SimulationNeuronSetUnion,
    LearningEngineNeuronSetUnion,
)

from tests.obi_one.scientific.library.simulation._brian2_circuits import (
    POINT,
    PROJECTION,
    VIRTUAL,
    write_brian2_virtual_circuit,
)
from tests.obi_one.scientific.tasks.simulation_campaign_generation.conftest import (
    build_config,
    generate,
)


@pytest.fixture
def virtual_circuit(tmp_path):
    path = write_brian2_virtual_circuit(tmp_path / "circuit")
    return Circuit(name="cortex_and_thalamus", path=str(path))


def _offered(union) -> set[str]:
    return {cls.__name__ for cls in typing.get_args(typing.get_args(union)[0])}


def test_virtual_neuron_sets_are_offered():
    """Spikes are replayed from the virtual populations, so they can be named as sources."""
    offered = _offered(Brian2SimulationNeuronSetUnion)

    assert _offered(LearningEngineNeuronSetUnion) < offered
    assert {"VirtualPopulationNeuronSet", "AllVirtualNeurons"} <= offered


class TestCircuitValidation:
    def test_a_circuit_with_a_virtual_population_is_accepted(self, virtual_circuit, tmp_path):
        config = build_config(Brian2CircuitSimulationSingleConfig, circuit=virtual_circuit)

        result = generate(config, tmp_path / "out")

        assert result.sonata_config["target_simulator"] == "Brian2"

    def test_a_biophysical_circuit_is_refused(self, circuit, tmp_path):
        config = build_config(Brian2CircuitSimulationSingleConfig, circuit=circuit)

        with pytest.raises(ConfigValidationError, match="'brian2_point' and 'virtual'"):
            generate(config, tmp_path)

    def test_a_circuit_without_point_neurons_is_refused(self):
        """Virtual neurons only replay spikes, so there would be nothing to simulate."""
        circuit = MagicMock()
        circuit.name = "projections"
        circuit.sonata_circuit.config = {"target_simulator": "Brian2"}
        circuit.sonata_circuit.nodes.population_names = [VIRTUAL]
        circuit.sonata_circuit.nodes.__getitem__.return_value = MagicMock(type="virtual")
        config = Brian2CircuitSimulationSingleConfig.empty_config()

        with pytest.raises(
            ConfigValidationError,
            match=re.escape("needs a 'brian2_point' population; circuit 'projections' has none."),
        ):
            config.validate_circuit(circuit)


@pytest.mark.parametrize(
    "source", [VirtualPopulationNeuronSet(population=VIRTUAL), AllVirtualNeurons()]
)
def test_a_spike_stimulus_replays_from_a_virtual_population(virtual_circuit, tmp_path, source):
    """The spike file names the virtual population, and the runner replays it through its edges."""
    brian2_runner = pytest.importorskip(
        "obi_one.scientific.library.simulation.brian2.simulate_brian2"
    )
    targets = PointPopulationNeuronSet(population=POINT)
    at = SingleTimestamp(start_time=1.0)
    config = build_config(
        Brian2CircuitSimulationSingleConfig,
        circuit=virtual_circuit,
        blocks={
            "Thalamus": source,
            "Cortex": targets,
            "At": at,
            "Volley": lambda: FullySynchronousSpikeStimulus(
                timestamps=at.ref, source_neuron_set=source.ref, targeted_neuron_set=targets.ref
            ),
        },
        initialize={"simulation_length": 5.0, "v_init": 500.0},
    )

    result = generate(config, tmp_path / "out")

    replay = result.inputs["Volley"]
    assert replay["module"] == "synapse_replay"
    spike_file = libsonata.SpikeReader(str(result.directory / replay["spike_file"]))
    assert spike_file.get_population_names() == [VIRTUAL]
    net = brian2_runner.run_sonata_brian2_trial(result.directory / "simulation_config.json")
    (replayed,) = net.replay_synapses
    assert replayed.edge_population == PROJECTION
    # Both cortical neurons receive the volley, 0.6 V on top of their initial 0.5 V, and fire.
    trains = net.spike_monitors[POINT].spike_trains()
    assert all(len(np.asarray(train)) == 1 for train in trains.values())
