import json
import logging
import math
import os
import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

import libsonata

from obi_one.scientific.library.simulation.neuron.schemas import (
    BluecellulabSimulationParameters,
    MechanismBuild,
    NeurodamusMechanismBuild,
    NeurodamusSimulationParameters,
    NeuronMechanismBuild,
    SimulationParameters,
    SimulationResults,
)
from obi_one.types import SimulationBackend
from obi_one.utils.process import run_and_log

L = logging.getLogger(__name__)

# Path to cli that will be executed below
ENTRYPOINT_PATH = Path(__file__).parent.resolve() / "entrypoint.py"


def run_simulation(
    parameters: SimulationParameters,
    results_dir: Path,
    simulation_backend: SimulationBackend,
    max_mpi_processes: int,
) -> SimulationResults:
    """Run simulation and collect outputs, on at most ``max_mpi_processes`` MPI processes."""
    L.info("Running executable process...")
    match simulation_backend:
        case SimulationBackend.bluecellulab:
            _run_bluecellulab_simulation(
                parameters=cast("BluecellulabSimulationParameters", parameters),
                simulation_entrypoint_path=ENTRYPOINT_PATH,
                max_mpi_processes=max_mpi_processes,
            )
        case SimulationBackend.neurodamus:
            _run_neurodamus_simulation(
                parameters=cast("NeurodamusSimulationParameters", parameters),
                max_mpi_processes=max_mpi_processes,
            )
    return _collect_simulation_outputs(results_dir=results_dir, config_file=parameters.config_file)


def _run_bluecellulab_simulation(
    parameters: BluecellulabSimulationParameters,
    simulation_entrypoint_path: Path,
    max_mpi_processes: int,
) -> None:
    number_of_mpi_processes = _get_number_of_mpi_processes(
        parameters.number_of_cells, max_mpi_processes
    )

    run_and_log(
        [
            "mpiexec",
            "-n",
            str(number_of_mpi_processes),
            "python",
            str(simulation_entrypoint_path),
            "--config",
            str(parameters.config_file),
            "--libnrnmech-path",
            str(parameters.mechanism_build.libnrnmech_path),
            "--simulation-backend",
            str(SimulationBackend.bluecellulab),
            "--save-nwb",
        ]
    )


def _run_neurodamus_simulation(
    parameters: NeurodamusSimulationParameters,
    max_mpi_processes: int,
) -> None:
    number_of_mpi_processes = _get_number_of_mpi_processes(
        parameters.number_of_cells, max_mpi_processes
    )

    neurodamus_python = os.environ["NEURODAMUS_PYTHON"]

    run_and_log(
        [
            "mpirun",
            "--use-hwthread-cpus",
            "-np",
            str(number_of_mpi_processes),
            str(parameters.mechanism_build.special_binary_path),
            "-mpi",
            "-python",
            f"{neurodamus_python}/init.py",
            f"--configFile={parameters.config_file}",
        ],
        env=os.environ
        | {
            "NRNMECH_LIB_PATH": str(parameters.mechanism_build.libnrnmech_path),
            "CORENEURONLIB": str(parameters.mechanism_build.libcorenrnmech_path),
        },
    )


def _get_number_of_mpi_processes(num_cells: int, max_mpi_processes: int) -> int:
    return min(max(math.floor(num_cells / 2), 1), max_mpi_processes)


def _lfp_report_file_names(config_file: Path) -> set[str]:
    """Names of the files the simulation's lfp reports are written to.

    An lfp report holds the extracellular signal per electrode, not a voltage trace, so it is
    registered apart from the others. The names are read through libsonata, as neurodamus does.
    """
    config = libsonata.SimulationConfig.from_file(str(config_file))
    return {
        Path(config.report(name).file_name).name
        for name in config.list_report_names
        if config.report(name).type == libsonata.SimulationConfig.Report.Type.lfp
    }


def _collect_simulation_outputs(results_dir: Path, config_file: Path) -> SimulationResults:
    lfp_file_names = _lfp_report_file_names(config_file)
    spike_report_files = []
    voltage_report_files = []
    lfp_report_files = []
    for filepath in list(results_dir.glob("*.h5")) + list(results_dir.glob("*.nwb")):
        if filepath.name == "spikes.h5":
            spike_report_files.append(filepath)
        elif filepath.name in lfp_file_names:
            lfp_report_files.append(filepath)
        else:
            voltage_report_files.append(filepath)

    if len(spike_report_files) != 1:
        msg = f"Expected 1 spike report. Found {len(spike_report_files)}"
        raise RuntimeError(msg)

    return SimulationResults(
        spike_report_file=spike_report_files[0],
        voltage_report_files=voltage_report_files,
        lfp_report_files=lfp_report_files,
    )


@contextmanager
def mechanisms_cache_dir(shared_cache_dir: Path | None) -> Generator[Path]:
    """Yield the cache for a neurodamus build, a throwaway one when there is no shared cache.

    Without a cache neurodamus-compile-mods runs nrnivmodl inside its output directory, and make
    stops on the ``=`` of the NAME_EQUALS_VALUE coordinate folders. With a cache it builds in the
    cache and copies the result, so the throwaway cache keeps those builds clear of the path.
    """
    if shared_cache_dir is not None:
        yield shared_cache_dir
        return
    with tempfile.TemporaryDirectory(prefix="mechanisms_cache_") as tmp:
        yield Path(tmp)


def compile_mechanisms(
    *,
    output_dir: Path,
    mechanisms_dirs: list[Path],
    simulation_backend: SimulationBackend,
    cache_dir: Path | None = None,
    coreneuron: bool = True,
) -> MechanismBuild:

    match simulation_backend:
        case SimulationBackend.bluecellulab:
            return _compile_neuron_mechanisms(
                output_dir=output_dir,
                mechanisms_dirs=mechanisms_dirs,
            )
        case SimulationBackend.neurodamus:
            return _compile_neurodamus_mechanisms(
                output_dir=output_dir,
                mechanisms_dirs=mechanisms_dirs,
                cache_dir=cache_dir,
                coreneuron=coreneuron,
            )
        case _:
            msg = f"Unsupported simulation backend {simulation_backend}."
            raise RuntimeError(msg)


def _compile_neuron_mechanisms(
    *, output_dir: Path, mechanisms_dirs: list[Path]
) -> NeuronMechanismBuild:
    if len(mechanisms_dirs) != 1:
        msg = "Only allowed a single mod file directory for NEURON"
        raise RuntimeError(msg)

    command = [
        "nrnivmodl",
        "-incflags",
        "-DDISABLE_REPORTINGLIB",
        str(mechanisms_dirs[0]),
    ]

    compilation_output = run_and_log(command, cwd=str(output_dir)).stdout  # ty:ignore[invalid-argument-type]

    L.debug(compilation_output)

    try:
        libnrnmech_path = next(output_dir.rglob("libnrnmech.*"))
    except StopIteration as e:
        msg = "Compiled mechanisms shared object libnrnmech was not found."
        raise RuntimeError(msg) from e

    return NeuronMechanismBuild(libnrnmech_path=libnrnmech_path)


def _compile_neurodamus_mechanisms(
    *,
    output_dir: Path,
    mechanisms_dirs: list[Path],
    cache_dir: Path | None = None,
    coreneuron: bool = True,
) -> MechanismBuild:
    path = f"/opt/obi/:{os.environ['PATH']}"
    if shutil.which("neurodamus-compile-mods", path=path) is None:
        msg = (
            "neurodamus-compile-mods was not found on the PATH or in /opt/obi/. "
            "Install it with: pip install 'obi-one[bluerecording]'"
        )
        raise FileNotFoundError(msg)

    output_dir.mkdir(parents=True, exist_ok=True)
    with mechanisms_cache_dir(cache_dir) as build_cache_dir:
        command = [
            "neurodamus-compile-mods",
            *(arg for d in mechanisms_dirs for arg in ("--input-dir", str(d.absolute()))),
            "--output-dir",
            str(output_dir),
            # neurodamus >= 4.3.0 lets --input-dir mods override these on a name clash.
            "--with-internal-mods",
            "--simulator",
            "coreneuron" if coreneuron else "neuron",
            "--output-type",
            "json",
            "--cache-dir",
            str(build_cache_dir.absolute()),
        ]
        compilation_output = run_and_log(command, cwd=output_dir, env={"PATH": path}).stdout

    L.debug(compilation_output)

    env = json.loads(compilation_output)

    libnrnmech_path = Path(env["NRNMECH_LIB_PATH"])
    # The CLI reports the copy under --output-dir, never the cache entry, which may be a
    # throwaway one already removed.
    if not libnrnmech_path.resolve().is_relative_to(output_dir.resolve()):
        msg = (
            f"neurodamus-compile-mods reported {libnrnmech_path}, "
            f"outside the output directory {output_dir}."
        )
        raise RuntimeError(msg)

    if not coreneuron:
        return NeuronMechanismBuild(libnrnmech_path=libnrnmech_path)

    return NeurodamusMechanismBuild(
        libnrnmech_path=libnrnmech_path,
        libcorenrnmech_path=Path(env["CORENEURONLIB"]),
        special_binary_path=Path(env["SPECIALS_PATH"]) / "special",
    )


def get_mechanisms_dirs(circuit_config_path: Path) -> list[Path]:
    config = libsonata.CircuitConfig.from_file(circuit_config_path)
    if mechanisms_dirs := [
        d
        for pop in config.node_populations
        if (d := config.node_population_properties(pop).mechanisms_dir)
    ]:
        return mechanisms_dirs

    if (fallback := (circuit_config_path.parent / "mod")) and fallback.exists():
        return [fallback]
    return []
