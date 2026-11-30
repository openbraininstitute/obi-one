"""Integration tests for NestSonataNetwork.Create (real NEST)."""

import pytest

from obi_one.scientific.library.simulation.nest.nest_import import nest
from obi_one.scientific.library.simulation.nest.simulate_nest import NestSonataNetwork
from obi_one.utils.io import load_json, write_json

from tests.obi_one.scientific.library.simulation.nest._circuits import write_nest_circuit


@pytest.fixture
def nest_circuit(tmp_path):
    return write_nest_circuit(tmp_path)


@pytest.fixture
def net(nest_circuit) -> NestSonataNetwork:
    return NestSonataNetwork(nest_circuit.simulation_config)


def _as_list(value):
    return list(value) if isinstance(value, (list, tuple)) else [value]


def test_node_types_get_their_template_params(net):
    exc = net.Create()["exc"]
    assert len(exc) == 4
    assert set(_as_list(exc.get("model"))) == {"iaf_psc_alpha"}
    assert _as_list(exc.get("V_th")) == pytest.approx([-50.0, -50.0, -45.0, -45.0])
    assert _as_list(exc.get("C_m")) == pytest.approx([200.0, 200.0, 250.0, 250.0])


def test_virtual_populations_get_no_nodes(net):
    collections = net.Create()
    assert set(collections) == {"exc"}
    assert net.replay_collections == {}


def test_explicit_v_init_sets_the_initial_membrane_potential(nest_circuit):
    config = load_json(nest_circuit.simulation_config)
    config["conditions"] = {"v_init": -55.0}
    write_json(config, nest_circuit.simulation_config)
    exc = NestSonataNetwork(nest_circuit.simulation_config).Create()["exc"]
    assert _as_list(exc.get("V_m")) == pytest.approx([-55.0] * 4)


def test_without_v_init_the_model_resting_potential_is_kept(net):
    model_rest = float(nest.GetDefaults("iaf_psc_alpha")["V_m"])
    assert model_rest != pytest.approx(-80.0)  # libsonata's default when conditions is absent
    assert _as_list(net.Create()["exc"].get("V_m")) == pytest.approx([model_rest] * 4)
