"""The Brian2 runner's checks of circuits, templates and spike files."""

from pathlib import Path
from types import SimpleNamespace

import h5py
import libsonata
import numpy as np
import numpy.testing as npt
import pytest

import obi_one.scientific.library.simulation.brian2.simulate_brian2 as test_module


def _circuit(types: dict[str, str]) -> SimpleNamespace:
    """A circuit with node populations of the given types."""
    config = SimpleNamespace(
        node_population_properties=lambda name: SimpleNamespace(type=types[name])
    )
    return SimpleNamespace(to_libsonata=config, nodes=SimpleNamespace(population_names=list(types)))


def test_point_populations():
    circuit = _circuit({"b": "brian2_point", "v": "virtual", "a": "brian2_point"})

    assert test_module._point_populations(circuit) == ["a", "b"]


def test_point_populations_refuse_other_types():
    circuit = _circuit({"a": "brian2_point", "b": "biophysical"})

    with pytest.raises(RuntimeError, match="`b` has type `biophysical`"):
        test_module._point_populations(circuit)


def test_point_populations_need_one():
    with pytest.raises(RuntimeError, match="needs a `brian2_point` population"):
        test_module._point_populations(_circuit({"v": "virtual"}))


def test_neuron_template_parameter_per_node_and_in_namespace():
    template = {
        "params": {"model": "dv/dt = -v / tau : volt"},
        "namespace": {"tau": [10, "ms"]},
        "dynamics_params": {"tau": "ms"},
    }

    with pytest.raises(ValueError, match=r"Per-node parameters \['tau'\]"):
        test_module.NeuronTemplate.model_validate(template)


def test_synapse_template_with_dynamics_and_dynamics_params():
    template = {"params": {}, "dynamics": {"w": "mV"}, "dynamics_params": {"w": "mV"}}

    with pytest.raises(ValueError, match="`dynamics_params` or `dynamics`, not both"):
        test_module.SynapseTemplate.model_validate(template)


def test_template_path():
    assert test_module._template_path("models", "json:lif") == Path("models/lif.json")


@pytest.mark.parametrize(
    "template", ["hoc:lif", "lif", "json:", "json:a/b", "json:a\\b", "json:.."]
)
def test_template_path_refuses_names_that_are_not_files(template):
    with pytest.raises(RuntimeError, match="Expecting a model template `json:<name>`"):
        test_module._template_path("models", template)


def test_template_path_needs_a_models_dir():
    with pytest.raises(RuntimeError, match="No `point_neuron_models_dir`"):
        test_module._template_path("", "json:lif")


def _population(tmp_path, library: list[str], indices: list[int]) -> libsonata.NodePopulation:
    """A population whose `model_template` is an enumeration of `library`."""
    path = tmp_path / "nodes.h5"
    with h5py.File(path, "w") as h5:
        population = h5.create_group("/nodes/p")
        population.create_dataset("node_type_id", data=[-1] * len(indices))
        population.create_dataset("0/model_template", data=indices, dtype=np.uint32)
        population.create_dataset(
            "0/@library/model_template", data=library, dtype=h5py.string_dtype()
        )
    return libsonata.NodeStorage(path).open_population("p")


def test_population_template_from_an_enumeration(tmp_path):
    population = _population(tmp_path, ["json:lif"], [0, 0])

    assert test_module._population_template(population) == "json:lif"


def test_population_template_must_be_unique(tmp_path):
    population = _population(tmp_path, ["json:a", "json:b"], [0, 1])

    with pytest.raises(RuntimeError, match=r"`p` needs one model template"):
        test_module._population_template(population)


@pytest.mark.parametrize(
    ("sorting", "expected_ids", "expected_times"),
    [
        ("by_time", [1, 0, 2], [1.0, 2.0, 3.0]),
        ("by_id", [0, 1, 2], [2.0, 1.0, 3.0]),
        ("none", [0, 2, 1], [2.0, 3.0, 1.0]),
    ],
)
def test_write_spikes_sorting(tmp_path, sorting, expected_ids, expected_times):
    spikes = {"p": (np.array([2.0, 3.0, 1.0]), np.array([0, 2, 1]))}

    path = test_module._write_spikes(tmp_path / "spikes.h5", spikes, sorting=sorting)

    with h5py.File(path) as h5:
        npt.assert_array_equal(h5["spikes/p/node_ids"], expected_ids)
        npt.assert_array_equal(h5["spikes/p/timestamps"], expected_times)
