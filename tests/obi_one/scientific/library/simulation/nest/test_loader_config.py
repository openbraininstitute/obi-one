"""Tests for NestSonataNetwork configuration parsing (libsonata; no NEST calls)."""

import logging

import libsonata
import pytest

from obi_one.scientific.library.simulation.nest import constants
from obi_one.scientific.library.simulation.nest.simulate_nest import NestSonataNetwork
from obi_one.utils.io import load_json, write_json

from tests.obi_one.scientific.library.simulation.nest._circuits import (
    write_cells_circuit,
    write_nest_circuit,
)


@pytest.fixture
def circuit(tmp_path):
    return write_nest_circuit(tmp_path)


def test_parses_run_from_simulation_config(circuit):
    net = NestSonataNetwork(circuit.simulation_config)
    assert net.dt == pytest.approx(0.1)
    assert net.tstop == pytest.approx(20.0)
    assert net.config["target_simulator"] == "NEST"


def test_circuit_config_with_separate_sim_config(circuit):
    net = NestSonataNetwork(circuit.circuit_config, circuit.simulation_config)
    assert net.tstop == pytest.approx(20.0)


def test_circuit_config_alone_is_rejected(circuit):
    with pytest.raises(ValueError, match="simulation config"):
        NestSonataNetwork(circuit.circuit_config)


def test_populations_parsed(circuit):
    net = NestSonataNetwork(circuit.simulation_config)
    exc = net.node_populations["exc"]
    assert exc["type"] == constants.TYPE_NEST_POINT
    assert exc["point_neuron_models_dir"].name == "exc"
    assert net.node_populations["input"]["type"] == constants.TYPE_VIRTUAL
    assert net.node_populations["input"]["point_neuron_models_dir"] is None
    assert net.edge_populations["exc__exc"]["type"] == constants.TYPE_NEST_CHEMICAL


def test_load_template(circuit):
    net = NestSonataNetwork(circuit.simulation_config)
    template = net.load_template("exc", "iaf_psc_alpha_type1")
    assert template["model"] == "nest:iaf_psc_alpha"
    with pytest.raises(FileNotFoundError):
        net.load_template("exc", "missing")


def test_components_default_models_dir(circuit):
    config = load_json(circuit.circuit_config)
    del config["networks"]["nodes"][0]["populations"]["exc"]["point_neuron_models_dir"]
    config["components"] = {"point_neuron_models_dir": "$BASE_DIR/model_templates/exc"}
    write_json(config, circuit.circuit_config)
    net = NestSonataNetwork(circuit.simulation_config)
    assert net.node_populations["exc"]["point_neuron_models_dir"].name == "exc"
    assert net.edge_populations["exc__exc"]["point_neuron_models_dir"].name == "exc__exc"
    assert net.load_template("exc", "iaf_psc_alpha_type1")["model"] == "nest:iaf_psc_alpha"


def test_rejects_non_nest_target(circuit):
    sim = load_json(circuit.simulation_config)
    sim["target_simulator"] = "NEURON"
    write_json(sim, circuit.simulation_config)
    with pytest.raises(ValueError, match="target_simulator"):
        NestSonataNetwork(circuit.simulation_config)


def test_rejects_unknown_population_type(circuit):
    config = load_json(circuit.circuit_config)
    config["networks"]["nodes"][0]["populations"]["exc"]["type"] = "single_compartment"
    write_json(config, circuit.circuit_config)
    with pytest.raises(libsonata.SonataError, match="use 'nest_point' or 'virtual'"):
        NestSonataNetwork(circuit.simulation_config)


def test_rejects_unknown_population_type_of_a_partial_config(circuit):
    config = load_json(circuit.circuit_config)
    config["metadata"] = {"status": "partial"}
    config["networks"]["nodes"][0]["populations"]["exc"]["type"] = "single_compartment"
    write_json(config, circuit.circuit_config)
    with pytest.raises(ValueError, match="Unsupported node population type"):
        NestSonataNetwork(circuit.simulation_config)


def test_rejects_point_process_population(circuit):
    config = load_json(circuit.circuit_config)
    config["networks"]["nodes"][0]["populations"]["exc"]["type"] = "point_process"
    write_json(config, circuit.circuit_config)
    with pytest.raises(libsonata.SonataError, match="'point_process' in a NEST circuit"):
        NestSonataNetwork(circuit.simulation_config)


def test_keys_that_nest_ignores_are_reported(circuit, caplog):
    config = load_json(circuit.simulation_config)
    config["conditions"] = {"celsius": 34.0, "v_init": -80.0}
    config["run"].update(
        {"spike_threshold": -30, "integration_method": "euler", "nsteps_block": 1000}
    )
    config["inputs"]["input_spikes"]["represents_physical_electrode"] = True
    write_json(config, circuit.simulation_config)
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    for key in (
        "conditions.celsius",
        "run.spike_threshold",
        "run.integration_method",
        "run.nsteps_block",
    ):
        assert f"'{key}' is ignored by NEST" in caplog.text
    assert "'conditions.v_init' is ignored by NEST" not in caplog.text
    assert (
        "'represents_physical_electrode' is ignored by NEST (inputs ['input_spikes'])"
        in caplog.text
    )


def test_represents_physical_electrode_is_reported_once_for_all_inputs(circuit, caplog):
    config = load_json(circuit.simulation_config)
    spikes = {**config["inputs"]["input_spikes"], "represents_physical_electrode": False}
    config["inputs"] = {"b": spikes, "a": spikes}
    write_json(config, circuit.simulation_config)
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    reports = [r.getMessage() for r in caplog.records if "represents_physical" in r.getMessage()]
    assert reports == ["'represents_physical_electrode' is ignored by NEST (inputs ['a', 'b'])."]


def test_node_set_warns_only_when_it_is_a_subset(tmp_path, caplog):
    circuit = write_cells_circuit(tmp_path, n=3)
    config = load_json(circuit.simulation_config)
    config["node_set"] = "cells"
    write_json(config, circuit.simulation_config)
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    assert "'node_set' is ignored by NEST" not in caplog.text

    config["node_set"] = "first"
    write_json(config, circuit.simulation_config)
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    assert "'node_set' is ignored by NEST" in caplog.text


def test_undefined_node_set_is_warned(circuit, caplog):
    config = load_json(circuit.simulation_config)
    config["node_set"] = "not_a_real_set"
    write_json(config, circuit.simulation_config)
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    assert "'node_set' is ignored by NEST" in caplog.text


def test_no_warning_without_ignored_keys(circuit, caplog):
    with caplog.at_level(logging.WARNING):
        NestSonataNetwork(circuit.simulation_config)
    assert "ignored by NEST" not in caplog.text
