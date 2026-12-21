import json
from http import HTTPStatus
from unittest.mock import ANY, MagicMock, patch
from uuid import UUID, uuid4

import entitysdk
import httpx
import pytest
from fastapi import HTTPException
from obp_accounting_sdk.constants import ServiceSubtype
from obp_accounting_sdk.errors import BaseAccountingError, InsufficientFundsError

from app.errors import ApiError, ApiErrorCode
from app.mappings import TASK_DEFINITIONS
from app.schemas.accounting import AccountingParameters
from app.schemas.callback import CallBackAction, CallBackEvent
from app.schemas.task import TaskAccountingInfo
from app.services import accounting as test_module
from app.types import TaskType
from obi_one.core.exception import ConfigValidationError

from tests.utils import PROJECT_ID, VIRTUAL_LAB_ID


@pytest.fixture
def db_client():
    """Mock entitysdk Client with spec."""
    return entitysdk.Client(api_url="http://my-url", token_manager="my-token")  # ruff: ignore[hardcoded-password-func-arg]


@pytest.fixture
def accounting_parameters():
    return AccountingParameters(count=1, service_subtype=ServiceSubtype.SMALL_SIM)


@pytest.fixture
def task_definition():
    return TASK_DEFINITIONS[TaskType.circuit_simulation]


def test_make_task_reservation_success(user_context_user_1, accounting_parameters):
    class FakeSession:
        job_id = uuid4()

        def make_reservation(self):
            return None

    class FakeFactory:
        def oneshot_session(self, **_kwargs):
            return FakeSession()

    session = test_module.make_task_reservation(
        user_context=user_context_user_1,
        accounting_parameters=accounting_parameters,
        accounting_factory=FakeFactory(),
    )

    assert session.job_id is not None


def test_make_task_reservation_insufficient_funds(user_context_user_1, accounting_parameters):
    class FakeSession:
        def make_reservation(self):
            raise InsufficientFundsError

    class FakeFactory:
        def oneshot_session(self, **_kwargs):
            return FakeSession()

    with pytest.raises(ApiError) as exc:
        test_module.make_task_reservation(
            user_context=user_context_user_1,
            accounting_parameters=accounting_parameters,
            accounting_factory=FakeFactory(),
        )

    err = exc.value
    assert err.http_status_code == HTTPStatus.FORBIDDEN
    assert err.error_code == ApiErrorCode.ACCOUNTING_INSUFFICIENT_FUNDS_ERROR


def test_make_task_reservation__generic_accounting_error(
    user_context_user_1, accounting_parameters
):
    class FakeSession:
        def make_reservation(self):
            msg = "Internal accounting error"
            raise BaseAccountingError(msg)

    class FakeFactory:
        def oneshot_session(self, **_kwargs):
            return FakeSession()

    with pytest.raises(ApiError) as exc:
        test_module.make_task_reservation(
            user_context=user_context_user_1,
            accounting_parameters=accounting_parameters,
            accounting_factory=FakeFactory(),
        )

    assert exc.value.http_status_code == HTTPStatus.BAD_GATEWAY
    assert exc.value.error_code == ApiErrorCode.ACCOUNTING_GENERIC_ERROR


def test_estimate_task_cost(project_context, accounting_parameters, task_definition):
    class FakeFactory:
        def estimate_oneshot_cost(self, **_kwargs):
            return 100.0

    with patch(
        "app.services.accounting._evaluate_accounting_parameters",
        return_value=accounting_parameters,
    ):
        info = test_module.estimate_task_cost(
            db_client=None,
            config_id=uuid4(),
            task_definition=task_definition,
            project_context=project_context,
            accounting_factory=FakeFactory(),
        )

    assert isinstance(info, TaskAccountingInfo)
    assert info.cost == pytest.approx(100.0)
    assert info.parameters == accounting_parameters


def test_evaluate_circuit_simulation_parameters(db_client, httpx_mock):
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 3,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 3,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "small",
            "build_category": "computational_model",
        },
    )

    res = test_module._evaluate_circuit_simulation_parameters(
        db_client=db_client,
        simulation_id=config_id,
    )

    assert res.service_subtype == ServiceSubtype.SMALL_SIM
    assert res.count == 1


def test_evaluate_circuit_simulation_parameters__with_duration(db_client, httpx_mock):
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 100,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 100,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "microcircuit",
            "build_category": "computational_model",
        },
    )

    with patch(
        "app.services.accounting.select_json_asset_content",
        return_value={"run": {"tstop": 5000}},
    ):
        res = test_module._evaluate_circuit_simulation_parameters(
            db_client=db_client,
            simulation_id=config_id,
        )

    assert res.service_subtype == ServiceSubtype.MICROCIRCUIT_SIM
    # 100 neurons * 5 seconds = 500
    assert res.count == 500


def test_evaluate_circuit_simulation_parameters__small_scale_ignores_duration(
    db_client, httpx_mock
):
    """For small scale circuits, duration should not factor into the count."""
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 10,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 10,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "small",
            "build_category": "computational_model",
        },
    )

    res = test_module._evaluate_circuit_simulation_parameters(
        db_client=db_client,
        simulation_id=config_id,
    )

    assert res.service_subtype == ServiceSubtype.SMALL_SIM
    assert res.count == 1


def test_evaluate_circuit_simulation_parameters__fallback_to_scan_parameters(db_client, httpx_mock):
    """When SONATA config asset is unavailable, fall back to scan_parameters."""
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 200,
            "scan_parameters": {"initialize.simulation_length": 3000},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 200,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "microcircuit",
            "build_category": "computational_model",
        },
    )

    with patch(
        "app.services.accounting.select_json_asset_content",
        side_effect=Exception("asset not found"),
    ):
        res = test_module._evaluate_circuit_simulation_parameters(
            db_client=db_client,
            simulation_id=config_id,
        )

    assert res.service_subtype == ServiceSubtype.MICROCIRCUIT_SIM
    # 200 neurons * 3 seconds = 600
    assert res.count == 600


def test_evaluate_circuit_simulation_parameters__default_duration(db_client, httpx_mock):
    """When no duration source is available, default to 1000 ms."""
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 419,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 419,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "microcircuit",
            "build_category": "computational_model",
        },
    )

    with patch(
        "app.services.accounting.select_json_asset_content",
        side_effect=Exception("no asset"),
    ):
        res = test_module._evaluate_circuit_simulation_parameters(
            db_client=db_client,
            simulation_id=config_id,
        )

    assert res.service_subtype == ServiceSubtype.MICROCIRCUIT_SIM
    # 419 neurons * 1 second (default) = 419
    assert res.count == 419


@pytest.mark.parametrize(
    ("scale", "number_neurons", "expected_subtype"),
    [
        ("single", 1, ServiceSubtype.SINGLE_SIM),
        ("pair", 2, ServiceSubtype.PAIR_SIM),
    ],
)
def test_evaluate_circuit_simulation_parameters__single_pair_scale_ignores_duration(
    db_client, httpx_mock, scale, number_neurons, expected_subtype
):
    """For single/pair scale circuits, duration should not factor into the count."""
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": number_neurons,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": number_neurons,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": scale,
            "build_category": "computational_model",
        },
    )

    res = test_module._evaluate_circuit_simulation_parameters(
        db_client=db_client,
        simulation_id=config_id,
    )

    assert res.service_subtype == expected_subtype
    assert res.count == 1


def test_evaluate_circuit_simulation_parameters__error(db_client, httpx_mock, monkeypatch):
    config_id = uuid4()
    entity_id = uuid4()
    simulation_campaign_id = uuid4()

    httpx_mock.add_response(
        url=f"http://my-url/simulation/{config_id}",
        method="GET",
        json={
            "name": "sim",
            "description": "Test simulation.",
            "id": str(config_id),
            "simulation_campaign_id": str(simulation_campaign_id),
            "entity_id": str(entity_id),
            "number_neurons": 3,
            "scan_parameters": {},
        },
    )
    httpx_mock.add_response(
        url=f"http://my-url/circuit/{entity_id}",
        method="GET",
        json={
            "name": "circuit",
            "description": "Test circuit.",
            "id": str(entity_id),
            "number_neurons": 3,
            "number_synapses": 10,
            "number_connections": 12,
            "scale": "pair",
            "build_category": "computational_model",
        },
    )

    # Simulate a circuit scale with no service-subtype mapping to exercise the defensive
    # fallback (e.g. a new scale added to entitysdk but not yet mapped here).
    monkeypatch.setattr(test_module, "CIRCUIT_SCALE_TO_SERVICE_SUBTYPE", {})

    with pytest.raises(HTTPException, match="Unsupported circuit scale"):
        test_module._evaluate_circuit_simulation_parameters(
            db_client=db_client,
            simulation_id=config_id,
        )


@pytest.mark.parametrize(
    "task_type",
    [
        TaskType.circuit_extraction,
        TaskType.circuit_simplification,
        TaskType.efeature_extraction,
        TaskType.emodel_optimization,
        TaskType.emodel_validation,
        TaskType.circuit_synaptic_physiology_assignment,
        TaskType.extracellular_recording_weights_calculation,
        TaskType.circuit_simulation_inait_machine,
        TaskType.circuit_simulation_neurodamus_machine,
        TaskType.circuit_simulation_neurodamus_cluster,
        TaskType.circuit_simulation_brian2_machine,
        TaskType.circuit_simulation_nest_machine,
        TaskType.morphology_skeletonization,
        TaskType.ion_channel_fitting,
        TaskType.memodel_build,
        TaskType.ion_channel_model_simulation_execution,
        TaskType.single_neuron_simulation_execution,
        TaskType.single_neuron_synaptome_simulation_execution,
        TaskType.circuit_single_build,
        TaskType.em_synapse_mapping,
    ],
)
def test_evaluate_accounting_parameters(db_client, task_type, accounting_parameters):
    config_id = uuid4()
    task_definition = TASK_DEFINITIONS[task_type]

    expected_subtype = {
        TaskType.circuit_extraction: ServiceSubtype.CIRCUIT_EXTRACTION,
        TaskType.circuit_simplification: ServiceSubtype.CIRCUIT_SIMPLIFICATION_SMALL,
        TaskType.efeature_extraction: ServiceSubtype.EMODEL_FEATURES_EXTRACTION,
        TaskType.emodel_optimization: ServiceSubtype.EMODEL_OPTIMISATION,
        TaskType.emodel_validation: ServiceSubtype.EMODEL_VALIDATION,
        TaskType.circuit_synaptic_physiology_assignment: (
            ServiceSubtype.SYNAPSE_PARAMETERIZATION_SMALL
        ),
        TaskType.extracellular_recording_weights_calculation: (
            ServiceSubtype.EXTRACELLULAR_RECORDING_ARRAY_BUILD
        ),
        TaskType.circuit_simulation_neurodamus_cluster: ServiceSubtype.SMALL_SIM,
        TaskType.circuit_simulation_neurodamus_machine: ServiceSubtype.SMALL_SIM,
        TaskType.circuit_simulation_inait_machine: ServiceSubtype.SMALL_SIM,
        TaskType.circuit_simulation_brian2_machine: ServiceSubtype.BRIAN2_CIRCUIT_SIMULATION,
        TaskType.circuit_simulation_nest_machine: ServiceSubtype.NEST_CIRCUIT_SIMULATION,
        TaskType.ion_channel_fitting: ServiceSubtype.ION_CHANNEL_BUILD,
        TaskType.memodel_build: ServiceSubtype.SINGLE_CELL_BUILD,
        TaskType.ion_channel_model_simulation_execution: ServiceSubtype.ION_CHANNEL_SIM,
        TaskType.single_neuron_simulation_execution: ServiceSubtype.SINGLE_CELL_SIM,
        TaskType.single_neuron_synaptome_simulation_execution: ServiceSubtype.SYNAPTOME_SIM,
        TaskType.circuit_single_build: ServiceSubtype.SYNAPTOME_BUILD,
        TaskType.morphology_skeletonization: ServiceSubtype.NEURON_MESH_SKELETONIZATION,
        TaskType.em_synapse_mapping: ServiceSubtype.EM_SYNAPSE_MAPPING,
    }
    expected_count = {
        TaskType.circuit_extraction: 1,
        TaskType.circuit_simplification: 1,
        TaskType.efeature_extraction: 1,
        TaskType.emodel_optimization: 1,
        TaskType.emodel_validation: 1,
        TaskType.circuit_synaptic_physiology_assignment: 1,
        TaskType.extracellular_recording_weights_calculation: 1,
        TaskType.circuit_simulation_neurodamus_cluster: 1,
        TaskType.circuit_simulation_neurodamus_machine: 1,
        TaskType.circuit_simulation_inait_machine: 1,
        TaskType.circuit_simulation_brian2_machine: 1,
        TaskType.circuit_simulation_nest_machine: 1,
        TaskType.ion_channel_fitting: 1,
        TaskType.memodel_build: 1,
        TaskType.ion_channel_model_simulation_execution: 1,
        TaskType.single_neuron_simulation_execution: 1,
        TaskType.single_neuron_synaptome_simulation_execution: 1,
        TaskType.circuit_single_build: 1,
        TaskType.morphology_skeletonization: 800,
        TaskType.em_synapse_mapping: 1,
    }

    with (
        patch(
            "app.services.accounting._evaluate_circuit_simulation_parameters",
            return_value=accounting_parameters,
            autospec=True,
        ),
        patch(
            "app.services.accounting.estimate_skeletonization_count",
            return_value=expected_count[TaskType.morphology_skeletonization],
        ),
        patch(
            "app.services.accounting.estimate_circuit_extraction_count",
            return_value=expected_count[TaskType.circuit_extraction],
        ),
        patch(
            "app.services.accounting.load_circuit_simplification_single_config",
            return_value=MagicMock(algorithm=object()),
        ),
        patch(
            "app.services.accounting.estimate_circuit_simplification_count_from_config",
            return_value=expected_count[TaskType.circuit_simplification],
        ),
        patch(
            "app.services.accounting.service_subtype_for_algorithm_block",
            return_value=ServiceSubtype.CIRCUIT_SIMPLIFICATION_SMALL,
        ),
    ):
        res = test_module._evaluate_accounting_parameters(
            db_client=db_client,
            config_id=config_id,
            task_definition=task_definition,
        )
        assert res.service_subtype == expected_subtype[task_type]
        assert res.count == expected_count[task_type]


def test_circuit_extraction_without_neuron_set_is_an_invalid_config():
    with (
        patch(
            "app.services.accounting.estimate_circuit_extraction_count",
            side_effect=ConfigValidationError("No neuron set is selected."),
        ),
        pytest.raises(ApiError) as exc_info,
    ):
        test_module._evaluate_accounting_parameters(
            db_client=MagicMock(),
            config_id=uuid4(),
            task_definition=TASK_DEFINITIONS[TaskType.circuit_extraction],
        )
    assert exc_info.value.http_status_code == HTTPStatus.UNPROCESSABLE_ENTITY


def test_generate_accounting_callbacks(accounting_parameters):
    job_id = uuid4()

    res = test_module.generate_accounting_callbacks(
        task_type=TaskType.circuit_extraction,
        accounting_job_id=job_id,
        accounting_parameters=accounting_parameters,
        project_id=UUID(PROJECT_ID),
        virtual_lab_id=UUID(VIRTUAL_LAB_ID),
        callback_url="my-callback",
    )

    assert len(res) == 2

    failure_callback, success_callback = res

    assert failure_callback.event_type == CallBackEvent.job_on_failure
    assert failure_callback.action_type == CallBackAction.http_request_with_token

    assert success_callback.event_type == CallBackEvent.job_on_success
    assert success_callback.action_type == CallBackAction.http_request_with_token


def test_finish_accounting_session_success(monkeypatch, httpx_mock):
    monkeypatch.setattr(
        "app.services.accounting.settings.ACCOUNTING_BASE_URL",
        "http://accounting",
    )

    httpx_mock.add_response(
        method="POST",
        url="http://accounting/usage/oneshot",
        status_code=200,
    )

    client = httpx.Client()

    job_id = UUID(int=0)
    proj_id = UUID(int=1)

    test_module.finish_accounting_session(
        accounting_job_id=job_id,
        service_subtype="compute",
        count=3,
        project_id=proj_id,
        http_client=client,
    )

    # Assert request content
    request = httpx_mock.get_request()

    assert request.method == "POST"
    assert str(request.url) == "http://accounting/usage/oneshot"

    assert json.loads(request.content) == {
        "type": "oneshot",
        "subtype": "compute",
        "proj_id": str(proj_id),
        "count": "3",
        "job_id": str(job_id),
        "timestamp": ANY,
    }
