"""Tests for the PD14 SONATA network writer.

Covers ``obi_one/scientific/library/pd14_sonata_network.py``: validation of the configuration,
the derived network parameters, and the SONATA files written by ``create()`` / ``connect()``.
The networks are small (tens of neurons), so each build takes milliseconds.
"""

import copy
import itertools
import json

import h5py
import libsonata
import numpy as np
import pytest

pytest.importorskip("microcircuit")

from obi_one.scientific.library.pd14_sonata_network import SonataNetworkFromConfig

POPULATION = "cortex"
BACKGROUND = "background"
THALAMUS = "thalamus"


def _population(name, num_neurons, synapse_class, **overrides):
    population = {
        "population_name": name,
        "num_neurons": num_neurons,
        "synapse_class": synapse_class,
        "k_ext": 100,
        "mean_rate": 5.0,
        "thalamic_connection_probability": 0.1,
        "x_min": 0.0,
        "x_max": 100.0,
        "y_min": 0.0,
        "y_max": 200.0,
        "z_min": -50.0,
        "z_max": 50.0,
        "v0_mean": -58.0,
        "v0_std": 10.0,
    }
    population.update(overrides)
    return population


def _pathway(source, target, connection_probability=0.2, psp_mean=0.15, weight_rel_std=0.1):
    return {
        "source": {"block_name": source},
        "target": {"block_name": target},
        "connection_probability": connection_probability,
        "psp_mean": psp_mean,
        "weight_rel_std": weight_rel_std,
    }


def _config(**initialize_overrides):
    """A two-population network: block ``a_exc`` (L23E, 40 neurons) and ``b_inh`` (L23I, 10).

    The block names sort as ``a_exc`` < ``b_inh``, so L23E has index 0 and L23I index 1.
    """
    initialize = {
        "n_scaling": 1.0,
        "k_scaling": 1.0,
        "bg_rate": 8.0,
        "psp_ext": 0.15,
        "delay_exc_mean": 1.5,
        "delay_inh_mean": 0.75,
        "delay_rel_std": 0.5,
        "rng_seed": 55,
        "num_th_neurons": 20,
        "psp_th": 0.15,
        "weight_th_rel_std": 0.1,
        "delay_th_mean": 1.5,
        "delay_th_rel_std": 0.5,
        "population_name": POPULATION,
        "background_name": BACKGROUND,
        "thalamus_name": THALAMUS,
        "write_indices": False,
    }
    initialize.update(initialize_overrides)
    return {
        "initialize": initialize,
        "point_neuron_populations": {
            "b_inh": _population("L23I", 10, "INH"),
            "a_exc": _population("L23E", 40, "EXC"),
        },
        "pathway_connection_probabilities": {
            "e_to_e": _pathway("a_exc", "a_exc", 0.1),
            "e_to_i": _pathway("a_exc", "b_inh", 0.2),
            "i_to_e": _pathway("b_inh", "a_exc", 0.3, psp_mean=0.6),
        },
    }


def _build(config, path, **kwargs):
    network = SonataNetworkFromConfig(config, path, **kwargs)
    network.create()
    network.connect()
    return network


def _edges(path, name):
    with h5py.File(path / "edges.h5", "r") as f:
        grp = f["edges"][name]
        return {
            "source": grp["source_node_id"][:],
            "target": grp["target_node_id"][:],
            "weight": grp["0"]["syn_weight"][:],
            "delay": grp["0"]["delay"][:],
            "source_population": grp["source_node_id"].attrs["node_population"],
            "target_population": grp["target_node_id"].attrs["node_population"],
        }


def _psp_peak(weight, c_m, tau_m, tau_syn):
    """Peak membrane deflection (mV) for an exponential current of amplitude ``weight`` (pA),
    from the closed-form solution of the leaky membrane, evaluated on a fine time grid.
    """
    t = np.linspace(0.0, 20.0, 200_001)
    v = (
        weight
        / c_m
        * tau_m
        * tau_syn
        / (tau_m - tau_syn)
        * (np.exp(-t / tau_m) - np.exp(-t / tau_syn))
    )
    return v.max()


class TestConfigValidation:
    @pytest.mark.parametrize(
        ("mutate", "match"),
        [
            (lambda c: c.pop("initialize"), "missing required entry 'initialize'"),
            (lambda c: c["initialize"].pop("bg_rate"), "missing required entry 'bg_rate'"),
            (lambda c: c["initialize"].update(bg_rate=[4.0, 8.0]), "'bg_rate' must be a single"),
            (lambda c: c["initialize"].update(bg_rate=None), "'bg_rate' must be a single"),
            (lambda c: c["initialize"].update(c_m=0.0), "'c_m' must be positive"),
            (lambda c: c["initialize"].update(thalamus_name=["a", "b"]), "single value or None"),
            (lambda c: c.update(point_neuron_populations={}), "At least one point neuron"),
            (
                lambda c: c["point_neuron_populations"]["b_inh"].update(population_name="L23E"),
                "names must be unique",
            ),
            (
                lambda c: c["point_neuron_populations"]["b_inh"].update(synapse_class="GABA"),
                "synapse_class must be one of",
            ),
            (
                lambda c: c["point_neuron_populations"]["b_inh"].update(
                    thalamic_connection_probability=1.0
                ),
                r"probability must be in \[0, 1\)",
            ),
            (
                lambda c: c["point_neuron_populations"]["b_inh"].update(v_th=-70.0),
                "must exceed v_reset",
            ),
            (
                lambda c: c["point_neuron_populations"]["b_inh"].update(t_ref=-1.0),
                "t_ref must not be negative",
            ),
            (
                lambda c: c["pathway_connection_probabilities"].update(
                    bad=_pathway("missing", "a_exc")
                ),
                "source population 'missing' is not in",
            ),
            (
                lambda c: c["pathway_connection_probabilities"].update(
                    bad=_pathway("a_exc", "missing")
                ),
                "target population 'missing' is not in",
            ),
            (
                lambda c: c["pathway_connection_probabilities"].update(
                    dup=_pathway("a_exc", "a_exc")
                ),
                "Duplicate pathway",
            ),
            (
                lambda c: c["pathway_connection_probabilities"]["e_to_e"].update(
                    connection_probability=-0.1
                ),
                r"probability must be in \[0, 1\)",
            ),
            (
                lambda c: c["pathway_connection_probabilities"]["e_to_e"].update(psp_mean=-0.1),
                "psp_mean must not be negative",
            ),
            (
                lambda c: c["pathway_connection_probabilities"]["e_to_e"].update(
                    weight_rel_std=-0.1
                ),
                "weight_rel_std must not be negative",
            ),
            (
                lambda c: c["pathway_connection_probabilities"]["e_to_e"].pop("source"),
                "missing required entry 'source'",
            ),
        ],
    )
    def test_invalid_config_raises(self, tmp_path, mutate, match):
        config = _config()
        mutate(config)
        with pytest.raises(ValueError, match=match):
            SonataNetworkFromConfig(config, tmp_path)

    def test_the_output_directory_is_created(self, tmp_path):
        path = tmp_path / "a" / "b"
        SonataNetworkFromConfig(_config(), path)
        assert path.is_dir()

    def test_connect_before_create_raises(self, tmp_path):
        network = SonataNetworkFromConfig(_config(), tmp_path)
        with pytest.raises(RuntimeError, match=r"create\(\) must be called before connect\(\)"):
            network.connect()

    def test_extra_entries_are_ignored(self, tmp_path):
        config = _config()
        config["type"] = "PD14NetworkWriteSingleConfig"
        config["initialize"]["unrelated"] = [1, 2, 3]
        SonataNetworkFromConfig(config, tmp_path)


class TestDerivedParameters:
    def test_populations_are_ordered_by_block_name(self, tmp_path):
        network = SonataNetworkFromConfig(_config(), tmp_path)
        assert network.population_names == ["L23E", "L23I"]
        assert network.synapse_classes == ["EXC", "INH"]

    def test_connection_probabilities_are_indexed_target_source(self, tmp_path):
        network = SonataNetworkFromConfig(_config(), tmp_path)
        # conn_probs[target][source]; no pathway from L23I to L23I
        np.testing.assert_allclose(network.conn_probs, [[0.1, 0.3], [0.2, 0.0]])

    def test_psp_sign_follows_the_source_synapse_class(self, tmp_path):
        network = SonataNetworkFromConfig(_config(), tmp_path)
        np.testing.assert_allclose(network.PSP_matrix_mean, [[0.15, -0.6], [0.15, 0.0]])
        assert network.weight_matrix_mean[0][0] > 0
        assert network.weight_matrix_mean[0][1] < 0

    def test_delays_follow_the_source_synapse_class(self, tmp_path):
        network = SonataNetworkFromConfig(_config(), tmp_path)
        np.testing.assert_allclose(network.delay_matrix_mean, [[1.5, 0.75], [1.5, 0.75]])

    def test_weights_reproduce_the_configured_psp(self, tmp_path):
        """The PSC weight of a pathway produces a membrane deflection of ``psp_mean``."""
        network = SonataNetworkFromConfig(_config(), tmp_path)
        peak = _psp_peak(network.weight_matrix_mean[0][0], 250.0, 10.0, 0.5)
        assert peak == pytest.approx(0.15, rel=1e-4)
        peak_ext = _psp_peak(network.weight_ext, 250.0, 10.0, 0.5)
        assert peak_ext == pytest.approx(0.15, rel=1e-4)

    def test_custom_membrane_parameters_change_the_weights(self, tmp_path):
        network = SonataNetworkFromConfig(_config(c_m=500.0, tau_m=20.0, tau_syn=2.0), tmp_path)
        peak = _psp_peak(network.weight_matrix_mean[0][0], 500.0, 20.0, 2.0)
        assert peak == pytest.approx(0.15, rel=1e-4)

    def test_synapse_numbers_match_the_connection_probabilities(self, tmp_path):
        """For small probabilities the number of synapses is close to ``p * N_post * N_pre``."""
        network = SonataNetworkFromConfig(_config(), tmp_path)
        expected = network.conn_probs * np.outer([40, 10], [40, 10])
        np.testing.assert_allclose(network.num_synapses, expected, rtol=0.2, atol=1)
        assert network.num_synapses[1][1] == 0

    def test_neuron_numbers_are_scaled(self, tmp_path):
        network = SonataNetworkFromConfig(_config(n_scaling=0.5), tmp_path)
        np.testing.assert_array_equal(network.num_neurons, [20, 5])

    def test_indegree_scaling_rescales_the_weights(self, tmp_path):
        unscaled = SonataNetworkFromConfig(_config(), tmp_path / "unscaled")
        scaled = SonataNetworkFromConfig(_config(k_scaling=0.25), tmp_path / "scaled")
        np.testing.assert_allclose(
            scaled.weight_matrix_mean, unscaled.weight_matrix_mean / np.sqrt(0.25)
        )
        assert scaled.weight_ext == pytest.approx(unscaled.weight_ext / np.sqrt(0.25))
        assert scaled.weight_th == pytest.approx(unscaled.weight_th / np.sqrt(0.25))
        np.testing.assert_array_equal(scaled.ext_indegrees, [25, 25])
        # without indegree scaling there is no compensating DC input
        np.testing.assert_array_equal(unscaled.DC_amp, [0.0, 0.0])
        assert np.all(np.abs(scaled.DC_amp) > 0)

    def test_no_thalamus_without_thalamic_neurons(self, tmp_path):
        network = SonataNetworkFromConfig(_config(num_th_neurons=0), tmp_path)
        assert network.thalamus_name is None
        np.testing.assert_array_equal(network.num_th_synapses, [0, 0])


class TestNodes:
    def test_neuron_nodes(self, tmp_path):
        _build(_config(), tmp_path)
        nodes = libsonata.NodeStorage(str(tmp_path / f"nodes_{POPULATION}.h5"))
        population = nodes.open_population(POPULATION)
        assert population.size == 50

        everything = libsonata.Selection([(0, 50)])
        mtypes = population.get_attribute("mtype", everything)
        assert list(mtypes) == ["L23E"] * 40 + ["L23I"] * 10
        assert set(population.get_attribute("layer", everything)) == {"2/3"}
        synapse_classes = population.get_attribute("synapse_class", everything)
        assert list(synapse_classes) == ["EXC"] * 40 + ["INH"] * 10
        assert set(population.get_attribute("model_type", everything)) == {"nest_point"}
        assert set(population.get_attribute("model_template", everything)) == {"iaf_psc_exp"}

        for coord, (low, high) in (("x", (0, 100)), ("y", (0, 200)), ("z", (-50, 50))):
            values = population.get_attribute(coord, everything)
            assert np.all((values >= low) & (values <= high))

        assert population.get_dynamics_attribute("C_m", everything) == pytest.approx(250.0)
        assert population.get_dynamics_attribute("V_th", everything) == pytest.approx(-50.0)
        assert population.get_dynamics_attribute("I_e", everything) == pytest.approx(0.0)
        v_m = population.get_dynamics_attribute("V_m", everything)
        assert len(set(v_m)) > 1  # drawn from a distribution

    def test_population_neuron_parameters_override_the_defaults(self, tmp_path):
        config = _config()
        config["point_neuron_populations"]["b_inh"].update(v_th=-45.0, t_ref=1.0)
        _build(config, tmp_path)
        population = libsonata.NodeStorage(
            str(tmp_path / f"nodes_{POPULATION}.h5")
        ).open_population(POPULATION)
        v_th = population.get_dynamics_attribute("V_th", libsonata.Selection([(0, 50)]))
        np.testing.assert_allclose(v_th, [-50.0] * 40 + [-45.0] * 10)
        t_ref = population.get_dynamics_attribute("t_ref", libsonata.Selection([(0, 50)]))
        np.testing.assert_allclose(t_ref, [2.0] * 40 + [1.0] * 10)

    def test_layer_is_not_available_for_names_without_a_layer(self, tmp_path):
        config = _config()
        config["point_neuron_populations"]["a_exc"]["population_name"] = "pyramidal"
        _build(config, tmp_path)
        population = libsonata.NodeStorage(
            str(tmp_path / f"nodes_{POPULATION}.h5")
        ).open_population(POPULATION)
        layers = population.get_attribute("layer", libsonata.Selection([(0, 50)]))
        assert list(layers) == ["N/A"] * 40 + ["2/3"] * 10

    def test_virtual_nodes(self, tmp_path):
        _build(_config(), tmp_path)
        for name, size, ext_indegree in (
            (f"{BACKGROUND}_L23E", 40, 100),
            (f"{BACKGROUND}_L23I", 10, 100),
            (THALAMUS, 20, None),
        ):
            population = libsonata.NodeStorage(str(tmp_path / f"nodes_{name}.h5")).open_population(
                name
            )
            assert population.size == size
            selection = libsonata.Selection([(0, size)])
            assert set(population.get_attribute("model_type", selection)) == {"virtual"}
            if ext_indegree is not None:
                values = population.get_attribute("ext_indegree", selection)
                np.testing.assert_array_equal(values, ext_indegree)

    def test_node_sets(self, tmp_path):
        _build(_config(), tmp_path)
        node_sets = json.loads((tmp_path / "node_sets.json").read_text())
        assert node_sets[BACKGROUND] == [f"{BACKGROUND}_L23E", f"{BACKGROUND}_L23I"]
        assert node_sets["Excitatory"] == {"population": POPULATION, "synapse_class": "EXC"}
        assert node_sets["Inhibitory"] == {"population": POPULATION, "synapse_class": "INH"}
        assert node_sets["L23E"] == {"population": POPULATION, "mtype": "L23E"}
        for name in (POPULATION, THALAMUS, f"{BACKGROUND}_L23E"):
            assert node_sets[name] == {"population": name}

    def test_without_background_and_thalamus(self, tmp_path):
        _build(_config(background_name=None, num_th_neurons=0), tmp_path)
        assert sorted(p.name for p in tmp_path.glob("nodes_*.h5")) == [f"nodes_{POPULATION}.h5"]
        node_sets = json.loads((tmp_path / "node_sets.json").read_text())
        assert BACKGROUND not in node_sets
        assert THALAMUS not in node_sets
        with h5py.File(tmp_path / "edges.h5", "r") as f:
            assert list(f["edges"]) == [f"{POPULATION}__{POPULATION}__chemical"]


class TestEdges:
    def test_recurrent_edges(self, tmp_path):
        network = _build(_config(), tmp_path)
        edges = _edges(tmp_path, f"{POPULATION}__{POPULATION}__chemical")
        assert edges["source_population"] == POPULATION
        assert edges["target_population"] == POPULATION
        assert len(edges["source"]) == network.num_synapses.sum()

        exc_source = edges["source"] < 40
        exc_target = edges["target"] < 40
        # per pathway (target, source) counts match the derived synapse numbers
        assert np.sum(exc_target & exc_source) == network.num_synapses[0][0]
        assert np.sum(exc_target & ~exc_source) == network.num_synapses[0][1]
        assert np.sum(~exc_target & exc_source) == network.num_synapses[1][0]
        assert np.sum(~exc_target & ~exc_source) == 0

        assert np.all(edges["weight"][exc_source] > 0)
        assert np.all(edges["weight"][~exc_source] < 0)
        assert np.all(edges["delay"] > 0)

    def test_edges_are_sorted_by_target_then_source_within_each_pathway(self, tmp_path):
        """Each batch is sorted on its own; the pathways are written one after another,
        in the order (target, source) = (0, 0), (0, 1), (1, 0), (1, 1).
        """
        network = _build(_config(), tmp_path)
        edges = _edges(tmp_path, f"{POPULATION}__{POPULATION}__chemical")
        keys = edges["target"].astype(np.int64) * 1000 + edges["source"].astype(np.int64)
        bounds = np.concatenate(([0], np.cumsum(network.num_synapses.ravel())))
        for start, stop in itertools.pairwise(bounds):
            assert np.all(np.diff(keys[start:stop]) >= 0)

    def test_background_edges_are_one_to_one(self, tmp_path):
        network = _build(_config(), tmp_path)
        edges = _edges(tmp_path, f"{BACKGROUND}_L23I__{POPULATION}__chemical")
        np.testing.assert_array_equal(edges["source"], np.arange(10))
        np.testing.assert_array_equal(edges["target"], np.arange(40, 50))
        np.testing.assert_allclose(edges["weight"], network.weight_ext, rtol=1e-6)
        np.testing.assert_allclose(edges["delay"], 1.5)

    def test_thalamic_edges(self, tmp_path):
        network = _build(_config(), tmp_path)
        edges = _edges(tmp_path, f"{THALAMUS}__{POPULATION}__chemical")
        assert len(edges["source"]) == network.num_th_synapses.sum() > 0
        assert np.all(edges["source"] < 20)
        assert np.all(edges["weight"] > 0)

    def test_constant_delays_without_delay_spread(self, tmp_path):
        _build(_config(delay_rel_std=0.0), tmp_path)
        edges = _edges(tmp_path, f"{POPULATION}__{POPULATION}__chemical")
        exc_source = edges["source"] < 40
        np.testing.assert_allclose(edges["delay"][exc_source], 1.5)
        np.testing.assert_allclose(edges["delay"][~exc_source], 0.75)

    def test_small_batches_give_the_same_number_of_edges(self, tmp_path):
        network = _build(_config(), tmp_path, max_batch_size=7)
        edges = _edges(tmp_path, f"{POPULATION}__{POPULATION}__chemical")
        assert len(edges["source"]) == network.num_synapses.sum()

    def test_the_same_seed_gives_the_same_network(self, tmp_path):
        _build(_config(), tmp_path / "first")
        _build(_config(), tmp_path / "second")
        _build(_config(rng_seed=56), tmp_path / "other")
        name = f"{POPULATION}__{POPULATION}__chemical"
        first = _edges(tmp_path / "first", name)
        second = _edges(tmp_path / "second", name)
        other = _edges(tmp_path / "other", name)
        for key in ("source", "target", "weight", "delay"):
            np.testing.assert_array_equal(first[key], second[key])
        assert not np.array_equal(first["weight"], other["weight"])

    def test_edge_indices_are_written_on_request(self, tmp_path):
        _build(_config(write_indices=True), tmp_path / "indexed")
        _build(_config(), tmp_path / "plain")
        name = f"{POPULATION}__{POPULATION}__chemical"
        with h5py.File(tmp_path / "indexed" / "edges.h5", "r") as f:
            assert "indices" in f["edges"][name]
        with h5py.File(tmp_path / "plain" / "edges.h5", "r") as f:
            assert "indices" not in f["edges"][name]


class TestCircuitConfig:
    def test_circuit_config_is_valid_sonata(self, tmp_path):
        _build(_config(), tmp_path)
        circuit = libsonata.CircuitConfig.from_file(str(tmp_path / "circuit_config.json"))
        assert circuit.node_populations == {
            POPULATION,
            THALAMUS,
            f"{BACKGROUND}_L23E",
            f"{BACKGROUND}_L23I",
        }
        assert circuit.edge_populations == {
            f"{POPULATION}__{POPULATION}__chemical",
            f"{THALAMUS}__{POPULATION}__chemical",
            f"{BACKGROUND}_L23E__{POPULATION}__chemical",
            f"{BACKGROUND}_L23I__{POPULATION}__chemical",
        }
        assert circuit.node_population(POPULATION).size == 50

    def test_circuit_config_content(self, tmp_path):
        _build(_config(n_scaling=0.5, k_scaling=0.5), tmp_path)
        config = json.loads((tmp_path / "circuit_config.json").read_text())
        assert config["target_simulator"] == "NEST"
        neuron_entry = next(
            n for n in config["networks"]["nodes"] if POPULATION in n["populations"]
        )
        assert neuron_entry["populations"][POPULATION] == {
            "type": "nest_point",
            "point_neuron_models_dir": f"$BASE_DIR/model_templates/{POPULATION}",
        }
        edge_types = {p["type"] for p in config["networks"]["edges"][0]["populations"].values()}
        assert edge_types == {"nest_chemical"}
        assert config["metadata"]["N_scaling"] == pytest.approx(0.5)
        assert config["metadata"]["K_scaling"] == pytest.approx(0.5)
        assert config["metadata"]["rng_seed"] == 55

    def test_model_templates(self, tmp_path):
        _build(_config(), tmp_path)
        templates = tmp_path / "model_templates"
        neuron = json.loads((templates / POPULATION / "iaf_psc_exp.json").read_text())
        assert neuron["model"] == "nest:iaf_psc_exp"
        assert neuron["dynamics_params"]["C_m"] == "pF"
        edge_dir = templates / f"{POPULATION}__{POPULATION}__chemical"
        synapse = json.loads((edge_dir / "static_synapse.json").read_text())
        assert synapse == {"model": "nest:static_synapse"}

    def test_store_metadata_writes_the_config(self, tmp_path):
        config = _config()
        network = SonataNetworkFromConfig(copy.deepcopy(config), tmp_path)
        network.store_metadata()
        assert json.loads((tmp_path / "config.json").read_text()) == config
