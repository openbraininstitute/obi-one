import json
from pathlib import Path
from unittest.mock import patch

import pytest

from obi_one.scientific.library.simulation.neuron import process as test_module
from obi_one.scientific.library.simulation.neuron.schemas import (
    BluecellulabSimulationParameters,
    NeurodamusMechanismBuild,
    NeurodamusSimulationParameters,
    NeuronMechanismBuild,
    SimulationResults,
)
from obi_one.types import SimulationBackend


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("dummy")
    return path


_REPORT_WINDOW = {"cells": "All", "dt": 0.1, "start_time": 0.0, "end_time": 10.0}
COMPARTMENT_REPORT = _REPORT_WINDOW | {
    "type": "compartment",
    "sections": "soma",
    "variable_name": "v",
}
LFP_REPORT = _REPORT_WINDOW | {"type": "lfp", "sections": "all", "electrodes_file": "e.h5"}


def _simulation_config(tmp_path, reports):
    """A minimal SONATA simulation config declaring ``reports``, written into ``tmp_path``."""
    config_file = tmp_path / "simulation_config.json"
    config_file.write_text(
        json.dumps(
            {
                "version": 1,
                "network": "circuit_config.json",
                "run": {"tstop": 10.0, "dt": 0.025, "random_seed": 1},
                "output": {"output_dir": str(tmp_path)},
                "reports": reports,
            }
        )
    )
    return config_file


def _neuron_mechanism_build(tmp_path):
    return NeuronMechanismBuild(libnrnmech_path=_touch(tmp_path / "libnrnmech.so"))


def _neurodamus_mechanism_build(tmp_path):
    return NeurodamusMechanismBuild(
        libnrnmech_path=_touch(tmp_path / "libnrnmech.so"),
        libcorenrnmech_path=_touch(tmp_path / "libcorenrnmech.so"),
        special_binary_path=_touch(tmp_path / "special"),
    )


def test_get_number_of_mpi_processes():
    assert test_module._get_number_of_mpi_processes(0, 4) == 1
    assert test_module._get_number_of_mpi_processes(1, 4) == 1
    assert test_module._get_number_of_mpi_processes(2, 4) == 1
    assert test_module._get_number_of_mpi_processes(5, 4) == 2
    assert test_module._get_number_of_mpi_processes(10, 4) == 4
    assert test_module._get_number_of_mpi_processes(10, 1) == 1
    assert test_module._get_number_of_mpi_processes(100, 16) == 16


def test_collect_simulation_outputs(tmp_path):
    config_file = _simulation_config(tmp_path, {"voltage": COMPARTMENT_REPORT})
    spike_file = tmp_path / "spikes.h5"
    spike_file.write_text("spikes")
    voltage_file = tmp_path / "voltage.h5"
    voltage_file.write_text("voltage")

    results = test_module._collect_simulation_outputs(tmp_path, config_file)
    assert isinstance(results, SimulationResults)
    assert results.spike_report_file == spike_file
    assert voltage_file in results.voltage_report_files
    assert results.lfp_report_files == []

    spike_file.unlink()
    with pytest.raises(RuntimeError):
        test_module._collect_simulation_outputs(tmp_path, config_file)


def test_collect_simulation_outputs_includes_nwb_voltage_reports(tmp_path):
    config_file = _simulation_config(tmp_path, {})
    (tmp_path / "spikes.h5").write_text("spikes")
    nwb_report = tmp_path / "voltage.nwb"
    nwb_report.write_text("voltage")

    results = test_module._collect_simulation_outputs(tmp_path, config_file)

    assert results.voltage_report_files == [nwb_report]


def test_collect_simulation_outputs_separates_lfp_reports(tmp_path):
    """An lfp report is the extracellular signal per electrode, not a voltage trace."""
    config_file = _simulation_config(tmp_path, {"Soma": COMPARTMENT_REPORT, "LFP": LFP_REPORT})
    for name in ("spikes.h5", "Soma.h5", "LFP.h5"):
        (tmp_path / name).write_text(name)

    results = test_module._collect_simulation_outputs(tmp_path, config_file)

    assert results.lfp_report_files == [tmp_path / "LFP.h5"]
    assert results.voltage_report_files == [tmp_path / "Soma.h5"]


@patch("obi_one.scientific.library.simulation.neuron.process._run_bluecellulab_simulation")
@patch("obi_one.scientific.library.simulation.neuron.process._collect_simulation_outputs")
def test_run_simulation_bluecellulab(mock_collect, mock_run, tmp_path):
    mechanism_build = _neuron_mechanism_build(tmp_path)
    parameters = BluecellulabSimulationParameters(
        number_of_cells=4,
        config_file=tmp_path / "config.json",
        stop_time=0.1,
        mechanism_build=mechanism_build,
    )
    backend = SimulationBackend.bluecellulab
    expected_results = SimulationResults(
        spike_report_file=tmp_path / "spikes.h5", voltage_report_files=[]
    )
    mock_collect.return_value = expected_results

    results = test_module.run_simulation(parameters, tmp_path, backend, max_mpi_processes=3)

    mock_run.assert_called_once_with(
        parameters=parameters,
        simulation_entrypoint_path=test_module.ENTRYPOINT_PATH,
        max_mpi_processes=3,
    )
    mock_collect.assert_called_once_with(results_dir=tmp_path, config_file=tmp_path / "config.json")
    assert results == expected_results


@patch("obi_one.scientific.library.simulation.neuron.process._run_neurodamus_simulation")
@patch("obi_one.scientific.library.simulation.neuron.process._collect_simulation_outputs")
def test_run_simulation_neurodamus(mock_collect, mock_run, tmp_path):
    mechanism_build = _neurodamus_mechanism_build(tmp_path)
    parameters = NeurodamusSimulationParameters(
        number_of_cells=4,
        config_file=tmp_path / "config.json",
        stop_time=0.1,
        mechanism_build=mechanism_build,
    )
    backend = SimulationBackend.neurodamus
    expected_results = SimulationResults(
        spike_report_file=tmp_path / "spikes.h5", voltage_report_files=[]
    )
    mock_collect.return_value = expected_results

    results = test_module.run_simulation(parameters, tmp_path, backend, max_mpi_processes=3)

    mock_run.assert_called_once_with(parameters=parameters, max_mpi_processes=3)
    mock_collect.assert_called_once_with(results_dir=tmp_path, config_file=tmp_path / "config.json")
    assert results == expected_results


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_run_bluecellulab_simulation(mock_run_and_log, tmp_path):
    mechanism_build = _neuron_mechanism_build(tmp_path)
    parameters = BluecellulabSimulationParameters(
        number_of_cells=4,
        config_file=tmp_path / "config.json",
        stop_time=0.1,
        mechanism_build=mechanism_build,
    )
    test_module._run_bluecellulab_simulation(
        parameters,
        tmp_path / "entry.py",
        max_mpi_processes=4,
    )
    mock_run_and_log.assert_called_once()
    call_cmd = mock_run_and_log.call_args[0][0]
    assert call_cmd == [
        "mpiexec",
        "-n",
        "2",
        "python",
        str(tmp_path / "entry.py"),
        "--config",
        str(parameters.config_file),
        "--libnrnmech-path",
        str(mechanism_build.libnrnmech_path),
        "--simulation-backend",
        "bluecellulab",
        "--save-nwb",
    ]


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_run_neurodamus_simulation(mock_run_and_log, monkeypatch, tmp_path):
    monkeypatch.setenv("NEURODAMUS_PYTHON", "/opt/neurodamus")
    mechanism_build = _neurodamus_mechanism_build(tmp_path)
    parameters = NeurodamusSimulationParameters(
        number_of_cells=4,
        config_file=tmp_path / "config.json",
        stop_time=0.1,
        mechanism_build=mechanism_build,
    )

    test_module._run_neurodamus_simulation(parameters, max_mpi_processes=4)

    mock_run_and_log.assert_called_once()
    call_cmd = mock_run_and_log.call_args[0][0]
    assert call_cmd == [
        "mpirun",
        "--use-hwthread-cpus",
        "-np",
        "2",
        str(mechanism_build.special_binary_path),
        "-mpi",
        "-python",
        "/opt/neurodamus/init.py",
        f"--configFile={parameters.config_file}",
    ]
    assert mock_run_and_log.call_args[1]["env"]["NRNMECH_LIB_PATH"] == str(
        mechanism_build.libnrnmech_path
    )
    assert mock_run_and_log.call_args[1]["env"]["CORENEURONLIB"] == str(
        mechanism_build.libcorenrnmech_path
    )


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_compile_neuron_mechanisms(mock_run_and_log, tmp_path):
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mock_run_and_log.return_value.stdout = "compilation done"

    so_file = output_dir / "x86_64" / "libnrnmech.so"
    so_file.parent.mkdir(parents=True)
    so_file.write_text("dummy")

    mechanism_build = test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.bluecellulab,
    )

    assert isinstance(mechanism_build, NeuronMechanismBuild)
    assert mechanism_build.libnrnmech_path == so_file
    mock_run_and_log.assert_called_once_with(
        [
            "nrnivmodl",
            "-incflags",
            "-DDISABLE_REPORTINGLIB",
            str(mech_dir),
        ],
        cwd=str(output_dir),
    )


@pytest.fixture
def neurodamus_cli(monkeypatch):
    monkeypatch.setattr(test_module.shutil, "which", lambda *_args, **_kwargs: "/opt/obi/cli")


def test_compile_neurodamus_mechanisms_requires_the_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(test_module.shutil, "which", lambda *_args, **_kwargs: None)
    with pytest.raises(FileNotFoundError, match="neurodamus-compile-mods was not found"):
        test_module._compile_neurodamus_mechanisms(output_dir=tmp_path, mechanisms_dirs=[tmp_path])


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms(mock_run_and_log, tmp_path):
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    special_path = _touch(output_dir / "special")
    libnrnmech_path = _touch(output_dir / "libnrnmech.so")
    libcorenrnmech_path = _touch(output_dir / "libcorenrnmech.so")

    mock_run_and_log.return_value.stdout = json.dumps(
        {
            "NRNMECH_LIB_PATH": str(libnrnmech_path),
            "SPECIALS_PATH": str(special_path.parent),
            "CORENEURONLIB": str(libcorenrnmech_path),
        }
    )

    mechanism_build = test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.neurodamus,
    )

    assert isinstance(mechanism_build, NeurodamusMechanismBuild)
    assert mechanism_build.special_binary_path == special_path
    assert mechanism_build.libnrnmech_path == libnrnmech_path
    assert mechanism_build.libcorenrnmech_path == libcorenrnmech_path
    mock_run_and_log.assert_called_once()
    call_cmd = mock_run_and_log.call_args[0][0]
    assert call_cmd[:-1] == [
        "neurodamus-compile-mods",
        "--input-dir",
        str(mech_dir.absolute()),
        "--output-dir",
        str(output_dir),
        "--with-internal-mods",
        "--simulator",
        "coreneuron",
        "--output-type",
        "json",
        "--cache-dir",
    ]
    assert mock_run_and_log.call_args[1]["cwd"] == output_dir
    assert mock_run_and_log.call_args[1]["env"]["PATH"].startswith("/opt/obi/:")


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_compile_neuron_mechanisms_rejects_multiple_dirs(mock_run_and_log, tmp_path):
    with pytest.raises(RuntimeError, match="Only allowed a single mod file directory"):
        test_module.compile_mechanisms(
            output_dir=tmp_path,
            mechanisms_dirs=[tmp_path / "mech_a", tmp_path / "mech_b"],
            simulation_backend=SimulationBackend.bluecellulab,
        )
    mock_run_and_log.assert_not_called()


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_uses_absolute_input_paths(mock_run_and_log, tmp_path):
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    libnrnmech_path = _touch(output_dir / "libnrnmech.so")
    libcorenrnmech_path = _touch(output_dir / "libcorenrnmech.so")
    special_path = _touch(output_dir / "special")

    mock_run_and_log.return_value.stdout = json.dumps(
        {
            "NRNMECH_LIB_PATH": str(libnrnmech_path),
            "SPECIALS_PATH": str(special_path.parent),
            "CORENEURONLIB": str(libcorenrnmech_path),
        }
    )

    test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.neurodamus,
    )

    call_cmd = mock_run_and_log.call_args[0][0]
    input_dir_index = call_cmd.index("--input-dir") + 1
    assert call_cmd[input_dir_index] == str(mech_dir.absolute())


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_passes_cache_dir(mock_run_and_log, tmp_path):
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    cache_dir = tmp_path / "cache" / "mechanisms"
    cache_dir.mkdir(parents=True)

    libnrnmech_path = _touch(output_dir / "libnrnmech.so")
    libcorenrnmech_path = _touch(output_dir / "libcorenrnmech.so")
    special_path = _touch(output_dir / "special")

    mock_run_and_log.return_value.stdout = json.dumps(
        {
            "NRNMECH_LIB_PATH": str(libnrnmech_path),
            "SPECIALS_PATH": str(special_path.parent),
            "CORENEURONLIB": str(libcorenrnmech_path),
        }
    )

    test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.neurodamus,
        cache_dir=cache_dir,
    )

    call_cmd = mock_run_and_log.call_args[0][0]
    cache_dir_index = call_cmd.index("--cache-dir") + 1
    assert call_cmd[cache_dir_index] == str(cache_dir.absolute())


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_without_coreneuron(mock_run_and_log, tmp_path):
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    libnrnmech_path = _touch(output_dir / "libnrnmech.so")
    mock_run_and_log.return_value.stdout = json.dumps(
        {"NRNMECH_LIB_PATH": str(libnrnmech_path), "SPECIALS_PATH": str(output_dir)}
    )

    mechanism_build = test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.neurodamus,
        coreneuron=False,
    )

    assert isinstance(mechanism_build, NeuronMechanismBuild)
    assert mechanism_build.libnrnmech_path == libnrnmech_path
    call_cmd = mock_run_and_log.call_args[0][0]
    assert "--with-internal-mods" in call_cmd
    assert call_cmd[call_cmd.index("--simulator") + 1] == "neuron"


def test_compile_mechanisms_unsupported_backend(tmp_path):
    with pytest.raises(RuntimeError, match="Unsupported simulation backend"):
        test_module.compile_mechanisms(
            output_dir=tmp_path,
            mechanisms_dirs=[tmp_path / "mech"],
            simulation_backend="unsupported",
        )


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_compile_neuron_mechanisms_finds_dylib_on_macos(mock_run_and_log, tmp_path):
    """libnrnmech.dylib (macOS) should be found, not just libnrnmech.so (Linux)."""
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mock_run_and_log.return_value.stdout = "compilation done"

    dylib_file = output_dir / "arm64" / "libnrnmech.dylib"
    dylib_file.parent.mkdir(parents=True)
    dylib_file.write_text("dummy")

    mechanism_build = test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[mech_dir],
        simulation_backend=SimulationBackend.bluecellulab,
    )

    assert isinstance(mechanism_build, NeuronMechanismBuild)
    assert mechanism_build.libnrnmech_path == dylib_file


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
def test_compile_neuron_mechanisms_raises_when_no_libnrnmech(mock_run_and_log, tmp_path):
    """RuntimeError should be raised when no libnrnmech shared object is found."""
    mech_dir = tmp_path / "mech"
    mech_dir.mkdir()
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    mock_run_and_log.return_value.stdout = "compilation done"

    with pytest.raises(RuntimeError, match="libnrnmech was not found"):
        test_module.compile_mechanisms(
            output_dir=output_dir,
            mechanisms_dirs=[mech_dir],
            simulation_backend=SimulationBackend.bluecellulab,
        )


def _write_biophysical_circuit_config(circuit_dir, *, with_mechanisms_dir: bool):
    """Minimal SONATA circuit config libsonata can parse."""
    (circuit_dir / "nodes.h5").touch()
    components = {
        "morphologies_dir": "morphs",
        "biophysical_neuron_models_dir": "",
        "point_neuron_models_dir": "",
        "synaptic_models_dir": "",
        "templates_dir": "",
    }
    if with_mechanisms_dir:
        components["mechanisms_dir"] = "mechmods"
    config = {
        "version": 2.3,
        "manifest": {"$BASE_DIR": "./"},
        "components": components,
        "networks": {
            "nodes": [
                {
                    "nodes_file": "$BASE_DIR/nodes.h5",
                    "populations": {
                        "A": {
                            "type": "biophysical",
                            "biophysical_neuron_models_dir": "$BASE_DIR/emodels_hoc",
                        }
                    },
                }
            ],
            "edges": [],
        },
    }
    config_path = circuit_dir / "circuit_config.json"
    config_path.write_text(json.dumps(config))
    return config_path


def test_get_mechanisms_dirs_from_population_properties(tmp_path):
    """mechanisms_dir declared in circuit components is returned."""
    config_path = _write_biophysical_circuit_config(tmp_path, with_mechanisms_dir=True)

    dirs = test_module.get_mechanisms_dirs(config_path)

    assert len(dirs) == 1
    assert dirs[0].endswith("/mechmods")


def test_get_mechanisms_dirs_mod_dir_fallback(tmp_path):
    """Falls back to a sibling mod/ directory when components declare none."""
    config_path = _write_biophysical_circuit_config(tmp_path, with_mechanisms_dir=False)
    mod_dir = tmp_path / "mod"
    mod_dir.mkdir()

    assert test_module.get_mechanisms_dirs(config_path) == [mod_dir]


def test_get_mechanisms_dirs_empty(tmp_path):
    """No mechanisms_dir and no mod/ fallback yields an empty list."""
    config_path = _write_biophysical_circuit_config(tmp_path, with_mechanisms_dir=False)

    assert test_module.get_mechanisms_dirs(config_path) == []


def test_mechanisms_cache_dir_prefers_the_shared_cache(tmp_path):
    with test_module.mechanisms_cache_dir(tmp_path) as cache_dir:
        assert cache_dir == tmp_path


def test_mechanisms_cache_dir_is_a_throwaway_without_a_shared_cache():
    with test_module.mechanisms_cache_dir(None) as cache_dir:
        assert cache_dir.is_dir()
    assert not cache_dir.exists()


def _report_build_in(mock_run_and_log, lib_dir):
    for name in ("libnrnmech.so", "libcorenrnmech.so", "special"):
        _touch(lib_dir / name)
    mock_run_and_log.return_value.stdout = json.dumps(
        {
            "NRNMECH_LIB_PATH": str(lib_dir / "libnrnmech.so"),
            "SPECIALS_PATH": str(lib_dir),
            "CORENEURONLIB": str(lib_dir / "libcorenrnmech.so"),
        }
    )


def _passed_cache_dir(mock_run_and_log):
    command = mock_run_and_log.call_args.args[0]
    return Path(command[command.index("--cache-dir") + 1])


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_uses_a_throwaway_cache(mock_run_and_log, tmp_path):
    """Without a cache the CLI runs nrnivmodl in --output-dir, where make stops on an ``=``."""
    output_dir = tmp_path / "a=1" / "build"
    _report_build_in(mock_run_and_log, output_dir / "x86_64")

    test_module.compile_mechanisms(
        output_dir=output_dir,
        mechanisms_dirs=[tmp_path / "mech"],
        simulation_backend=SimulationBackend.neurodamus,
    )

    cache_dir = _passed_cache_dir(mock_run_and_log)
    assert "=" not in str(cache_dir)
    assert not cache_dir.exists()


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_creates_the_output_dir(mock_run_and_log, tmp_path):
    def compile_into_output(*_args, **kwargs):
        assert kwargs["cwd"].is_dir()
        _report_build_in(mock_run_and_log, kwargs["cwd"])
        return mock_run_and_log.return_value

    mock_run_and_log.side_effect = compile_into_output

    test_module.compile_mechanisms(
        output_dir=tmp_path / "build",
        mechanisms_dirs=[tmp_path / "mech"],
        simulation_backend=SimulationBackend.neurodamus,
    )


@patch("obi_one.scientific.library.simulation.neuron.process.run_and_log")
@pytest.mark.usefixtures("neurodamus_cli")
def test_compile_neurodamus_mechanisms_rejects_a_library_outside_the_output_dir(
    mock_run_and_log, tmp_path
):
    _report_build_in(mock_run_and_log, tmp_path / "cache")

    with pytest.raises(RuntimeError, match="outside the output directory"):
        test_module.compile_mechanisms(
            output_dir=tmp_path / "output",
            mechanisms_dirs=[tmp_path],
            simulation_backend=SimulationBackend.neurodamus,
            cache_dir=tmp_path / "cache",
        )
