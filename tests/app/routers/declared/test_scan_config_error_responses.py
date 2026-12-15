"""The count and generate endpoints must fail in the same shape, since the UI posts to both."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.dependencies.entitysdk import get_client
from app.endpoints import scan_config
from obi_one.core.exception import ConfigValidationError
from obi_one.core.info import Info
from obi_one.core.scan_generation import SCAN_GENERATION_TASKS, GridScanGenerationTask
from obi_one.scientific.blocks.neuron_sets.predefined import (
    BiophysicalPopulationPredefinedNeuronSet,
)
from obi_one.scientific.blocks.stimuli.spike.poisson import PoissonSpikeStimulus
from obi_one.scientific.blocks.stimuli.spike.sinusoidal_poisson import (
    SinusoidalPoissonSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.stimulus import ConstantCurrentClampSomaticStimulus
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.replay_spike_budget import charge_replay_spikes
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.protocols_and_features.protocols import (  # ruff: ignore[line-too-long]
    IVProtocol,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationScanConfig,
)
from obi_one.types import ScanType

from tests.utils import CIRCUIT_DIR, make_efeature_extraction_config

COUNT_ENDPOINT = "/declared/scan_config/grid-scan-coordinate-count"
GENERATE_ENDPOINT = "/generated/circuit-simulation-scan-config-generate-grid"
BOTH_ENDPOINTS = [COUNT_ENDPOINT, GENERATE_ENDPOINT]

# The first thing each endpoint calls on the task, so patching it reaches that endpoint's own
# error handling.
FAILURE_HOOK = {
    COUNT_ENDPOINT: "multiple_value_parameters",
    GENERATE_ENDPOINT: "execute",
}

CIRCUIT_PATH = CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json"

DEPRECATION_MESSAGE = (
    "AllNeurons is deprecated and should not be used. Please use an alternative neuron set instead."
)

# Above MAX_N_COORDINATES (100), so the count endpoint rejects it.
OVERSIZED_SWEEP = [float(i) for i in range(200)]


def _payload(amplitude, duration=50.0):
    config = CircuitSimulationScanConfig.empty_config()
    config.set(
        Info(campaign_name="Test campaign", campaign_description="Test description"),
        name="info",
    )
    neuron_set = BiophysicalPopulationPredefinedNeuronSet(
        node_set="Layer6", population="S1nonbarrel_neurons"
    )
    config.add(neuron_set, name="my_set")
    # Carries a reference, so a test can point that reference at nothing.
    config.add(
        ConstantCurrentClampSomaticStimulus(
            neuron_set=neuron_set.ref, amplitude=amplitude, duration=duration
        ),
        name="stim",
    )
    config.set(
        CircuitSimulationScanConfig.Initialize(
            circuit=Circuit(name="c", path=str(CIRCUIT_PATH)),
            simulation_length=100.0,
        ),
        name="initialize",
    )
    config.fill_block_references_and_names()
    return json.loads(config.model_dump_json())


@pytest.fixture
def payload():
    """A body that passes request validation, so the request reaches the endpoint itself."""
    return _payload(0.1)


@pytest.fixture
def sweep_payload():
    """Two scanned parameters of 3 values: 9 coordinates as a grid, 3 as a coupled scan."""
    return _payload([0.1, 0.2, 0.3], duration=[10.0, 20.0, 30.0])


@pytest.fixture
def _stub_db_client(client, monkeypatch):
    """No database: generation registers nothing, so it runs without one."""
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: None)


def assert_error_envelope(response, *, status, reason):
    # `details[0].msg` and not `message`: request validation failures put a generic
    # "Validation error" in `message`, so only `details` always carries the reason.
    assert response.status_code == status, response.text

    body = response.json()
    assert set(body) == {"error_code", "message", "details"}
    assert body["message"]
    assert reason in body["details"][0]["msg"]
    return body


@pytest.mark.usefixtures("_stub_db_client")
@pytest.mark.parametrize("endpoint", BOTH_ENDPOINTS)
def test_dangling_block_reference_is_a_client_error(client, payload, endpoint):
    payload["stimuli"]["stim"]["neuron_set"]["block_name"] = "does_not_exist"

    response = client.post(endpoint, json=payload)

    assert_error_envelope(response, status=422, reason="does_not_exist")


@pytest.mark.usefixtures("_stub_db_client")
@pytest.mark.parametrize("endpoint", BOTH_ENDPOINTS)
def test_unrunnable_config_is_a_client_error(client, monkeypatch, payload, endpoint):
    def _raise(*_args, **_kwargs):
        raise ConfigValidationError(DEPRECATION_MESSAGE)

    monkeypatch.setattr(GridScanGenerationTask, FAILURE_HOOK[endpoint], _raise)

    response = client.post(endpoint, json=payload)

    body = assert_error_envelope(response, status=422, reason=DEPRECATION_MESSAGE)
    assert body["message"] == DEPRECATION_MESSAGE
    assert body["error_code"] == "INVALID_REQUEST"


@pytest.mark.usefixtures("_stub_db_client")
@pytest.mark.parametrize("endpoint", BOTH_ENDPOINTS)
def test_unexpected_failure_is_a_500_in_the_same_shape(client, monkeypatch, payload, endpoint):
    message = "circuit file is corrupt"

    def _raise(*_args, **_kwargs):
        raise RuntimeError(message)

    monkeypatch.setattr(GridScanGenerationTask, FAILURE_HOOK[endpoint], _raise)

    response = client.post(endpoint, json=payload)

    body = assert_error_envelope(response, status=500, reason=message)
    assert body["error_code"] == "INTERNAL_ERROR"


def test_too_many_coordinates_is_a_client_error(client):
    response = client.post(COUNT_ENDPOINT, json=_payload(OVERSIZED_SWEEP))

    assert_error_envelope(response, status=422, reason="exceeds maximum allowed 100")


def test_coordinate_count_succeeds_for_a_valid_config(client, payload):
    response = client.post(COUNT_ENDPOINT, json=payload)

    assert response.status_code == 200, response.text
    assert response.json() == 1


class FakeEntity:
    def __init__(self, entity_id):
        self.id = entity_id


class FakeCampaign(FakeEntity):
    pass


class FakeSimulation(FakeEntity):
    pass


class FakeGeneration(FakeEntity):
    pass


class RecordingDbClient:
    def __init__(self, *, fail=False):
        self.deleted = []
        self.fail = fail

    def delete_entity(self, *, entity_id, entity_type):
        if self.fail:
            msg = "entitycore is unavailable"
            raise RuntimeError(msg)
        self.deleted.append((entity_type.__name__, entity_id))


def _register_entities(self, **_kwargs):
    """Stands in for execute(): what it leaves registered once it returns."""
    self.form._campaign = FakeCampaign("campaign")
    self._single_configs = [
        SimpleNamespace(single_entity=FakeSimulation(f"simulation-{idx}")) for idx in range(2)
    ]
    self._campaign_generation = FakeGeneration("generation")


REGISTERED_IN_DELETION_ORDER = [
    ("FakeGeneration", "generation"),
    ("FakeSimulation", "simulation-1"),
    ("FakeSimulation", "simulation-0"),
    ("FakeCampaign", "campaign"),
]


def _use_db_client(client, monkeypatch, db_client):
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
    monkeypatch.setattr(GridScanGenerationTask, "execute", _register_entities)


def _fail_generation_with(monkeypatch, error):
    def _raise(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(scan_config, "run_tasks_for_generated_scan", _raise)


def test_a_rejected_generation_deletes_what_it_registered(client, monkeypatch, payload):
    db_client = RecordingDbClient()
    _use_db_client(client, monkeypatch, db_client)
    _fail_generation_with(monkeypatch, ConfigValidationError("Node set 'nope' not found"))

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert_error_envelope(response, status=422, reason="Node set 'nope' not found")
    assert db_client.deleted == REGISTERED_IN_DELETION_ORDER


def test_an_unexpected_failure_also_deletes_what_it_registered(client, monkeypatch, payload):
    db_client = RecordingDbClient()
    _use_db_client(client, monkeypatch, db_client)
    _fail_generation_with(monkeypatch, RuntimeError("circuit file is corrupt"))

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert_error_envelope(response, status=500, reason="circuit file is corrupt")
    assert db_client.deleted == REGISTERED_IN_DELETION_ORDER


def test_a_failed_cleanup_does_not_replace_the_original_error(client, monkeypatch, payload):
    _use_db_client(client, monkeypatch, RecordingDbClient(fail=True))
    _fail_generation_with(monkeypatch, ConfigValidationError("Node set 'nope' not found"))

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert_error_envelope(response, status=422, reason="Node set 'nope' not found")


def test_a_successful_generation_deletes_nothing(client, monkeypatch, payload):
    db_client = RecordingDbClient()
    _use_db_client(client, monkeypatch, db_client)
    monkeypatch.setattr(scan_config, "run_tasks_for_generated_scan", lambda *_a, **_k: None)

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert response.status_code == 200, response.text
    assert response.json() == "campaign"
    assert db_client.deleted == []


def _generate_replay_spikes(monkeypatch, spikes):
    def _charge(*_args, **_kwargs):
        charge_replay_spikes(spikes, PoissonSpikeStimulus())

    monkeypatch.setattr(scan_config, "run_tasks_for_generated_scan", _charge)


def test_a_campaign_over_the_replay_spike_budget_is_rejected_and_cleaned_up(
    client, monkeypatch, payload
):
    db_client = RecordingDbClient()
    _use_db_client(client, monkeypatch, db_client)
    monkeypatch.setattr(scan_config, "MAX_CAMPAIGN_REPLAY_SPIKES", 10)
    _generate_replay_spikes(monkeypatch, 11)

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert_error_envelope(response, status=422, reason="replay spikes of this campaign")
    assert db_client.deleted == REGISTERED_IN_DELETION_ORDER


def test_a_campaign_within_the_replay_spike_budget_is_generated(client, monkeypatch, payload):
    _use_db_client(client, monkeypatch, RecordingDbClient())
    monkeypatch.setattr(scan_config, "MAX_CAMPAIGN_REPLAY_SPIKES", 10)
    _generate_replay_spikes(monkeypatch, 10)

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert response.status_code == 200, response.text


def test_a_sinusoidal_block_over_its_spike_limit_is_a_client_error(client, monkeypatch, payload):
    _use_db_client(client, monkeypatch, RecordingDbClient())
    stim = SinusoidalPoissonSpikeStimulus(duration=1000.0, minimum_rate=1.0, maximum_rate=50.0)
    # 1,000,001 sources x 50 Hz x 1 s: one above the per-block limit
    monkeypatch.setattr(
        scan_config, "run_tasks_for_generated_scan", lambda *_a, **_k: stim.spike_chunks(1_000_001)
    )

    response = client.post(GENERATE_ENDPOINT, json=payload)

    assert_error_envelope(response, status=422, reason="maximum allowed number of spikes")


# The scan type travels in the config: absent (forms saved before it existed), unset, or named.
COUPLED_FIELDS = {"scan_type": "coupled"}
SCAN_TYPE_CASES = [
    ({}, ScanType.grid),
    ({"scan_type": None}, ScanType.grid),
    ({"scan_type": "grid"}, ScanType.grid),
    (COUPLED_FIELDS, ScanType.coupled),
]
COORDINATES = {ScanType.grid: 9, ScanType.coupled: 3}


class TestScanType:
    def test_every_generate_endpoint_takes_a_hidden_nullable_scan_type(self, client):
        openapi = client.app.openapi()
        schemas = openapi["components"]["schemas"]
        bodies = [
            operation["post"]["requestBody"]["content"]["application/json"]["schema"]["$ref"]
            for path, operation in openapi["paths"].items()
            if path.startswith("/generated")
        ]

        assert bodies
        for ref in bodies:
            form = schemas[ref.rsplit("/", 1)[-1]]
            scan_type = form["properties"]["scan_type"]
            assert scan_type["ui_hidden"] is True, ref
            assert {"type": "null"} in scan_type["anyOf"], ref
            assert "scan_type" not in form.get("required", []), ref

    @pytest.mark.parametrize(("fields", "scan_type"), SCAN_TYPE_CASES)
    def test_coordinate_count_follows_the_scan_type(self, client, sweep_payload, fields, scan_type):
        response = client.post(COUNT_ENDPOINT, json={**sweep_payload, **fields})

        assert response.status_code == 200, response.text
        assert response.json() == COORDINATES[scan_type]

    @pytest.mark.parametrize("endpoint", BOTH_ENDPOINTS)
    def test_coupled_lists_of_different_lengths_are_a_client_error(
        self, client, monkeypatch, endpoint
    ):
        db_client = MagicMock()
        monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: db_client)
        payload = _payload([0.1, 0.2, 0.3], duration=[10.0, 20.0])

        response = client.post(endpoint, json={**payload, **COUPLED_FIELDS})

        body = assert_error_envelope(response, status=422, reason="different lengths")
        assert "stimuli.stim.amplitude (3)" in body["message"]
        assert "stimuli.stim.duration (2)" in body["message"]
        assert db_client.method_calls == []

    @pytest.mark.parametrize("endpoint", BOTH_ENDPOINTS)
    def test_an_unknown_scan_type_is_a_client_error(self, client, payload, endpoint):
        response = client.post(endpoint, json={**payload, "scan_type": "diagonal"})

        assert_error_envelope(response, status=422, reason="Input should be 'grid' or 'coupled'")

    @pytest.mark.usefixtures("_stub_db_client")
    @pytest.mark.parametrize(("fields", "scan_type"), SCAN_TYPE_CASES)
    def test_generation_runs_the_task_of_the_scan_type(
        self, client, monkeypatch, sweep_payload, fields, scan_type
    ):
        generated = []
        monkeypatch.setattr(
            scan_config,
            "run_tasks_for_generated_scan",
            lambda scan, **_kwargs: generated.append(scan),
        )
        response = client.post(GENERATE_ENDPOINT, json={**sweep_payload, **fields})

        assert response.status_code == 200, response.text
        [scan] = generated
        assert type(scan) is SCAN_GENERATION_TASKS[scan_type]
        assert scan.form.scan_type == scan_type
        assert len(scan.single_configs) == COORDINATES[scan_type]


EFEATURE_GENERATE_ENDPOINT = "/generated/e-model-e-feature-extraction-scan-config-generate-grid"


@pytest.mark.usefixtures("_stub_db_client")
@pytest.mark.parametrize("endpoint", [COUNT_ENDPOINT, EFEATURE_GENERATE_ENDPOINT])
def test_efeature_protocol_without_amplitudes_is_a_client_error(client, endpoint):
    """The UI posts here before launching, so the user sees why nothing can be extracted."""
    payload = json.loads(make_efeature_extraction_config(IVProtocol()).model_dump_json())

    response = client.post(endpoint, json=payload)

    assert_error_envelope(response, status=422, reason="No amplitudes are selected for IV")
