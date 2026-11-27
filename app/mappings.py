from collections.abc import Iterable
from pathlib import Path

from entitysdk import models
from entitysdk.types import TaskActivityType, TaskConfigType

from app.config import settings
from app.schemas.cluster import ClusterInstanceInfo
from app.schemas.task import (
    AnyTaskDefinition,
    BuiltinCode,
    Capabilities,
    ClusterResources,
    LaunchableTaskDefinition,
    MachineResources,
    PythonRepositoryCode,
    TaskDefinition,
    TaskDefinitionLegacy,
    TaskGroupLegacyDefinition,
)
from app.types import BuiltinScript, MachineExecutorImageType, MachinePlacementType, TaskType
from obi_one.config import settings as obi_settings
from obi_one.db_sdk.em_cell_mesh import CONVERSION_JOB_MEMORY_GB, settle_meshes_of_failed_job
from obi_one.utils.versions import release_tag_ref

OBI_ONE_CODE_PATH = str(Path(settings.OBI_ONE_LAUNCH_PATH) / "main.py")
OBI_ONE_DEPS_DIR = Path(settings.OBI_ONE_LAUNCH_PATH) / "dependencies"


def _obi_one_code(
    deps_name: str,
    *,
    capabilities: Capabilities | None = None,
) -> PythonRepositoryCode:
    """Standard obi-one launch code: the obi-one repo at the service's release tag, running main.py.

    Legacy tasks with a different repo/entrypoint build ``PythonRepositoryCode`` directly.
    """
    return PythonRepositoryCode(
        location=settings.OBI_ONE_REPO,
        ref=release_tag_ref(settings.APP_VERSION),
        path=OBI_ONE_CODE_PATH,
        dependencies=str(OBI_ONE_DEPS_DIR / deps_name),
        capabilities=capabilities or Capabilities(),
    )


def _neurodamus_image_code() -> PythonRepositoryCode:
    """Launch code for tasks that run on the neurodamus executor image."""
    return _obi_one_code("neurodamus_image.txt", capabilities=Capabilities(private_packages=True))


def _build_task_definitions(
    definitions: Iterable[AnyTaskDefinition],
) -> dict[TaskType, AnyTaskDefinition]:
    """Index ``definitions`` by their own ``task_type``, rejecting duplicates.

    Keying by ``task_type`` means each task type is written once per definition.
    """
    result: dict[TaskType, AnyTaskDefinition] = {}
    for definition in definitions:
        if definition.task_type in result:
            msg = f"Duplicate task definition for {definition.task_type!r}"
            raise ValueError(msg)
        result[definition.task_type] = definition
    return result


_TASK_DEFINITIONS: list[AnyTaskDefinition] = [
    TaskDefinition(
        task_type=TaskType.circuit_extraction,
        config_type=TaskConfigType.circuit_extraction__config,
        activity_type=TaskActivityType.circuit_extraction__execution,
        code=_obi_one_code("circuit_extraction.txt"),
        resources=MachineResources(
            cores=1,
            memory=2,
            timelimit="00:10",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinition(
        task_type=TaskType.circuit_single_build,
        config_type=TaskConfigType.circuit_single_build__config,
        activity_type=TaskActivityType.circuit_single_build__execution,
        code=_obi_one_code("synaptome_build.txt"),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="00:30",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskGroupLegacyDefinition(
        task_type=TaskType.circuit_simulation,
        config_type=models.Simulation,
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_inait_machine,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=PythonRepositoryCode(
            location="https://github.com/openbraininstitute-partners/inait",
            ref="commit:62a6257b91872483ee6ffd6d5f61ba8642ffe67f",
            path="scripts/simulate-circuits/run.py",
            dependencies="scripts/simulate-circuits/requirements.txt",
            staged_directories=["wheels", "scripts/simulate-circuits/"],
        ),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_inait,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_brian2_machine,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=PythonRepositoryCode(
            location=settings.OBI_ONE_REPO,
            ref=release_tag_ref(settings.APP_VERSION),
            path="obi_one/scientific/library/simulation/brian2/simulate_brian2.py",
            dependencies="launch_scripts/launch_brian2_simulation/dependencies/brian2.txt",
            staged_directories=[],
        ),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_neuron,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="00:10",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_neurodamus_machine,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=4,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_nest_machine,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_obi_one_code("nest.txt"),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.circuit_simulation_neurodamus_cluster,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=BuiltinCode(
            script=BuiltinScript.circuit_simulation,
        ),
        resources=ClusterResources(
            instances=1,
            instance_type="small",
            timelimit=None,
            compute_cell="local",
        ),
    ),
    TaskDefinition(
        task_type=TaskType.ion_channel_fitting,
        config_type=TaskConfigType.ion_channel_modeling__config,
        activity_type=TaskActivityType.ion_channel_modeling__execution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinition(
        task_type=TaskType.memodel_build,
        config_type=TaskConfigType.memodel_build__config,
        activity_type=TaskActivityType.memodel_build__execution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=4,
            memory=8,
            timelimit="00:30",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.ion_channel_model_simulation_execution,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=4,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.single_neuron_simulation_execution,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=4,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinitionLegacy(
        task_type=TaskType.single_neuron_synaptome_simulation_execution,
        config_type=models.Simulation,
        activity_type=models.SimulationExecution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=4,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.ecs_ec2,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinition(
        task_type=TaskType.circuit_synaptic_physiology_assignment,
        config_type=TaskConfigType.circuit_synaptic_physiology_assignment__config,
        activity_type=TaskActivityType.circuit_synaptic_physiology_assignment__execution,
        code=_obi_one_code("synapse_parameterization.txt"),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinition(
        task_type=TaskType.em_synapse_mapping,
        config_type=TaskConfigType.em_synapse_mapping__config,
        activity_type=TaskActivityType.em_synapse_mapping__execution,
        code=_obi_one_code(
            "em_synapse_mapping.txt",
            capabilities=Capabilities(
                env_secrets=[obi_settings.cave_client_config.microns_api_key]
            ),
        ),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="00:30",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinition(
        task_type=TaskType.efeature_extraction,
        config_type=TaskConfigType.efeature_extraction__config,
        activity_type=TaskActivityType.efeature_extraction__execution,
        code=_obi_one_code("emodel_building.txt"),
        resources=MachineResources(
            cores=1,
            memory=4,
            timelimit="00:30",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinition(
        task_type=TaskType.emodel_optimization,
        config_type=TaskConfigType.emodel_optimization__config,
        activity_type=TaskActivityType.emodel_optimization__execution,
        code=BuiltinCode(script=BuiltinScript.emodel_optimisation),
        resources=ClusterResources(
            instances=1,
            instance_type="large",
            timelimit="02:00",
            compute_cell="cell_a",
        ),
    ),
    TaskDefinition(
        task_type=TaskType.emodel_validation,
        config_type=TaskConfigType.optimized_emodel_analysis_validation__config,
        activity_type=TaskActivityType.optimized_emodel_analysis_validation__execution,
        code=_obi_one_code("emodel_building.txt"),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="01:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    TaskDefinition(
        task_type=TaskType.extracellular_recording_weights_calculation,
        config_type=TaskConfigType.extracellular_recording_weights_calculation__config,
        activity_type=TaskActivityType.extracellular_recording_weights_calculation__execution,
        code=_neurodamus_image_code(),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
            image_type=MachineExecutorImageType.python_3_12_openmpi5_neuron9_neurodamus,
        ),
    ),
    TaskDefinition(
        task_type=TaskType.morphology_skeletonization,
        config_type=TaskConfigType.skeletonization__config,
        activity_type=TaskActivityType.skeletonization__execution,
        code=_obi_one_code("skeletonization.txt", capabilities=Capabilities(private_packages=True)),
        resources=MachineResources(
            cores=16,
            memory=32,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
    # Disk is sized for a 6 GB OBJ; the task refuses a mesh pylmesh can't hold in this memory
    # (about 155M triangles, see conversion.py). pylmesh is single-threaded;
    # the 4 vCPU are what Fargate pairs with 30 GB.
    TaskDefinition(
        task_type=TaskType.em_cell_mesh_conversion,
        config_type=TaskConfigType.em_cell_mesh_conversion__config,
        activity_type=TaskActivityType.em_cell_mesh_conversion__execution,
        code=_obi_one_code("default.txt"),
        resources=MachineResources(
            cores=4,
            memory=CONVERSION_JOB_MEMORY_GB,
            timelimit="00:45",
            compute_cell="local",
            ephemeral_storage=30,
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
        on_failure=settle_meshes_of_failed_job,
    ),
    TaskDefinition(
        task_type=TaskType.circuit_simplification,
        config_type=TaskConfigType.circuit_simplification__config,
        activity_type=TaskActivityType.circuit_simplification__execution,
        code=_obi_one_code(
            "circuit_simplification.txt", capabilities=Capabilities(private_packages=True)
        ),
        resources=MachineResources(
            cores=1,
            memory=8,
            timelimit="02:00",
            compute_cell="local",
            placement_type_map={
                "cell_a": MachinePlacementType.fargate,
                "cell_b": MachinePlacementType.azure_container_apps,
            },
        ),
    ),
]

TASK_DEFINITIONS: dict[TaskType, AnyTaskDefinition] = _build_task_definitions(_TASK_DEFINITIONS)


def get_launchable_task_definition(task_type: TaskType) -> LaunchableTaskDefinition:
    """Return a launchable task definition (with code and resources).

    ``TaskGroupLegacyDefinition`` entries are selectors only and must be resolved to a concrete
    task type before calling this.
    """
    task_definition = TASK_DEFINITIONS[task_type]
    if isinstance(task_definition, TaskGroupLegacyDefinition):
        msg = f"Task type '{task_type}' is a task group, not a launchable task"
        raise TypeError(msg)
    return task_definition


CLUSTER_INSTANCES_INFO = {
    "cell_a": [
        ClusterInstanceInfo(
            name="small",
            max_neurons=100,
            memory_per_instance_gb=16,
            ranks_per_instance=4,  # t3a.xlarge, hardware threads (pcs-queue-small)
            max_instances=12,  # aws-terraform-deployment launch_system/pcs.tf
        ),
        ClusterInstanceInfo(
            name="large",
            max_neurons=1_000_000,
            memory_per_instance_gb=768,
            ranks_per_instance=192,  # hpc7a.96xlarge (pcs-queue-large)
            # pcs_large_nodes_max_instance_count in aws-terraform-deployment main.tf
            max_instances=20,
        ),
    ],
    "cell_b": [
        ClusterInstanceInfo(
            name="small",
            max_neurons=100,
            memory_per_instance_gb=8,
            # The small pool of azure-terraform-deployment is Standard_D4s_v5. launch-system sends
            # jobs to the pool "timestamped-neurodamus", which is not in that repository.
            ranks_per_instance=4,
        ),
        ClusterInstanceInfo(
            name="large",
            max_neurons=1_000_000,
            memory_per_instance_gb=788,
            # Standard_HB176rs_v4, the large pool of azure-terraform-deployment. Its nodes are
            # limited by the vCPU quota of the subscription (pool allocation "UserSubscription").
            ranks_per_instance=176,
        ),
    ],
}
