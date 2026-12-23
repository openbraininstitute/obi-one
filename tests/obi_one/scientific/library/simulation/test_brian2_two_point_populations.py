"""The Brian2 runner on two `brian2_point` populations and a `virtual` one.

The circuit is described in `_brian2_circuits.py`.
"""

import json
from pathlib import Path

import bluepysnap
import brian2.units
import numpy as np
import numpy.testing as npt
import pytest

import obi_one.scientific.library.simulation.brian2.simulate_brian2 as test_module

from tests.obi_one.scientific.library.simulation._brian2_circuits import (
    DT_MS,
    INPUT,
    POINT_A,
    POINT_B,
    STRONG_MV,
    TWO_POINT_EDGES,
    V_INIT_MV,
    WEAK_MV,
    edge_population_name,
    write_brian2_two_point_circuit,
)

# A spike may be detected up to a step after the one at which its input arrives.
ATOL_MS = 2 * DT_MS + 1e-9


@pytest.fixture
def circuit_config(tmp_path) -> Path:
    return write_brian2_two_point_circuit(tmp_path / "circuit")


def _simulation_config(tmp_path: Path, circuit_config: Path, **sections) -> Path:
    config = {
        "run": {"tstop": 6.0, "dt": DT_MS, "random_seed": 42},
        "conditions": {"v_init": V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(circuit_config),
        "output": {"output_dir": str(tmp_path / "output")},
        **sections,
    }
    path = tmp_path / "simulation_config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def _replay(tmp_path: Path) -> dict:
    """The input node spikes at 1 ms, delivered to every point neuron."""
    spikes = test_module._write_spikes(
        tmp_path / "input_spikes.h5", {INPUT: (np.array([1.0]), np.array([0]))}
    )
    return {
        "replay": {
            "input_type": "spikes",
            "module": "synapse_replay",
            "delay": 0.0,
            "duration": 10.0,
            "spike_file": str(spikes),
            "node_set": "All",
        }
    }


def _spike_times(net: test_module.Brian2Network) -> dict[str, dict[int, np.ndarray]]:
    """The spike times of each neuron, by population."""
    return {
        population: {
            node_id: np.asarray(train / brian2.units.ms)
            for node_id, train in monitor.spike_trains().items()
        }
        for population, monitor in net.spike_monitors.items()
    }


def test_each_point_population_and_edge_population_is_built(tmp_path, circuit_config):
    net = test_module.run_sonata_brian2_trial(_simulation_config(tmp_path, circuit_config))

    assert set(net.neurons) == {POINT_A, POINT_B}
    assert [len(group) for group in (net.neurons[POINT_A], net.neurons[POINT_B])] == [2, 1]
    point_edges = sorted(
        edge_population_name(source, target)
        for source, target, *_ in TWO_POINT_EDGES
        if source != INPUT
    )
    assert [synapses.edge_population for synapses in net.synapses] == point_edges
    weights = {
        synapses.edge_population: synapses.synapses.w / brian2.units.mV for synapses in net.synapses
    }
    npt.assert_allclose(weights[edge_population_name(POINT_B, POINT_A)], [STRONG_MV])
    npt.assert_allclose(weights[edge_population_name(POINT_A, POINT_B)], [WEAK_MV])


def test_a_replay_reaches_both_populations_and_spreads_between_them(tmp_path, circuit_config):
    """`input` drives `cortex_a` 0 and `cortex_b` 0, and `cortex_b` 0 then drives `cortex_a` 1."""
    path = _simulation_config(tmp_path, circuit_config, inputs=_replay(tmp_path))

    net = test_module.run_sonata_brian2_trial(path)

    assert sorted(replay.edge_population for replay in net.replay_synapses) == [
        edge_population_name(INPUT, POINT_A),
        edge_population_name(INPUT, POINT_B),
    ]
    times = _spike_times(net)
    npt.assert_allclose(times[POINT_A][0], [2.0], atol=ATOL_MS)
    npt.assert_allclose(times[POINT_B][0], [3.0], atol=ATOL_MS)
    npt.assert_allclose(times[POINT_A][1], times[POINT_B][0] + 0.5, atol=ATOL_MS)

    spikes = bluepysnap.Simulation(path).spikes
    assert sorted(spikes.population_names) == [POINT_A, POINT_B]
    assert sorted(spikes[POINT_A].get().to_numpy()) == [0, 1]
    assert list(spikes[POINT_B].get().to_numpy()) == [0]


def test_an_override_on_one_projection_leaves_the_other(tmp_path, circuit_config):
    """Cutting `input` -> `cortex_b` silences `cortex_b`, and with it `cortex_a` 1."""
    overrides = [{"name": "Cut", "source": INPUT, "target": POINT_B, "delay": 0.0, "weight": 0.0}]
    path = _simulation_config(
        tmp_path, circuit_config, inputs=_replay(tmp_path), connection_overrides=overrides
    )

    times = _spike_times(test_module.run_sonata_brian2_trial(path))

    npt.assert_allclose(times[POINT_A][0], [2.0], atol=ATOL_MS)
    assert not len(times[POINT_A][1])
    assert not len(times[POINT_B][0])


def test_a_clamp_and_a_report_of_one_population(tmp_path, circuit_config):
    """A clamp on `cortex_b` makes it fire and, through it, `cortex_a` 1; the report is its own."""
    inputs = {
        "clamp": {
            "input_type": "current_clamp",
            "module": "linear",
            "amp_start": 1e12,
            "delay": 1.0,
            # Six steps of 0.1 V each, from 0.5 V: enough to cross the 1 V threshold.
            "duration": 0.6,
            "node_set": POINT_B,
        }
    }
    reports = {
        "soma": {
            "cells": POINT_B,
            "sections": "soma",
            "type": "compartment",
            "variable_name": "v",
            "unit": "mV",
            "dt": DT_MS,
            "start_time": 0.0,
            "end_time": 6.0,
        }
    }
    path = _simulation_config(tmp_path, circuit_config, inputs=inputs, reports=reports)

    times = _spike_times(test_module.run_sonata_brian2_trial(path))

    assert len(times[POINT_B][0])
    assert not len(times[POINT_A][0])
    npt.assert_allclose(times[POINT_A][1][0], times[POINT_B][0][0] + 0.5, atol=ATOL_MS)
    report = bluepysnap.Simulation(path).reports["soma"]
    assert report.population_names == [POINT_B]
    assert list(report[POINT_B].node_ids) == [0]
