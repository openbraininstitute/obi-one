"""The Brian2 runner on a circuit with a `virtual` population (see `_brian2_circuits.py`)."""

import json
import logging
from pathlib import Path

import bluepysnap
import brian2.units
import h5py
import libsonata
import numpy as np
import numpy.testing as npt
import pytest

import obi_one.scientific.library.simulation.brian2.simulate_brian2 as test_module

from tests.obi_one.scientific.library.simulation._brian2_circuits import (
    DT_MS,
    POINT,
    PROJECTION,
    PROJECTION_DELAY_MS,
    PROJECTION_WEIGHT_MV,
    RECURRENT,
    TAU_MS,
    V_INIT_MV,
    VIRTUAL,
    write_brian2_virtual_circuit,
)


@pytest.fixture
def circuit_config(tmp_path) -> Path:
    return write_brian2_virtual_circuit(tmp_path / "circuit")


def _simulation_config(tmp_path: Path, circuit_config: Path, **sections) -> Path:
    config = {
        "run": {"tstop": 5.0, "dt": DT_MS, "random_seed": 42},
        "conditions": {"v_init": V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(circuit_config),
        "output": {"output_dir": str(tmp_path / "output")},
        **sections,
    }
    path = tmp_path / "simulation_config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def _replay(tmp_path: Path, node_set: str = POINT, delay: float = 0.0) -> dict:
    """Both thalamic nodes spike at 1 ms."""
    spikes = test_module._write_spikes(
        tmp_path / "thalamus_spikes.h5", {VIRTUAL: (np.array([1.0, 1.0]), np.array([0, 1]))}
    )
    return {
        "replay": {
            "input_type": "spikes",
            "module": "synapse_replay",
            "delay": delay,
            "duration": 10.0,
            "spike_file": str(spikes),
            "node_set": node_set,
        }
    }


def _spike_trains(net: test_module.Brian2Network) -> dict[int, np.ndarray]:
    trains = net.spike_monitors[POINT].spike_trains()
    return {node_id: np.asarray(train / brian2.units.ms) for node_id, train in trains.items()}


def test_circuit_loads(circuit_config):
    """The circuit is one libsonata accepts under the Brian2 population rules."""
    config = libsonata.CircuitConfig.from_file(circuit_config)

    assert config.node_population_properties(POINT).type == "brian2_point"
    assert config.node_population_properties(VIRTUAL).type == "virtual"


def test_only_the_point_population_is_simulated(tmp_path, circuit_config):
    """The virtual population gets no neurons, and its edges no synapses without a replay."""
    net = test_module.run_sonata_brian2_trial(_simulation_config(tmp_path, circuit_config))

    assert set(net.neurons) == {POINT}
    assert set(net.spike_monitors) == {POINT}
    assert [synapses.edge_population for synapses in net.synapses] == [RECURRENT]
    assert not net.replay_synapses
    assert not any(len(train) for train in _spike_trains(net).values())


def test_per_node_dynamics_params(tmp_path, circuit_config):
    """`/0/dynamics_params/tau` sets each neuron's `tau`."""
    simulation = bluepysnap.Simulation(_simulation_config(tmp_path, circuit_config))

    neurons = test_module._create_neurons(simulation, test_module.Inputs(simulation))[POINT]

    npt.assert_allclose(neurons.tau / brian2.units.ms, TAU_MS)


def test_recurrent_edges_read_the_older_layout(tmp_path, circuit_config):
    """A template naming `dynamics` reads `w` from `/0/w`, with the template's own delay."""
    net = test_module.run_sonata_brian2_trial(_simulation_config(tmp_path, circuit_config))

    (recurrent,) = net.synapses
    npt.assert_allclose(recurrent.synapses.w / brian2.units.mV, [10.0])
    npt.assert_allclose(recurrent.synapses.delay / brian2.units.ms, [0.0])


def test_replay_from_the_virtual_population(tmp_path, circuit_config):
    """Thalamic spikes reach each cortical neuron after its own edge's delay."""
    path = _simulation_config(tmp_path, circuit_config, inputs=_replay(tmp_path))

    net = test_module.run_sonata_brian2_trial(path)

    (replay,) = net.replay_synapses
    assert replay.edge_population == PROJECTION
    npt.assert_allclose(replay.synapses.delay / brian2.units.ms, PROJECTION_DELAY_MS)
    npt.assert_allclose(replay.synapses.w / brian2.units.mV, [PROJECTION_WEIGHT_MV] * 2)

    trains = _spike_trains(net)
    assert len(trains[0]) == 1
    assert len(trains[1]) == 1
    npt.assert_allclose(trains[0] - trains[1], PROJECTION_DELAY_MS[0] - PROJECTION_DELAY_MS[1])
    npt.assert_allclose(trains[1], 1.0 + PROJECTION_DELAY_MS[1], atol=DT_MS + 1e-9)


def test_replay_reaches_only_the_target_node_set(tmp_path, circuit_config):
    """Restricting the target keeps the edges into it only."""
    path = _simulation_config(tmp_path, circuit_config, inputs=_replay(tmp_path, "first"))

    trains = _spike_trains(test_module.run_sonata_brian2_trial(path))

    assert len(trains[0]) == 1
    assert len(trains[1]) == 0


def test_replay_drops_spikes_before_its_delay(tmp_path, circuit_config, caplog):
    """Spike times are absolute: a 2 ms delay drops the spikes at 1 ms, and says so."""
    path = _simulation_config(tmp_path, circuit_config, inputs=_replay(tmp_path, delay=2.0))

    with caplog.at_level(logging.WARNING, logger=test_module.__name__):
        trains = _spike_trains(test_module.run_sonata_brian2_trial(path))

    assert not any(len(train) for train in trains.values())
    assert f"Input `replay`: no spikes of `{VIRTUAL}` in [2.0, 12.0) ms." in caplog.messages


def test_outputs_are_written_for_the_point_population(tmp_path, circuit_config):
    """Spikes and soma reports name the point population, which holds every neuron."""
    reports = {
        "soma": {
            "cells": POINT,
            "sections": "soma",
            "type": "compartment",
            "variable_name": "v",
            "unit": "mV",
            "dt": DT_MS,
            "start_time": 0.0,
            "end_time": 5.0,
        }
    }
    path = _simulation_config(tmp_path, circuit_config, inputs=_replay(tmp_path), reports=reports)

    test_module.run_sonata_brian2_trial(path)

    simulation = bluepysnap.Simulation(path)
    spikes = simulation.spikes
    assert spikes.population_names == [POINT]
    assert set(spikes[POINT].get().to_numpy()) == {0, 1}
    report = simulation.reports["soma"]
    assert report.population_names == [POINT]
    assert list(report[POINT].node_ids) == [0, 1]


def test_a_connection_override_from_the_virtual_population_cuts_its_replay(
    tmp_path, circuit_config
):
    """An override selects the projection's edges, and so the replayed copies of them."""
    overrides = [{"name": "Cut", "source": VIRTUAL, "target": POINT, "delay": 0.0, "weight": 0.0}]
    path = _simulation_config(
        tmp_path, circuit_config, inputs=_replay(tmp_path), connection_overrides=overrides
    )

    net = test_module.run_sonata_brian2_trial(path)

    (replay,) = net.replay_synapses
    npt.assert_allclose(replay.synapses.w / brian2.units.mV, 0.0)
    assert not any(len(train) for train in _spike_trains(net).values())


def _clamp(node_set: str) -> dict:
    """A 1 kA clamp from 1 ms, which makes a neuron fire within 1 ms (`R_membrane` is 1 ohm)."""
    return {
        "clamp": {
            "input_type": "current_clamp",
            "module": "linear",
            "amp_start": 1e12,
            "delay": 1.0,
            "duration": 10.0,
            "node_set": node_set,
        }
    }


@pytest.mark.parametrize(("node_set", "spiking"), [("All", True), (VIRTUAL, False)])
def test_current_clamp_reaches_the_point_population_only(
    tmp_path, circuit_config, caplog, node_set, spiking
):
    """`All` clamps every point neuron; a node set of the virtual population clamps none."""
    path = _simulation_config(tmp_path, circuit_config, inputs=_clamp(node_set))

    with caplog.at_level(logging.WARNING, logger=test_module.__name__):
        trains = _spike_trains(test_module.run_sonata_brian2_trial(path))

    assert [len(trains[node_id]) > 0 for node_id in (0, 1)] == [spiking, spiking]
    warning = (
        f"Input `clamp`: node set `{node_set}` holds no point neuron, so it injects no current."
    )
    assert (warning in caplog.messages) == (not spiking)


def test_replay_of_a_population_the_circuit_lacks(tmp_path, circuit_config):
    spikes = test_module._write_spikes(
        tmp_path / "spikes.h5", {"retina": (np.array([1.0]), np.array([0]))}
    )
    inputs = {
        "replay": {
            "input_type": "spikes",
            "module": "synapse_replay",
            "delay": 0.0,
            "duration": 10.0,
            "spike_file": str(spikes),
            "node_set": POINT,
        }
    }
    path = _simulation_config(tmp_path, circuit_config, inputs=inputs)

    with pytest.raises(RuntimeError, match="`retina` is not a node population"):
        test_module.run_sonata_brian2_trial(path)


def test_a_connection_override_without_a_replay(tmp_path, circuit_config):
    """The projection has no synapses to change, and the recurrent edge keeps its weight."""
    overrides = [{"name": "Cut", "source": VIRTUAL, "target": POINT, "weight": 0.0}]
    path = _simulation_config(tmp_path, circuit_config, connection_overrides=overrides)

    net = test_module.run_sonata_brian2_trial(path)

    (recurrent,) = net.synapses
    npt.assert_allclose(recurrent.synapses.w / brian2.units.mV, [10.0])


def _soma_report(cells: str) -> dict:
    return {
        "cells": cells,
        "sections": "soma",
        "type": "compartment",
        "variable_name": "v",
        "unit": "mV",
        "dt": DT_MS,
        "start_time": 0.0,
        "end_time": 5.0,
    }


def test_a_report_of_the_virtual_population_is_refused(tmp_path, circuit_config):
    reports = {"cortex": _soma_report(POINT), "thalamus": _soma_report(VIRTUAL)}
    path = _simulation_config(tmp_path, circuit_config, reports=reports)

    with pytest.raises(
        RuntimeError, match=rf"`thalamus` records the virtual population\(s\) \['{VIRTUAL}'\]"
    ):
        test_module.run_sonata_brian2_trial(path)


def test_a_report_without_cells_records_the_point_part_of_the_node_set(tmp_path, circuit_config):
    """The simulation's `node_set` may hold virtual nodes: the report records its point neurons."""
    report = _soma_report(POINT)
    del report["cells"]
    path = _simulation_config(
        tmp_path, circuit_config, node_set="with_thalamus", reports={"soma": report}
    )

    test_module.run_sonata_brian2_trial(path)

    report = bluepysnap.Simulation(path).reports["soma"]
    assert report.population_names == [POINT]
    assert list(report[POINT].node_ids) == [0, 1]


def test_edges_into_a_virtual_population_are_refused(tmp_path, circuit_config):
    name = f"{POINT}__{VIRTUAL}__brian2_synapse"
    edges = circuit_config.parent / "feedback.h5"
    with h5py.File(edges, "w") as h5:
        population = h5.create_group(f"/edges/{name}")
        population.create_dataset("source_node_id", data=[0], dtype=np.uint64)
        population.create_dataset("target_node_id", data=[0], dtype=np.uint64)
        population["source_node_id"].attrs["node_population"] = POINT
        population["target_node_id"].attrs["node_population"] = VIRTUAL
        population.create_dataset("edge_type_id", data=[-1])
        population.create_dataset(
            "0/model_template", data=["json:synapse"], dtype=h5py.string_dtype()
        )
    libsonata.EdgePopulation.write_indices(
        str(edges), name, source_node_count=2, target_node_count=2
    )
    config = json.loads(circuit_config.read_text(encoding="utf-8"))
    config["networks"]["edges"].append(
        {
            "edges_file": "$BASE_DIR/feedback.h5",
            "populations": {
                name: {"type": "brian2_synapse", "point_neuron_models_dir": "$BASE_DIR"}
            },
        }
    )
    circuit_config.write_text(json.dumps(config), encoding="utf-8")

    with pytest.raises(RuntimeError, match=f"ends on `{VIRTUAL}`, which is not a `brian2_point`"):
        test_module.run_sonata_brian2_trial(_simulation_config(tmp_path, circuit_config))
