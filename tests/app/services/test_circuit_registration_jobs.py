"""Tests for the resource estimation of circuit validation and asset-generation jobs."""

from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services.resource_estimation.circuit_extraction import (
    CPU_MEMORY_COMBINATIONS,
    MAX_MEMORY_GB,
)
from app.services.resource_estimation.circuit_registration_jobs import (
    count_circuit_synapses,
    estimate_asset_job_resources,
    estimate_circuit_job_resources,
)
from obi_one.db_sdk.registration.circuit.launch_jobs import (
    ASSET_GENERATION_JOB_RESOURCES,
    JobResources,
)

MODULE = "app.services.resource_estimation.circuit_registration_jobs"


class TestEstimateCircuitJobResources:
    def test_small_circuit_keeps_minimum_memory(self):
        minimum = ASSET_GENERATION_JOB_RESOURCES

        resources = estimate_circuit_job_resources(1_000, minimum=minimum)

        assert (resources.cores, resources.memory_gb) == (minimum.cores, minimum.memory_gb)
        assert resources.timelimit == "02:00"
        assert resources.extra_storage_gb is None

    def test_scales_with_synapses(self):
        """nbS1-O1-sized circuit (560M synapses): 32 GB, 13 h and 200 GB of extra disk."""
        resources = estimate_circuit_job_resources(
            560_000_000, minimum=ASSET_GENERATION_JOB_RESOURCES
        )

        assert resources == JobResources(
            cores=8, memory_gb=32, timelimit="13:00", extra_storage_gb=200
        )

    def test_never_fewer_cores_than_minimum(self):
        minimum = JobResources(cores=4, memory_gb=8, timelimit="01:00")

        resources = estimate_circuit_job_resources(136_000_000, minimum=minimum)

        # 9.6 GB needed: the smallest 4-core machine with more than that
        assert (resources.cores, resources.memory_gb) == (4, 16)

    def test_time_limit_is_never_below_the_minimum(self):
        minimum = JobResources(cores=1, memory_gb=8, timelimit="05:30")

        resources = estimate_circuit_job_resources(1_000, minimum=minimum)

        assert resources.timelimit == "06:00"

    def test_time_limit_is_the_estimate_plus_an_hour(self):
        # 80M synapses: 0.84 h estimated, 1.68 h with the model's margin
        resources = estimate_circuit_job_resources(
            80_000_000, minimum=ASSET_GENERATION_JOB_RESOURCES
        )

        assert resources.timelimit == "03:00"

    def test_extra_storage_in_steps_of_50_gb(self):
        # 1 + 80M * 3.9e-7 = 32.2 GB
        resources = estimate_circuit_job_resources(
            80_000_000, minimum=ASSET_GENERATION_JOB_RESOURCES
        )

        assert resources.extra_storage_gb == 50

    def test_huge_circuit_gets_the_limits(self, caplog):
        resources = estimate_circuit_job_resources(
            10_000_000_000, minimum=ASSET_GENERATION_JOB_RESOURCES
        )

        assert resources == JobResources(
            cores=max(CPU_MEMORY_COMBINATIONS),
            memory_gb=MAX_MEMORY_GB,
            timelimit="24:00",
            extra_storage_gb=200,
        )
        assert "largest machine" in caplog.text
        assert "limit of 24 h" in caplog.text
        assert "limit of 200 GB" in caplog.text


class TestCountCircuitSynapses:
    def test_sums_chemical_and_electrical_edges(self):
        metrics = MagicMock()
        metrics.chemical_edge_populations = [
            MagicMock(number_of_edges=100),
            MagicMock(number_of_edges=20),
        ]
        metrics.electrical_edge_populations = [MagicMock(number_of_edges=3)]
        db_client = MagicMock()
        circuit_id = uuid4()

        with patch(f"{MODULE}.get_circuit_metrics", return_value=metrics) as mock_metrics:
            assert count_circuit_synapses(db_client, circuit_id) == 123

        kwargs = mock_metrics.call_args.kwargs
        assert kwargs["circuit_id"] == str(circuit_id)
        assert kwargs["db_client"] is db_client


class TestEstimateAssetJobResources:
    def test_uses_the_synapse_count(self):
        with patch(f"{MODULE}.count_circuit_synapses", return_value=560_000_000):
            resources = estimate_asset_job_resources(MagicMock(), uuid4())

        assert resources == JobResources(
            cores=8, memory_gb=32, timelimit="13:00", extra_storage_gb=200
        )

    def test_falls_back_to_the_default_resources_and_logs_the_error(self, caplog):
        circuit_id = uuid4()

        with patch(f"{MODULE}.count_circuit_synapses", side_effect=KeyError("missing property")):
            resources = estimate_asset_job_resources(MagicMock(), circuit_id)

        assert resources == ASSET_GENERATION_JOB_RESOURCES
        assert str(circuit_id) in caplog.text
        assert "KeyError" in caplog.text
