"""The NEST runner prints its progress like neurodamus, and running in chunks changes no result."""

import re

import h5py
import numpy as np
import pytest

from obi_one.scientific.library.simulation.nest import simulate_nest
from obi_one.scientific.library.simulation.nest.nest_import import nest
from obi_one.scientific.library.simulation.nest.simulate_nest import (
    NestSonataNetwork,
    run_simulation,
)
from obi_one.utils.io import load_json, write_json

from tests.obi_one.scientific.library.simulation.nest._circuits import (
    read_soma_report,
    write_nest_circuit,
)

PROGRESS_LINE = re.compile(r"\[t=\s*([\d.]+)\] Completed\s*(\d+)% ETA: \d+:\d\d:\d\d")


def progress_lines(output):
    lines = [line for line in output.splitlines() if "Completed" in line]
    matches = [PROGRESS_LINE.fullmatch(line) for line in lines]
    assert all(matches), lines
    return matches


def configure(circuit, **sections):
    data = load_json(circuit.simulation_config)
    data["run"].update(sections.pop("run", {}))
    data.update(sections)
    write_json(data, circuit.simulation_config)


def test_the_run_reports_its_end_like_neurodamus(tmp_path, capsys):
    """The platform reads a running simulation's percentage from these lines in its job log."""
    circuit = write_nest_circuit(tmp_path, input_weight=5000.0)

    run_simulation(circuit.simulation_config)

    matches = progress_lines(capsys.readouterr().out)
    assert matches, "no progress line"
    assert matches[-1][0] == "[t=20.00] Completed 100% ETA: 0:00:00"


def test_progress_is_of_the_whole_run_across_the_overrides(tmp_path, monkeypatch, capsys):
    """A line per chunk, of whole minimum delays (1 ms here), and one where the override acts."""
    monkeypatch.setattr(simulate_nest, "PROGRESS_REPORT_PERIOD_SECONDS", 0.0)
    circuit = write_nest_circuit(tmp_path, input_weight=5000.0)
    configure(
        circuit,
        connection_overrides=[
            {"name": "half", "source": "input", "target": "exc", "weight": 0.5, "delay": 7.5}
        ],
    )

    run_simulation(circuit.simulation_config)

    matches = progress_lines(capsys.readouterr().out)
    times = [float(m[1]) for m in matches]
    assert times == pytest.approx([*range(1, 8), 7.5, *range(8, 21)])
    assert [int(m[2]) for m in matches] == [round(t * 100 / 20) for t in times]
    assert matches[-1][0] == "[t=20.00] Completed 100% ETA: 0:00:00"


def stochastic_outputs(root, threads):
    """Spikes and soma report of ``pp_psc_delta`` neurons, whose firing is random.

    250 ms make 1% of the run 2.5 ms, not a whole number of minimum delays (1 ms).
    """
    circuit = write_nest_circuit(root, input_weight=5000.0)
    for name in ("iaf_psc_alpha_type1", "iaf_psc_alpha_type2"):
        write_json(
            {
                "model": "nest:pp_psc_delta",
                "params": {"c_1": 5.0, "c_2": 100.0, "c_3": 0.0, "dead_time": 1.0},
            },
            root / "model_templates" / "exc" / f"{name}.json",
        )
    configure(
        circuit,
        run={"tstop": 250.0, "random_seed": 7},
        output={"output_dir": "$BASE_DIR/out", "spikes_file": "spikes.h5"},
        reports={
            "soma_v": {
                "cells": "exc",
                "variable_name": "v",
                "sections": "soma",
                "type": "compartment",
                "dt": 0.5,
                "start_time": 0.0,
                "end_time": 250.0,
            }
        },
        connection_overrides=[
            {"name": "off", "source": "exc", "target": "exc", "weight": 0.0, "delay": 33.3},
            {
                "name": "slow",
                "source": "exc",
                "target": "exc",
                "synapse_delay_override": 3.0,
                "delay": 120.1,
            },
        ],
    )
    results = run_simulation(circuit.simulation_config, num_threads=threads)
    with h5py.File(results.spike_report_file, "r") as handle:
        spikes = handle["spikes/exc/timestamps"][:], handle["spikes/exc/node_ids"][:]
    _, _, voltages = read_soma_report(results.voltage_report_files[0], "exc")
    return spikes, voltages


@pytest.mark.parametrize("threads", [1, 2])
def test_chunks_give_the_results_of_one_run(tmp_path, monkeypatch, threads):
    """With one chunk between the overrides, NEST runs as before; random models included."""
    (times, ids), voltages = stochastic_outputs(tmp_path / "chunks", threads)
    monkeypatch.setattr(simulate_nest, "PROGRESS_CHUNKS", 1)
    (one_run_times, one_run_ids), one_run_voltages = stochastic_outputs(tmp_path / "one", threads)

    assert len(times) > 50
    np.testing.assert_array_equal(times, one_run_times)
    np.testing.assert_array_equal(ids, one_run_ids)
    np.testing.assert_array_equal(voltages, one_run_voltages)


def test_nest_logs_no_message_per_chunk(tmp_path, capfd):
    """NEST logs two INFO messages per run; they are left out while stepping, warnings are not."""
    circuit = write_nest_circuit(tmp_path)
    network = NestSonataNetwork(circuit.simulation_config)
    network.BuildNetwork()
    verbosity = nest.verbosity
    capfd.readouterr()

    network.Simulate()

    assert "Simulation finished" not in capfd.readouterr().out
    assert nest.verbosity == verbosity


def test_nest_logs_no_message_after_the_end(tmp_path, capfd):
    """The extra run that collects a soma report's last samples is quiet too."""
    circuit = write_nest_circuit(tmp_path)
    configure(
        circuit,
        output={"output_dir": "$BASE_DIR/out", "spikes_file": "spikes.h5"},
        reports={
            "soma_v": {
                "cells": "exc",
                "variable_name": "v",
                "sections": "soma",
                "type": "compartment",
                "dt": 0.5,
                "start_time": 0.0,
                "end_time": 20.0,
            }
        },
    )

    results = run_simulation(circuit.simulation_config)

    assert results.voltage_report_files
    assert "Simulation finished" not in capfd.readouterr().out


@pytest.mark.parametrize("overrides", [False, True])
def test_tstop_off_the_time_grid_is_an_error(tmp_path, overrides):
    circuit = write_nest_circuit(tmp_path)
    configure(circuit, run={"tstop": 20.06})
    if overrides:
        configure(
            circuit,
            connection_overrides=[
                {"name": "half", "source": "input", "target": "exc", "weight": 0.5, "delay": 5.0}
            ],
        )
    network = NestSonataNetwork(circuit.simulation_config)
    network.BuildNetwork()

    with pytest.raises(ValueError, match=r"run.tstop \(20.06 ms\) must be a multiple of run.dt"):
        network.Simulate()
