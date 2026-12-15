from unittest.mock import MagicMock, patch
from uuid import UUID

import pytest

import obi_one.scientific.tasks.simulation_execution.neuron.task as test_module
from obi_one.scientific.library.simulation.neuron.schemas import (
    NeurodamusMechanismBuild,
    NeurodamusSimulationParameters,
    SimulationResults,
)
from obi_one.scientific.tasks.simulation_execution.neuron.config import (
    CircuitSimulationExecutionSingleConfig,
)
from obi_one.scientific.tasks.simulation_execution.neuron.task import (
    CircuitSimulationExecutionTask,
)
from obi_one.types import SimulationBackend

_TASK = "obi_one.scientific.tasks.simulation_execution.neuron.task"
_BASE = "obi_one.scientific.tasks.simulation_execution.task"


@pytest.fixture
def simulation_entity():
    entity = MagicMock()
    entity.id = UUID("12345678-1234-5678-1234-567812345678")
    entity.entity_id = UUID("87654321-4321-8765-4321-876543218765")
    return entity


@pytest.fixture
def config(tmp_path, simulation_entity):
    task_config = CircuitSimulationExecutionSingleConfig(
        idx=0,
        scan_output_root=tmp_path,
        coordinate_output_root=tmp_path / "coord",
    )
    task_config.set_single_entity(simulation_entity)
    return task_config


@pytest.fixture
def db_client(simulation_entity):
    client = MagicMock()
    circuit_entity = MagicMock()
    circuit_entity.id = simulation_entity.entity_id
    client.get_entity.return_value = circuit_entity
    return client


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("dummy")
    return path


def _mechanism_build(tmp_path):
    return NeurodamusMechanismBuild(
        libnrnmech_path=_touch(tmp_path / "libnrnmech.so"),
        libcorenrnmech_path=_touch(tmp_path / "libcorenrnmech.so"),
        special_binary_path=_touch(tmp_path / "special"),
    )


@patch(f"{_TASK}.run_simulation")
@patch(f"{_TASK}.get_simulation_parameters")
@patch(f"{_TASK}.compile_mechanisms")
@patch(f"{_BASE}.stage_simulation")
@patch(f"{_TASK}.stage_circuit")
@patch(f"{_TASK}.db_sdk.get_identifiable")
@patch(f"{_BASE}.create_dir")
def test_execute_local_skips_registration(
    mock_create_dir,
    mock_get_identifiable,
    mock_stage_circuit,
    mock_stage_simulation,
    mock_compile,
    mock_get_params,
    mock_run_simulation,
    config,
    db_client,
    simulation_entity,
    tmp_path,
):
    mock_create_dir.side_effect = lambda path: path
    mock_get_identifiable.return_value = simulation_entity
    staged_circuit = MagicMock()
    staged_circuit.path = tmp_path / "circuit.json"
    staged_circuit.mechanisms_dir = tmp_path / "mechanisms"
    staged_circuit.directory = tmp_path / "circuit"
    mock_stage_circuit.return_value = staged_circuit
    mechanism_build = _mechanism_build(tmp_path)
    mock_compile.return_value = mechanism_build
    mock_stage_simulation.return_value = tmp_path / "sim_config.json"
    mock_get_params.return_value = NeurodamusSimulationParameters(
        number_of_cells=2,
        stop_time=100.0,
        config_file=tmp_path / "sim_config.json",
        mechanism_build=mechanism_build,
    )
    mock_run_simulation.return_value = SimulationResults(
        spike_report_file=tmp_path / "spikes.h5",
        voltage_report_files=[],
    )

    task = CircuitSimulationExecutionTask(config=config)
    task.execute(db_client=db_client, execution_activity_id=None)

    mock_compile.assert_called_once_with(
        mechanisms_dirs=[staged_circuit.mechanisms_dir.resolve()],
        output_dir=staged_circuit.directory.resolve(),
        simulation_backend=SimulationBackend.neurodamus,
        cache_dir=None,
    )
    mock_get_params.assert_called_once_with(
        simulation_backend=SimulationBackend.neurodamus,
        simulation_config_file=tmp_path / "sim_config.json",
        mechanism_build=mechanism_build,
    )
    mock_run_simulation.assert_called_once()
    db_client.update_entity.assert_not_called()


@patch(f"{_BASE}.register_simulation_results")
@patch(f"{_TASK}.run_simulation")
@patch(f"{_TASK}.get_simulation_parameters")
@patch(f"{_TASK}.compile_mechanisms")
@patch(f"{_BASE}.stage_simulation")
@patch(f"{_TASK}.stage_circuit")
@patch(f"{_TASK}.db_sdk.get_identifiable")
@patch(f"{_BASE}.create_dir")
def test_execute_tracked_registers_results(
    mock_create_dir,
    mock_get_identifiable,
    mock_stage_circuit,
    mock_stage_simulation,
    mock_compile,
    mock_get_params,
    mock_run_simulation,
    mock_register,
    config,
    db_client,
    simulation_entity,
    tmp_path,
):
    mock_create_dir.side_effect = lambda path: path
    mock_get_identifiable.return_value = simulation_entity
    execution_activity = MagicMock()
    execution_activity.id = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    circuit_entity = MagicMock()
    circuit_entity.id = simulation_entity.entity_id
    db_client.get_entity.side_effect = [execution_activity, circuit_entity]

    staged_circuit = MagicMock()
    staged_circuit.path = tmp_path / "circuit.json"
    staged_circuit.mechanisms_dir = tmp_path / "mechanisms"
    staged_circuit.directory = tmp_path / "circuit"
    mock_stage_circuit.return_value = staged_circuit
    mechanism_build = _mechanism_build(tmp_path)
    mock_compile.return_value = mechanism_build
    mock_stage_simulation.return_value = tmp_path / "sim_config.json"
    sim_results = SimulationResults(
        spike_report_file=tmp_path / "spikes.h5",
        voltage_report_files=[],
        lfp_report_files=[tmp_path / "LFP.h5"],
    )
    mock_get_params.return_value = NeurodamusSimulationParameters(
        number_of_cells=2,
        stop_time=100.0,
        config_file=tmp_path / "sim_config.json",
        mechanism_build=mechanism_build,
    )
    mock_run_simulation.return_value = sim_results
    generated_entity = MagicMock()
    generated_entity.id = UUID("11111111-2222-3333-4444-555555555555")
    mock_register.return_value = generated_entity

    execution_activity_id = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
    task = CircuitSimulationExecutionTask(config=config)
    task.execute(db_client=db_client, execution_activity_id=execution_activity_id)

    assert db_client.get_entity.call_count == 2
    db_client.get_entity.assert_any_call(
        entity_id=execution_activity_id,
        entity_type=test_module.CircuitSimulationExecutionTask.activity_type,
    )
    mock_register.assert_called_once()
    assert mock_register.call_args.kwargs["lfp_report_files"] == [tmp_path / "LFP.h5"]
    db_client.update_entity.assert_called_once_with(
        entity_id=execution_activity.id,
        entity_type=test_module.CircuitSimulationExecutionTask.activity_type,
        attrs_or_entity={"generated_ids": [str(generated_entity.id)]},
    )


@pytest.mark.parametrize(("job_cpus", "expected"), [("16", 16), ("4", 4), (None, 3), ("", 3)])
@patch(f"{_TASK}.visible_cpus", MagicMock(return_value=3))
@patch(f"{_TASK}.run_simulation")
@patch(f"{_TASK}.get_simulation_parameters", MagicMock())
@patch(f"{_TASK}.compile_mechanisms", MagicMock())
@patch(f"{_BASE}.stage_simulation", MagicMock())
@patch(f"{_TASK}.stage_circuit", MagicMock())
@patch(f"{_TASK}.db_sdk.get_identifiable")
@patch(f"{_BASE}.create_dir", lambda path: path)
def test_execute_runs_on_the_job_cpus(
    mock_get_identifiable,
    mock_run_simulation,
    config,
    db_client,
    simulation_entity,
    tmp_path,
    monkeypatch,
    job_cpus,
    expected,
):
    """At most one MPI process per CPU in JOB_CPUS; without it, per CPU this process sees."""
    if job_cpus is None:
        monkeypatch.delenv("JOB_CPUS", raising=False)
    else:
        monkeypatch.setenv("JOB_CPUS", job_cpus)
    mock_get_identifiable.return_value = simulation_entity
    mock_run_simulation.return_value = SimulationResults(
        spike_report_file=tmp_path / "spikes.h5",
        voltage_report_files=[],
    )

    CircuitSimulationExecutionTask(config=config).execute(
        db_client=db_client, execution_activity_id=None
    )

    assert mock_run_simulation.call_args.kwargs["cpus"] == expected
