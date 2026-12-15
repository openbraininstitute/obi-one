import re
import tempfile
from typing import Annotated

import entitysdk.client
from fastapi import APIRouter, Depends

from app.dependencies.auth import user_verified
from app.dependencies.entitysdk import get_client
from app.errors import internal_error, invalid_config_error
from app.logger import L
from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.core.run_tasks import run_tasks_for_generated_scan
from obi_one.core.scan_config import ScanConfig
from obi_one.core.scan_generation import ScanGenerationTask
from obi_one.scientific.library.constants import MAX_CAMPAIGN_REPLAY_SPIKES
from obi_one.scientific.library.replay_spike_budget import replay_spike_budget
from obi_one.scientific.tasks.build_synaptome.config import (
    MEModelSynapticModelPlacementScanConfig,
)
from obi_one.scientific.tasks.circuit_extraction.config import CircuitExtractionScanConfig
from obi_one.scientific.tasks.circuit_simplification.config import CircuitSimplificationScanConfig
from obi_one.scientific.tasks.create_recording_array.create_recording_array import (
    CreateExtracellularRecordingArrayScanConfig,
)
from obi_one.scientific.tasks.em_synapse_mapping.config import EMSynapseMappingScanConfig
from obi_one.scientific.tasks.emodel_building.task1_efeature_extraction.config import (
    EModelEFeatureExtractionScanConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    EModelOptimizationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.brian2.brian2_circuit import (
    Brian2CircuitSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.learning_engine.le_circuit import (
    LearningEngineCircuitSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.nest.nest_circuit import (
    NestCircuitSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_ion_channel_models import (
    IonChannelModelSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_me_model import (
    MEModelSimulationScanConfig,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_me_model_with_synapses import (  # ruff: ignore[line-too-long]
    MEModelWithSynapsesCircuitSimulationScanConfig,
)
from obi_one.scientific.tasks.ion_channel_modeling.config import IonChannelFittingScanConfig
from obi_one.scientific.tasks.memodel_build.config import MEModelBuildScanConfig
from obi_one.scientific.tasks.morphology_metrics.config import (
    MorphologyMetricsScanConfig,
)
from obi_one.scientific.tasks.schema_example.config import SchemaExampleScanConfig
from obi_one.scientific.tasks.skeletonization import SkeletonizationScanConfig
from obi_one.scientific.tasks.synapse_parameterization.config import (
    SynapseParameterizationScanConfig,
)

router = APIRouter(prefix="/generated", tags=["generated"], dependencies=[Depends(user_verified)])


def _error_detail(exc: Exception) -> str:
    """The most informative message the exception carries."""
    if len(exc.args) == 1:
        return str(exc.args[0])
    if len(exc.args) > 1:
        return str(exc.args)
    return str(exc)


def _delete_registered_entities(
    scan: ScanGenerationTask, db_client: entitysdk.client.Client
) -> None:
    """Take back what a failed generation registered, without masking why it failed."""
    try:
        scan.delete_registered_entities(db_client=db_client)
    except OBIONEError:
        L.exception("Failed generation left entities behind")


def create_endpoint_for_scan_config(
    model: type[ScanConfig],
    *,
    processing_method: str,
    data_postprocessing_method: str,
    execute_single_config_task: bool = True,
) -> None:
    """Create a FastAPI endpoint for generating scans based on an OBI ScanConfig model.

    The endpoint keeps its `-grid` path for existing clients; the config's `scan_type` picks
    grid or coupled.
    """
    # model_name: model in lowercase with underscores between words and "Forms" removed (i.e.
    # 'morphology_metrics_example')
    model_base_name = model.__name__.removesuffix("Form")
    pattern = r"[A-Z]+(?=[A-Z][a-z]|$)|[A-Z]?[a-z]+|[0-9]+"
    model_name = "-".join(word.lower() for word in re.findall(pattern, model_base_name))

    # Create endpoint name
    endpoint_name_with_slash = "/" + model_name + "-" + processing_method + "-grid"
    if data_postprocessing_method:
        endpoint_name_with_slash = endpoint_name_with_slash + "-" + data_postprocessing_method

    @router.post(endpoint_name_with_slash, summary=model.name, description=model.description)
    def endpoint(
        db_client: Annotated[entitysdk.client.Client, Depends(get_client)],
        form: model,  # ty:ignore[invalid-type-form]
    ) -> str:
        L.info(db_client)

        if model is SchemaExampleScanConfig:
            error_msg = f"{model.__name__} endpoint is non-functional."
            raise internal_error(error_msg)

        campaign = None
        with tempfile.TemporaryDirectory() as tdir:
            scan = ScanGenerationTask.from_config(
                form,
                # TODO: output_root=settings.OUTPUT_DIR / "fastapi_test" / model_name
                #        / "grid_scan", => ERA001 Found commented-out code
                output_root=tdir,
                coordinate_directory_option="ZERO_INDEX",
            )
            L.info("generate_scan: %s", scan.scan_type)
            try:
                # The whole campaign is generated within this request, so its spikes are bounded
                with replay_spike_budget(MAX_CAMPAIGN_REPLAY_SPIKES):
                    scan.execute(db_client=db_client)
                    campaign = scan.form.campaign
                    if execute_single_config_task:
                        run_tasks_for_generated_scan(scan, db_client=db_client, entity_cache=True)

            except ConfigValidationError as e:
                L.info("Rejected unrunnable config: %s", e)

                _delete_registered_entities(scan, db_client)
                raise invalid_config_error(str(e)) from e

            except Exception as e:
                error_msg = _error_detail(e)

                L.error(error_msg)

                _delete_registered_entities(scan, db_client)
                raise internal_error(error_msg) from e

            else:
                L.info("Scan generated successfully")
                if campaign is not None:
                    return str(campaign.id)

                L.info("No campaign generated")
                return ""


def activate_scan_config_endpoints() -> None:
    # Create endpoints for each OBI ScanConfig subclass.
    scan_configs: list[tuple[type[ScanConfig], str, str, bool]] = [
        (CircuitSimulationScanConfig, "generate", "", True),
        (Brian2CircuitSimulationScanConfig, "generate", "", True),
        (NestCircuitSimulationScanConfig, "generate", "", True),
        (MEModelSimulationScanConfig, "generate", "", True),
        (MEModelWithSynapsesCircuitSimulationScanConfig, "generate", "", True),
        (MorphologyMetricsScanConfig, "run", "", True),
        (IonChannelModelSimulationScanConfig, "generate", "", True),
        (IonChannelFittingScanConfig, "generate", "", False),
        (MEModelBuildScanConfig, "generate", "", False),
        (CircuitExtractionScanConfig, "generate", "", False),
        (CircuitSimplificationScanConfig, "generate", "", False),
        (SkeletonizationScanConfig, "generate", "", False),
        (SchemaExampleScanConfig, "generate", "", False),
        (EMSynapseMappingScanConfig, "generate", "", False),
        (EModelEFeatureExtractionScanConfig, "generate", "", False),
        (CreateExtracellularRecordingArrayScanConfig, "generate", "", False),
        (LearningEngineCircuitSimulationScanConfig, "generate", "", True),
        (SynapseParameterizationScanConfig, "generate", "", False),
        (MEModelSynapticModelPlacementScanConfig, "generate", "", False),
    ]
    # EModel Optimization (Task 2) requires the optional `emodel` dependency group
    # (bluepyemodel). Skip registering its endpoint rather than making `import
    # app.application` fail entirely when the extra is not installed. See the
    # corresponding guard in obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.
    if EModelOptimizationScanConfig is not None:
        scan_configs.append((EModelOptimizationScanConfig, "generate", "", False))
        from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.config import (  # ruff: ignore[import-outside-top-level]
            EModelValidationScanConfig,
        )

        scan_configs.append((EModelValidationScanConfig, "generate", "", False))

    for (
        form,
        processing_method,
        data_postprocessing_method,
        execute_single_config_task,
    ) in scan_configs:
        create_endpoint_for_scan_config(
            form,
            processing_method=processing_method,
            data_postprocessing_method=data_postprocessing_method,
            execute_single_config_task=execute_single_config_task,
        )

    return router  # ty:ignore[invalid-return-type]
