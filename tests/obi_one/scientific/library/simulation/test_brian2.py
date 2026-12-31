"""Tests for brian2 simulator

* using a synthetic `drosophila` model, 3 neurons, w/ all to all connectivity
* see `tests/obi_one/scientific/library/simulation/data/create_data.py`
* model is a simple exponential decay, where spikes cause an increase of `w` to the voltage
"""

import copy
import gc
import json
import math
import re
from pathlib import Path
from types import SimpleNamespace

import bluepysnap
import brian2.units
import h5py
import libsonata
import numpy as np
import numpy.testing as npt
import pytest
from brian2.utils.logger import catch_logs

import obi_one.scientific.library.simulation.brian2.simulate_brian2 as test_module
import obi_one.scientific.library.simulation.progress as simulation_progress

DATA = Path(__file__).parent / "data"


@pytest.mark.parametrize(
    ("ids", "times", "expected"),
    [
        ([1, 2, 3], [10.0, 20, 30], [False, False, False]),
        ([1, 2, 3], [10.0, 20.0, 30.0], [False, False, False]),
        ([1, 2, 1], [10.0, 11.0, 50.0], [False, False, False]),
        ([1, 1, 2], [10.0, 20.0, 50.0], [False, False, False]),
        ([1, 1], [10.0, 10.5], [False, True]),
        ([2, 1, 1, 2], [5.0, 10.0, 11.0, 5.1], [False, False, True, True]),
        ([1, 1, 1], [10.0, 12.0, 14.0], [False, False, False]),
        # Time steps of 2 ms: 10 and 11 are in one, 12 in the next
        ([1, 1, 1], [10.0, 11.0, 12.0], [False, True, False]),
        # and so for each cell; 13 and 14 are in different steps, although 1 ms apart
        (
            [1, 2, 1, 2, 1, 2],
            [10.0, 10.0, 11.0, 13.0, 12.0, 14.0],
            [False, False, True, False, False, False],
        ),
    ],
)
def test_get_close_spikes(ids, times, expected):
    np.testing.assert_array_equal(
        test_module._get_close_spikes(np.array(ids), np.array(times), 2.0), expected
    )


@pytest.mark.parametrize("offset", [0.0, 1.9])
def test_get_close_spikes_keeps_a_train_one_step_apart(offset):
    """Spikes `dt` apart are kept, whatever the rounding of their times."""
    times = np.arange(1, 12) / 10 + offset
    ids = np.zeros(len(times), dtype=np.uint64)
    assert not test_module._get_close_spikes(ids, times, 0.1).any()


@pytest.mark.parametrize("offset", [0.0, 1.9])
def test_get_close_spikes_thins_a_faster_train_to_one_spike_per_step(offset):
    """Of a train twice as fast as `dt`, every other spike is kept, whatever the rounding."""
    times = np.arange(20) / 20 + offset
    ids = np.zeros(len(times), dtype=np.uint64)
    kept = ~test_module._get_close_spikes(ids, times, 0.1)
    npt.assert_array_equal(kept, np.arange(20) % 2 == 0)


@pytest.mark.parametrize("start", [100.0, 1000.0])
def test_get_close_spikes_keeps_a_float32_train_one_step_apart(start):
    """A float32 train `dt` apart is kept whole, as Brian2 accepts and fires all of it."""
    times = (start + np.arange(11) * 0.1).astype(np.float32)
    ids = np.zeros(len(times), dtype=np.uint64)
    assert not test_module._get_close_spikes(ids, times, 0.1).any()


def test_kept_spikes_are_one_per_brian2_step():
    """Spikes almost `dt` apart in one Brian2 time step: one is dropped, so Brian2 runs."""
    ids = np.zeros(2, dtype=np.uint64)
    times = np.array([0.09990001, 0.19989991])
    keep = ~test_module._get_close_spikes(ids, times, 0.1)
    npt.assert_array_equal(keep, [True, False])

    brian2.start_scope()
    generator = brian2.SpikeGeneratorGroup(
        1, ids[keep], times[keep] * brian2.units.ms, dt=0.1 * brian2.units.ms
    )
    monitor = brian2.SpikeMonitor(generator)
    brian2.Network(generator, monitor).run(1 * brian2.units.ms)
    assert monitor.num_spikes == 1


# `models/drosophila.json` is a normalised LIF: it resets at 0 V and fires at 1 V, so its
# neurons start halfway between rather than at a membrane potential in millivolts. `v_init`
# now takes precedence over the template, so the tests that expect spiking state that same
# 0.5 V starting point themselves -- expressed in mV, as the SONATA field is.
NORMALISED_MODEL_V_INIT_MV = 500.0


def _run_simulation(
    tmp_path, config, *, plot_voltage: bool = False
) -> tuple[bluepysnap.Simulation, test_module.Brian2Network]:
    if plot_voltage:
        if "reports" in config:
            reports = config["reports"]
        else:
            reports = config["reports"] = {}

        reports["test_plot"] = {
            "sections": "soma",
            "type": "compartment",
            "variable_name": "v",
            "unit": "mV",
            "dt": config["run"]["dt"],
            "start_time": 0,
            "end_time": config["run"]["tstop"],
        }

    path = tmp_path / "simulation_config.json"
    with path.open("w") as fd:
        json.dump(config, fd)

    net = test_module.run_sonata_brian2_trial(path)

    sim_config = bluepysnap.Simulation(path)

    if plot_voltage:
        import matplotlib.pyplot as plt  # ruff: ignore[import-outside-top-level]

        sim_config.reports["test_plot"].filter().trace(plot_type="all")
        plt.savefig(tmp_path / "test.png")
        plt.close()

    return sim_config, net


def test_no_stim_or_report(tmp_path):
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
    }
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    for i in range(3):
        assert not spikes[i].any()


@pytest.fixture
def codegen_target():
    """Set Brian2's code generation target for one test; tests otherwise run on numpy."""
    previous = brian2.prefs.codegen.target

    def use(target: str) -> None:
        brian2.prefs.codegen.target = target

    yield use
    brian2.prefs.codegen.target = previous


def test_cython_gives_the_numpy_spikes(tmp_path, codegen_target):
    """Production compiles Brian2 code with Cython; tests run it on numpy (tests/conftest.py)."""
    # A clamp needs fewer code objects than a replay, and each takes seconds to compile in CI.
    config = {
        "run": {"tstop": 1.0, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "clamp": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 1e12,
                "delay": 0.1,
                "duration": 0.3,
                "node_set": "All",
            },
        },
    }
    spikes = {}
    for target in ("cython", "numpy"):
        codegen_target(target)
        (tmp_path / target).mkdir()
        net = _run_simulation(tmp_path / target, config)[1]
        assert (
            net.spike_monitors["drosophila"].codeobj.__class__.__name__.lower().startswith(target)
        )
        trains = net.spike_monitors["drosophila"].spike_trains()
        spikes[target] = {
            node: np.asarray(train / brian2.units.ms) for node, train in trains.items()
        }

    assert any(len(train) for train in spikes["numpy"].values())
    assert spikes["cython"].keys() == spikes["numpy"].keys()
    for node, train in spikes["numpy"].items():
        npt.assert_array_equal(spikes["cython"][node], train)


def test_v_init_overrides_the_template_initial_voltage(tmp_path):
    """The simulation config's `v_init` wins over a template that specifies its own `v`.

    `models/drosophila.json` sets `initial.v` to 0.5 volt, so applying the template's initial
    values after `v_init` would leave the config's Initial Voltage with no effect.
    """
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "conditions": {"v_init": -80.0},
    }
    path = tmp_path / "simulation_config.json"
    with path.open("w") as fd:
        json.dump(config, fd)

    simulation = bluepysnap.Simulation(path)
    neurons = test_module._create_neurons(simulation, test_module.Inputs(simulation))["drosophila"]

    npt.assert_allclose(neurons.v / brian2.units.mV, -80.0)


def test_spike_replay(tmp_path):
    # One spike per dt, all of which are replayed, whatever the rounding of their times
    timestamps = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.1])
    node_ids = np.array([0] * len(timestamps))
    path = test_module._write_spikes(
        tmp_path / "spikes.h5",
        {"drosophila": (timestamps, node_ids)},
    )
    config = {
        # tstop past the asserted 0.4 ms spike and before the next; 1.9 ms later when delay=1.9.
        "run": {"tstop": 1.0, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "replay": {
                "input_type": "spikes",
                "module": "synapse_replay",
                "delay": 0.0,
                "duration": 400.0,
                "spike_file": str(path),
                "node_set": "All",
            },
        },
    }

    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert len(spikes[0]) == 0
    # one dt after the third spike takes 1 and 2 past threshold
    npt.assert_allclose(spikes[1], np.array([0.4]) * brian2.units.msecond)
    assert spikes[1] == spikes[2]

    # limit duration, should have no spikes
    config["inputs"]["replay"]["duration"] = 0.1
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    for i in range(3):
        assert not spikes[i].any()

    # Spike times are absolute: a delay drops the spikes before it, rather than shifting them.
    # Run past the time a shifted replay would make 1 and 2 fire (1.9 + 0.4 = 2.3 ms).
    config["inputs"]["replay"]["duration"] = 400
    config["inputs"]["replay"]["delay"] = 1.9
    config["run"]["tstop"] = 1.9 + 1.0
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    for i in range(3):
        assert not spikes[i].any()

    # the same spikes 1.9 ms later in the file are replayed
    config["inputs"]["replay"]["spike_file"] = str(
        test_module._write_spikes(
            tmp_path / "late_spikes.h5", {"drosophila": (timestamps + 1.9, node_ids)}
        )
    )
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert len(spikes[0]) == 0
    # 1.9 since the spikes are 1.9 later: the voltage has decayed in the meantime, but the third
    # spike still takes 1 and 2 past threshold
    npt.assert_allclose(spikes[1], np.array([1.9 + 0.4]) * brian2.units.msecond)
    assert spikes[1] == spikes[2]

    # set *target* node_set to only include 0, this means no spikes should be delivered
    config["inputs"]["replay"]["node_set"] = "0"
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    for i in range(3):
        assert not spikes[i].any()


def _poisson_config(node_set, rate=10000):
    # at dt = 0.1 ms, a rate of 10 kHz kicks every targeted neuron on every step, so the spike
    # times do not depend on how the random stream is drawn
    return {
        "run": {"tstop": 0.5, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "poisson": {
                "input_type": "spikes",
                "module": "poisson",
                "node_set": node_set,
                "delay": 0.0,
                "duration": 1000,
                "rate": rate,
                "weight": 1000,
            }
        },
    }


def test_poisson(tmp_path):
    config = _poisson_config("0")
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    # the kick at t=0 takes the neuron over threshold, which is detected on the next step
    npt.assert_allclose(spikes[0][0] / brian2.units.ms, 0.1)

    # delay the onset of poisson stim
    config["inputs"]["poisson"]["delay"] = 0.1
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    npt.assert_allclose(spikes[0][0] / brian2.units.ms, 0.1 + 0.1)

    # stop the stim before the neuron could spike a second time
    config["inputs"]["poisson"]["delay"] = 0.0
    config["inputs"]["poisson"]["duration"] = 0.3
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert spikes[0] == [0.1] * brian2.units.ms

    # have duration too short to kick at all
    config["inputs"]["poisson"]["duration"] = 0.0
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert len(spikes[0]) == 0


def test_poisson_non_contiguous_node_set(tmp_path):
    """A node set spanning several id ranges gets one Poisson source per neuron, wired to it."""
    node_sets_path = tmp_path / "node_sets.json"
    node_sets_path.write_text(json.dumps({"ends": {"population": "drosophila", "node_id": [0, 2]}}))
    config = _poisson_config("ends") | {"node_sets_file": str(node_sets_path)}

    _, net = _run_simulation(tmp_path, config)
    spikes = dict(net.spike_monitors["drosophila"].spike_trains().items())

    # 0 and 2 are kicked directly; 1 is not, so it can only fire later, from their synapses
    npt.assert_allclose([spikes[0][0] / brian2.units.ms, spikes[2][0] / brian2.units.ms], 0.1)
    assert all(t > 0.1 * brian2.units.ms for t in spikes[1])

    (poisson,) = {e.func for e in net.events if isinstance(e.func, test_module.InputPoisson)}
    sources, kicks = poisson._inputs
    assert len(sources) == 2
    npt.assert_array_equal(kicks.i[:], [0, 1])
    npt.assert_array_equal(kicks.j[:], [0, 2])


def test_poisson_without_duration(tmp_path):
    """A zero-length stimulus does nothing, and leaves no unused brian2 objects to warn about."""
    config = _poisson_config("0")
    config["inputs"]["poisson"]["duration"] = 0.0

    with catch_logs() as logs:
        _, net = _run_simulation(tmp_path, config)
        gc.collect()  # brian2 warns about unused objects when they are collected

    assert not net.spike_monitors["drosophila"].num_spikes
    assert not [message for _, _, message in logs if "never included in a network" in message]


def test_poisson_compartment_set_unsupported(tmp_path):
    config = {
        "run": {"tstop": 1, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "poisson": {
                "input_type": "spikes",
                "module": "poisson",
                "delay": 0.0,
                "duration": 1000,
                "rate": 100,
                "weight": 50,
                "compartment_set": "dendrite",
            }
        },
    }
    with pytest.raises(RuntimeError, match="compartment_set"):
        _run_simulation(tmp_path, config)


def test_current_stim(tmp_path):
    config = {
        "run": {"tstop": 2, "dt": 0.01, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 3000000000,
                "delay": 0.1,
                "duration": 4,
                "node_set": "0",
            }
        },
    }

    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert len(spikes[0]) == 1
    assert 0 == len(spikes[1]) == len(spikes[2])


def test_current_stim_groupby(tmp_path):
    # current stims with the same target node_set will have their currents summed
    # this assumes the dt is constant, but this is true since they are compared to the simulation dt
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 3000000000,
                "node_set": "0",
                "delay": 0,
                "duration": 4,
            }
        },
    }

    spikes0 = dict(
        _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"].spike_trains().items()
    )

    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear0": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 1500000000,
                "node_set": "0",
                "delay": 0,
                "duration": 4,
            },
            "linear1": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 1500000000,
                "node_set": "0",
                "delay": 0,
                "duration": 4,
            },
        },
    }
    spikes1 = dict(
        _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"].spike_trains().items()
    )

    assert len(spikes0[0]) == 1 == len(spikes1[0])
    npt.assert_equal(spikes0[0], spikes1[0])
    assert 0 == len(spikes0[1]) == len(spikes0[2])
    assert 0 == len(spikes1[1]) == len(spikes1[2])


def test_linear_current_stim():
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 0,
                "amp_end": 4,
                "delay": 0,
                "duration": 4,
                "node_set": "0",
            }
        },
    }

    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    t = test_module.Linear(sc.input("linear"))
    res = t._get_currents(dt=1, simulation_length=5)
    npt.assert_array_equal(res, [0.0, 1.0, 2.0, 3.0, 0.0, 0.0])

    config["inputs"]["linear"]["delay"] = 1
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    t = test_module._create_input(sc.input("linear"))
    res = t._get_currents(dt=1, simulation_length=5)
    npt.assert_array_equal(res, [0.0, 0.0, 1.0, 2.0, 3.0, 0.0])


def _linear_currents(amp_start, amp_end, delay, duration, simulation_length, dt):
    config = {
        "run": {"tstop": simulation_length, "dt": dt, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": amp_start,
                "amp_end": amp_end,
                "delay": delay,
                "duration": duration,
                "node_set": "0",
            }
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    return test_module.Linear(sc.input("linear"))._get_currents(dt, simulation_length)


@pytest.mark.parametrize("dt", [1.0, 0.1])
def test_linear_current_stim_ends_after_duration(dt):
    """A step from 200 to 800 ms is on over [200, 800), as `Pulse` and NEST inject it."""
    res = _linear_currents(1.0, 1.0, 200, 600, 1000, dt)
    on = np.flatnonzero(res) * dt
    assert on[0] == pytest.approx(200)
    assert on[-1] == pytest.approx(800 - dt)
    assert res.sum() * dt == pytest.approx(600)


@pytest.mark.parametrize("dt", [1.0, 0.1])
def test_linear_and_pulse_inject_the_same_window(dt):
    """A constant clamp and a single pulse as long as it are on over the same steps."""
    linear = _linear_currents(1.0, 1.0, 200, 600, 1000, dt)
    config = {
        "run": {"tstop": 1000, "dt": dt, "random_seed": 42},
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "pulse": {
                "input_type": "current_clamp",
                "module": "pulse",
                "amp_start": 1.0,
                "width": 600,
                "frequency": 1,
                "delay": 200,
                "duration": 600,
                "node_set": "0",
            }
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    pulse = test_module.Pulse(sc.input("pulse"))._get_currents(dt, 1000)
    npt.assert_array_equal(np.flatnonzero(linear), np.flatnonzero(pulse))


def test_linear_current_stim_ramp_stops_at_the_end():
    """A ramp from 0 to 1 nA over 200-600 ms is halfway at 400 ms and off from 600 ms."""
    res = _linear_currents(0.0, 1.0, 200, 400, 1000, 1.0)
    assert res[400] == pytest.approx(0.5)
    assert res[599] == pytest.approx(399 / 400)
    assert not res[600:].any()


def test_linear_current_stim_past_the_end_of_the_run():
    """A ramp cut by the end of the run stops at the value it has reached by then."""
    res = _linear_currents(1.0, 2.0, 600, 800, 1000, 1.0)
    assert not res[599]
    assert res[600] == pytest.approx(1.0)
    assert res[1000] == pytest.approx(1.5)


@pytest.mark.parametrize(
    ("delay", "duration", "expected"),
    [
        # (0.1 + 0.2) / 0.1 == 3.0000000000000004, which a ceil would end a step late.
        (0.1, 0.2, (1, 3, 3)),
        (0.2, 0.4, (2, 6, 6)),
        (0.3, 1.2, (3, 15, 15)),
        (0.5, 1.0, (5, 15, 15)),
        # Cut by the end of the run, which the ramp of `Linear` still needs.
        (0.5, 2.0, (5, 21, 25)),
    ],
)
def test_window_rounds_to_the_nearest_step(delay, duration, expected):
    assert test_module._window(delay, duration, 0.1, 21) == expected


def test_linear_current_stim_does_not_end_a_step_late():
    """A clamp from 0.1 ms for 0.2 ms at dt 0.1 is on for two steps, not three."""
    res = _linear_currents(1.0, 1.0, 0.1, 0.2, 1, 0.1)
    npt.assert_array_equal(np.flatnonzero(res), [1, 2])


def test_pulse_starts_do_not_drift():
    """Pulses every 1/3 ms at dt 0.1 start at the steps nearest 0, 1/3, 2/3 and 1 ms."""
    config = {
        "run": {"tstop": 1.2, "dt": 0.1, "random_seed": 42},
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "pulse": {
                "input_type": "current_clamp",
                "module": "pulse",
                "amp_start": 1.0,
                "width": 0.1,
                "frequency": 3000,
                "delay": 0,
                "duration": 1.2,
                "node_set": "0",
            }
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    res = test_module.Pulse(sc.input("pulse"))._get_currents(0.1, 1.2)
    npt.assert_array_equal(np.flatnonzero(res), [0, 3, 7, 10])


# `frequency` is in hertz while `dt`, `delay`, `width` and `duration` are in milliseconds, so a
# pulse every 0.5 ms is 2000 Hz, not 2 Hz. See `test_pulse_frequency_is_in_hertz` for a case at a
# rate a caller would actually ask for.
@pytest.mark.parametrize(
    ("delay", "width", "frequency", "duration", "expected"),
    [
        (0, 0.2, 2000, 2, [1, 1, 0, 0, 0, 1, 1, 0, 0, 0, 1]),
        (0.1, 0.2, 2000, 2, [0, 1, 1, 0, 0, 0, 1, 1, 0, 0, 0]),
        (0.4, 0.2, 2000, 2, [0, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1]),
        (0.3, 0.2, 500, 2, [0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0]),
        (0, 0.1, 2000, 2, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]),
        (0, 0.1, 2000, 0.5, [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
    ],
)
def test_pulse_current_stim(delay, width, frequency, duration, expected):
    config = {
        "run": {"tstop": 1, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "pulse": {
                "input_type": "current_clamp",
                "module": "pulse",
                "frequency": frequency,
                "amp_start": 1,
                "width": width,
                "delay": delay,
                "duration": duration,
                "node_set": "sugar",
            },
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    t = test_module._create_input(sc.input("pulse"))
    res = t._get_currents(dt=config["run"]["dt"], simulation_length=config["run"]["tstop"])
    npt.assert_array_equal(res, expected)


# As above: one cycle per millisecond is 1000 Hz. See `test_sinusoidal_frequency_is_in_hertz`.
@pytest.mark.parametrize(
    ("delay", "frequency", "duration", "expected"),
    [
        (0, 1000, 2, [0, 1, 0, -1, 0, 1, 0, -1, 0]),
        (0.25, 1000, 2, [0, 0, 1, 0, -1, 0, 1, 0, -1]),
        (0, 1000, 1, [0, 1, 0, -1, 0, 0, 0, 0, 0]),
        (0.25, 1000, 0.5, [0, 0, 1, 0, 0, 0, 0, 0, 0]),
    ],
)
def test_sinusoidal_current_stim(delay, frequency, duration, expected):
    config = {
        "run": {"tstop": 2, "dt": 0.25, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "sinusoidal": {
                "input_type": "current_clamp",
                "module": "sinusoidal",
                "frequency": frequency,
                "amp_start": 1,
                "dt": 0.25,
                "delay": delay,
                "duration": duration,
                "node_set": "Mosaic",
            },
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    t = test_module._create_input(sc.input("sinusoidal"))
    res = t._get_currents(dt=config["run"]["dt"], simulation_length=config["run"]["tstop"])
    npt.assert_almost_equal(res, expected)


def test_sinusoidal_frequency_is_in_hertz():
    """A 10 Hz sinusoid completes 2 cycles in 200 ms, not 2000."""
    config = {
        "run": {"tstop": 200, "dt": 0.25, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "sinusoidal": {
                "input_type": "current_clamp",
                "module": "sinusoidal",
                "frequency": 10,
                "amp_start": 1,
                "dt": 0.25,
                "delay": 0,
                "duration": 200,
                "node_set": "Mosaic",
            },
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    res = test_module._create_input(sc.input("sinusoidal"))._get_currents(
        dt=0.25, simulation_length=200
    )

    # Two full cycles over 200 ms means four sign changes back to zero, so count the upward
    # zero crossings rather than comparing against a hand-written array of 800 samples.
    upward_crossings = np.sum((res[:-1] <= 0) & (res[1:] > 0))
    assert upward_crossings == 2

    # Peak a quarter of a cycle (25 ms) in, trough three quarters (75 ms) in.
    npt.assert_almost_equal(res[int(25 / 0.25)], 1.0, decimal=5)
    npt.assert_almost_equal(res[int(75 / 0.25)], -1.0, decimal=5)


def test_pulse_frequency_is_in_hertz():
    """A 10 Hz pulse train fires every 100 ms, not every 0.1 ms."""
    config = {
        "run": {"tstop": 200, "dt": 0.25, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "pulse": {
                "input_type": "current_clamp",
                "module": "pulse",
                "frequency": 10,
                "amp_start": 1,
                "width": 5,
                "delay": 0,
                "duration": 200,
                "node_set": "sugar",
            },
        },
    }
    sc = libsonata.SimulationConfig(json.dumps(config), ".")
    res = test_module._create_input(sc.input("pulse"))._get_currents(dt=0.25, simulation_length=200)

    pulse_starts = np.flatnonzero((res[1:] > 0) & (res[:-1] == 0)) + 1
    # Pulses begin at 0 and 100 ms. The one at t=0 has no preceding zero to rise from, and the
    # third would land on the exclusive end of the 200 ms window.
    npt.assert_array_equal(pulse_starts * 0.25, [100.0])
    npt.assert_almost_equal(res[0], 1.0)
    # 5 ms wide at 0.25 ms per sample.
    assert np.sum(res > 0) == 2 * int(5 / 0.25)


def test_current_stim_report(tmp_path):
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 3000,
                "delay": 0.1,
                "duration": 4,
                "node_set": "0",
            }
        },
        "reports": {
            "soma0": {
                "sections": "soma",
                "type": "compartment",
                "variable_name": "v",
                "unit": "mV",
                "dt": 0.1,
                "start_time": 0,
                "end_time": 5,
            },
            "soma1": {
                "sections": "soma",
                "type": "compartment",
                "variable_name": "v",
                "unit": "mV",
                "dt": 0.1,
                "start_time": 0,
                "end_time": 5,
                "cells": "0",
            },
        },
    }
    simulation, _ = _run_simulation(tmp_path, config)
    soma0 = simulation.reports["soma0"].filter().report.copy()
    assert soma0.shape == (20, 3)
    assert (soma0.iloc[0] == [500, 500, 500]).all()  # all cells start at 500mv
    assert np.all(soma0.iloc[1] == soma0.iloc[1].iloc[0])  # no stimulus yet, all remain the same
    assert soma0.iloc[2].iloc[0] != soma0.iloc[2].iloc[1]  # 0 is being stimulated
    assert soma0.iloc[2].iloc[1] == soma0.iloc[2].iloc[2]

    # record a nodeset of a single cell
    soma1 = simulation.reports["soma1"].filter().report.copy()
    assert soma1.shape == (20, 1)
    npt.assert_allclose(soma1["drosophila", 0], soma0["drosophila", 0])


def test_time_window_report(tmp_path):
    """A window holds (end - start) / dt frames, each the full report's frame at that time.

    SONATA reports are end-exclusive: libsonata reads frames at `start + k * dt` for `t < end`,
    so an extra frame at `end` is dropped by it but not by a reader of the raw dataset.

    One Brian2 run covers every window case: whole run, interior, float-edge start, and past tstop.
    """
    dt = 0.1
    # (report name, start, end, first_frame, frame_count)
    windows = (
        ("window_full", 0.0, 2.0, 0, 20),
        ("window_interior", 0.5, 1.5, 5, 10),  # used to get a frame at `end_time` as well
        ("window_float_edge", 0.3, 0.7, 3, 4),  # 0.3 / 0.1 == 2.999…, floor() put a frame early
        ("window_past_tstop", 1.0, 5.0, 10, 10),  # a window running past tstop ends with the run
    )
    config = {
        "run": {"tstop": 2, "dt": dt, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 3000,
                "delay": 0.1,
                "duration": 4,
                "node_set": "0",
            }
        },
        "reports": {
            name: {
                "sections": "soma",
                "type": "compartment",
                "variable_name": "v",
                "unit": "mV",
                "dt": dt,
                "start_time": start,
                "end_time": end,
            }
            for name, start, end in (("full", 0, 2), *((n, s, e) for n, s, e, _, _ in windows))
        },
    }
    simulation, _ = _run_simulation(tmp_path, config)

    full = libsonata.ElementReportReader(simulation.to_libsonata.report("full").file_name)
    full = full["drosophila"].get()

    for name, _start, _end, first_frame, frame_count in windows:
        path = simulation.to_libsonata.report(name).file_name
        with h5py.File(path) as h5:
            assert h5["report/drosophila/data"].shape == (frame_count, 3)
            npt.assert_allclose(
                h5["report/drosophila/mapping/time"][:],
                [first_frame * dt, (first_frame + frame_count) * dt, dt],
            )

        window = libsonata.ElementReportReader(path)["drosophila"].get()
        npt.assert_allclose(window.times, (first_frame + np.arange(frame_count)) * dt)
        npt.assert_array_equal(
            np.asarray(window.data), np.asarray(full.data)[first_frame : first_frame + frame_count]
        )


def test_current_stim_report_failure(tmp_path):
    config: dict = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "reports": {
            "soma0": {
                "sections": "soma",
                "type": "compartment",
                "variable_name": "v",
                "unit": "mV",
                "dt": 0.1,
                "start_time": 0,
                "end_time": 5,
            },
        },
    }

    c = copy.deepcopy(config)
    c["reports"]["soma0"]["sections"] = "all"
    with pytest.raises(TypeError):
        _run_simulation(tmp_path, c)

    c = copy.deepcopy(config)
    c["reports"]["soma0"]["variable_name"] = "i"
    with pytest.raises(RuntimeError):
        _run_simulation(tmp_path, c)

    c = copy.deepcopy(config)
    c["reports"]["soma0"]["dt"] = 1
    with pytest.raises(RuntimeError):
        _run_simulation(tmp_path, c)

    c = copy.deepcopy(config)
    c["reports"]["soma0"]["enabled"] = False
    _run_simulation(tmp_path, c)


def test_connection_override(tmp_path):
    config = {
        # Assertions are absence of spikes; keep short (setup dominates Brian2 wall time).
        "run": {"tstop": 1.0, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            # will cause spikes in `0`, which will make 1 & 2 spike, normally...
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 12000,
                "delay": 0,
                "duration": 4,
                "node_set": "0",
            },
        },
        "connection_overrides": [
            # ...but disconnect 0 from other neurons
            {"name": "Disconnect0", "source": "0", "target": "All", "delay": 0.0, "weight": 0.0}
        ],
    }
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert not spikes[1].any()
    assert not spikes[2].any()

    config["connection_overrides"] = [
        {
            # ... or unless the synapse delay is too large
            "name": "ChangeSynapseDelay",
            "source": "0",
            "target": "All",
            "delay": 0.0,
            "synapse_delay_override": 2.0,
        }
    ]
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())
    assert not spikes[1].any()
    assert not spikes[2].any()


def test_connection_override_mid_simulation(tmp_path):
    delay = 1.5
    config = {
        # Just past the disconnect so we can assert spikes before and none after.
        "run": {"tstop": 2.0, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 12000000000,
                "delay": 0,
                "duration": 2.0,
                "node_set": "0",
            },
        },
        "connection_overrides": [
            {
                "name": "DelayedDisconnect",
                "source": "0",
                "target": "All",
                "delay": delay,
                "weight": 0.0,
            }
        ],
    }
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())

    # Neurons 1&2 should spike BEFORE the override
    delay *= brian2.units.ms
    assert any(t < delay for t in spikes[1])
    assert any(t < delay for t in spikes[2])

    # But no spikes AFTER the override
    assert not any(t > delay for t in spikes[1])
    assert not any(t > delay for t in spikes[2])


def test_connection_override_reconnect_restores_circuit(tmp_path):
    disconnect, reconnect = 1.5, 3.0
    config = {
        # Past reconnect with margin for 1 & 2 to recharge from rest (fails below ~6 ms).
        "run": {"tstop": 6.0, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            "linear": {
                "input_type": "current_clamp",
                "module": "linear",
                "amp_start": 12000000000,
                "delay": 0,
                "duration": 6.0,
                "node_set": "0",
            },
        },
        "connection_overrides": [
            {"name": "Cut", "source": "0", "target": "All", "delay": disconnect, "weight": 0.0},
            {"name": "Restore", "source": "0", "target": "All", "delay": reconnect, "weight": 1.0},
        ],
    }
    net = _run_simulation(tmp_path, config)[1]
    spikes = dict(net.spike_monitors["drosophila"].spike_trains().items())

    disconnect *= brian2.units.ms
    reconnect *= brian2.units.ms
    for i in (1, 2):
        assert any(t < disconnect for t in spikes[i])
        assert not any(disconnect < t <= reconnect for t in spikes[i])
        # A weight of 1 restores the circuit's own 250 mV, not 1 mV
        assert any(t > reconnect for t in spikes[i])

    npt.assert_allclose(net.synapses[0].synapses.w[:] / brian2.units.mV, 250)


def test_connection_override_weight_scales_circuit_weights(tmp_path):
    config = {
        # Second override applies at 1.0 ms.
        "run": {"tstop": 1.2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "connection_overrides": [
            {"name": "Halve", "source": "0", "target": "All", "delay": 0.0, "weight": 0.5},
            # scales the circuit's weights again, rather than the already halved ones
            {"name": "HalveAgain", "source": "0", "target": "All", "delay": 1.0, "weight": 0.5},
        ],
    }
    net = _run_simulation(tmp_path, config)[1]

    weights = np.asarray(net.synapses[0].synapses.w[:] / brian2.units.mV)
    from_0 = np.asarray(net.synapses[0].synapses.i[:]) == 0
    npt.assert_allclose(weights[from_0], 125)
    npt.assert_allclose(weights[~from_0], 250)


def test_connection_overrides_at_the_same_time_apply_in_config_order(tmp_path):
    # As in neurodamus, the last of the overrides selecting a synapse sets its weight.
    factors = [2.0, 0.0, 0.5, 1.5]
    config = {
        "run": {"tstop": 0.5, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "connection_overrides": [
            {"name": f"Scale{k}", "source": "0", "target": "All", "delay": 0.0, "weight": factor}
            for k, factor in enumerate(factors)
        ],
    }
    net = _run_simulation(tmp_path, config)[1]

    weights = np.asarray(net.synapses[0].synapses.w[:] / brian2.units.mV)
    from_0 = np.asarray(net.synapses[0].synapses.i[:]) == 0
    npt.assert_allclose(weights[from_0], 1.5 * 250)


def _replay_input(path, delay):
    return {
        "input_type": "spikes",
        "module": "synapse_replay",
        "delay": delay,
        "duration": 400.0,
        "spike_file": str(path),
        "node_set": "All",
    }


def test_connection_override_reaches_spike_replay(tmp_path):
    timestamps = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 1.1])
    node_ids = np.array([0] * len(timestamps))
    path = test_module._write_spikes(tmp_path / "spikes.h5", {"drosophila": (timestamps, node_ids)})
    # Spike times are absolute, so the late replay has the same spikes 1.9 ms later in its file
    late_path = test_module._write_spikes(
        tmp_path / "late_spikes.h5", {"drosophila": (timestamps + 1.9, node_ids)}
    )
    reconnect = 1.5
    config = {
        # Past delayed spike time (1.9 + 0.4 = 2.3 ms), as in `test_spike_replay`.
        "run": {"tstop": 1.9 + 1.0, "dt": 0.1, "random_seed": 42},
        "conditions": {"v_init": NORMALISED_MODEL_V_INIT_MV},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {
            # replayed while 0 is disconnected...
            "early": _replay_input(path, delay=0.0),
            # ...and again once it is reconnected
            "late": _replay_input(late_path, delay=1.9),
        },
        "connection_overrides": [
            {"name": "Cut", "source": "0", "target": "All", "delay": 0.0, "weight": 0.0},
            {"name": "Restore", "source": "0", "target": "All", "delay": reconnect, "weight": 1.0},
        ],
    }
    spike_monitor = _run_simulation(tmp_path, config)[1].spike_monitors["drosophila"]
    spikes = dict(spike_monitor.spike_trains().items())

    assert len(spikes[0]) == 0
    # The early replay never reaches 1 & 2, so the late one finds them exactly as
    # `test_spike_replay` does when its only replay is delayed by 1.9
    npt.assert_allclose(spikes[1], np.array([1.9 + 0.4]) * brian2.units.msecond)
    assert spikes[1] == spikes[2]


def test_connection_override_changes_only_the_replayed_edges_it_selects(tmp_path):
    path = test_module._write_spikes(
        tmp_path / "spikes.h5",
        {"drosophila": (np.array([1.0]), np.array([0]))},
    )
    # `sugar` is 0 and 1, so of the replayed edges 0 -> 1 and 0 -> 2 only 0 -> 1 is selected
    sugar = {"source": "sugar", "target": "sugar"}
    config = {
        # Second weight override applies at 1.0 ms.
        "run": {"tstop": 1.2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "inputs": {"replay": _replay_input(path, delay=0.0)},
        "connection_overrides": [
            {"name": "Halve", **sugar, "delay": 0.0, "weight": 0.5},
            # scales the circuit's weights again, rather than the already halved ones
            {"name": "HalveAgain", **sugar, "delay": 1.0, "weight": 0.5},
            {"name": "Slow", **sugar, "delay": 0.0, "synapse_delay_override": 2.0},
        ],
    }
    (replay,) = _run_simulation(tmp_path, config)[1].replay_synapses

    targets = np.asarray(replay.synapses.j[:])
    weights = np.asarray(replay.synapses.w[:] / brian2.units.mV)
    delays = np.asarray(replay.synapses.delay[:] / brian2.units.ms)
    npt.assert_allclose(weights[targets == 1], 125)
    npt.assert_allclose(weights[targets == 2], 250)
    npt.assert_allclose(delays[targets == 1], 2.0)
    npt.assert_allclose(delays[targets == 2], 0.0)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("spont_minis", 1.0),
        ("synapse_configure", "James"),
        ("modoverride", "Bond"),
        ("neuromodulation_dtc", math.pi),
        ("neuromodulation_strength", math.e),
    ],
)
def test_connection_override_unsupported(tmp_path, field, value):
    config = {
        "run": {"tstop": 2, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "connection_overrides": [
            {"name": "Bad", "source": "0", "target": "All", "delay": 0.0, field: value}
        ],
    }
    with pytest.raises(RuntimeError, match=f"connection_overrides::{field} is not supported"):
        _run_simulation(tmp_path, config)


PROGRESS_LINE = re.compile(r"\[t=\s*([\d.]+)\] Completed\s*(\d+)% ETA: \d+:\d\d:\d\d")


def test_simulation_progress(monkeypatch, capsys):
    wall_clock = iter([0.0, 0.0, 30.0, 31.0, 32.0, 33.5, 34.0])
    monkeypatch.setattr(
        simulation_progress, "time", SimpleNamespace(monotonic=lambda: next(wall_clock))
    )
    progress = test_module.Brian2SimulationProgress(tstop=100.0, period=2.0)
    ms, s = brian2.units.ms, brian2.units.second

    progress(0 * s, 0.0, 0 * ms, 0 * ms)  # nothing simulated yet...
    progress(0 * s, 0.0, 0 * ms, 50 * ms)  # ...and 30 s compiling are left out of the ETA
    progress(0 * s, 0.5, 0 * ms, 50 * ms)
    progress(0 * s, 1.0, 0 * ms, 50 * ms)  # within `period` of the previous line
    progress(0 * s, 0.2, 50 * ms, 50 * ms)  # a second run, starting where the first ended
    progress(0 * s, 1.0, 50 * ms, 50 * ms)  # the end is always reported

    assert capsys.readouterr().out.splitlines() == [
        "[t=25.00] Completed 25% ETA: 0:00:03",
        "[t=60.00] Completed 60% ETA: 0:00:02",
        "[t=100.00] Completed 100% ETA: 0:00:00",
    ]


def test_progress_spans_runs_split_by_events(tmp_path, monkeypatch, capsys):
    """The override splits the simulation in two runs; progress is of the whole simulation."""
    monkeypatch.setattr(test_module, "PROGRESS_REPORT_PERIOD_SECONDS", 0.0)
    config = {
        "run": {"tstop": 4, "dt": 0.1, "random_seed": 42},
        "target_simulator": "Brian2",
        "network": str(DATA / "circuit_config.json"),
        "connection_overrides": [
            {"name": "Disconnect0", "source": "0", "target": "All", "delay": 1.5, "weight": 0.0}
        ],
    }
    _run_simulation(tmp_path, config)

    lines = capsys.readouterr().out.splitlines()
    matches = [PROGRESS_LINE.fullmatch(line) for line in lines]
    assert all(matches), lines
    times = [float(m[1]) for m in matches]
    assert times == sorted(times)
    assert any(t < 1.5 for t in times)
    assert any(t > 1.5 for t in times)
    assert all(abs(int(m[2]) - t * 100 / 4) <= 0.5 for m, t in zip(matches, times, strict=True))
    assert lines[-1] == "[t= 4.00] Completed 100% ETA: 0:00:00"
