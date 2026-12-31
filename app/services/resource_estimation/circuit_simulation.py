import contextlib
import math

from entitysdk import Client, models
from entitysdk.types import AssetLabel
from pydantic import BaseModel, ConfigDict

from app.errors import ApiError, ApiErrorCode
from app.mappings import CLUSTER_INSTANCES_INFO
from app.schemas.cluster import ClusterInstanceInfo
from app.schemas.task import ClusterResources, LaunchableTaskDefinition, TaskLaunchSubmit
from obi_one.scientific.library.circuit_synapses import worst_case_share

# Units, in GiB: the unit of the estimate, as memory_per_instance_gb.
MIB = 2**-10
KIB = 2**-20
BYTE = 2**-30


class MemoryModel(BaseModel):
    """Peak memory of a neurodamus simulation, in GiB. See docs/circuit-simulation-resources.md."""

    model_config = ConfigDict(frozen=True)

    neurodamus_version: str = "4.3.0"
    per_rank_gb: float = 34.9 * MIB
    per_replay_spike_per_rank_gb: float = 41.4 * BYTE
    per_rank_with_lfp_gb: float = 6.5 * MIB
    per_cell_gb: float = 5.55 * MIB
    per_synapse_gb: float = 3.07 * KIB
    per_replayed_synapse_gb: float = 2.05 * KIB
    lfp_weights_factor: float = 1.04
    peak_memory_safety_factor: float = 1.15
    reserved_node_memory_fraction: float = 0.1
    per_cell_floor_gb: float = 0.03
    per_uncounted_cell_gb: float = 0.09

    def per_node_gb(self, ranks: int, spikes: int, *, lfp: bool) -> float:
        """Return the memory loaded in full in each node, however many nodes run the simulation.

        Every rank holds its own baseline and reads all the replay spikes, so each node needs
        this whole amount: more nodes do not reduce it.
        """
        per_rank = self.per_rank_gb + self.per_replay_spike_per_rank_gb * spikes
        if lfp:
            per_rank += self.per_rank_with_lfp_gb
        return self.peak_memory_safety_factor * ranks * per_rank

    def shared_by_nodes_gb(
        self, cells: int, synapses: int, replayed: int, lfp_weights_gb: float
    ) -> float:
        """Return the memory shared by all the nodes, in total.

        Each cell, with its synapses and LFP weights, is on one rank only, so the nodes divide
        this amount among them: each holds its share of it, on top of ``per_node_gb``.
        """
        return self.peak_memory_safety_factor * (
            self.per_cell_gb * cells
            + self.per_synapse_gb * synapses
            + self.per_replayed_synapse_gb * replayed
            + self.lfp_weights_factor * lfp_weights_gb
        )


MEMORY_MODEL = MemoryModel()


def lfp_weights_gb(config: models.Simulation, db_client: Client) -> float:
    """Estimate the size of the simulated cells' LFP weights, in GiB."""
    if not config.recording_arrays:
        return 0.0
    circuit = db_client.get_entity(entity_id=config.entity_id, entity_type=models.Circuit)
    worst_case_fraction_of_weights = worst_case_share(config.number_neurons, circuit.number_neurons)
    weights = 0
    for linked in config.recording_arrays:
        array = db_client.get_entity(
            entity_id=linked.id, entity_type=models.SimulatableExtracellularRecordingArray
        )
        matrices = db_client.select_assets(
            array, {"label": AssetLabel.electrode_array_weight_matrix}
        )
        for asset in matrices:
            if asset.size is None:
                msg = f"The weight matrix {asset.id} of recording array {array.id} has no size"
                raise ApiError(message=msg, error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR)
            weights += asset.size
    return worst_case_fraction_of_weights * weights * BYTE


def nodes_per_cell(per_cell_gb: float, cells: int, instance: ClusterInstanceInfo) -> int:
    return math.ceil(per_cell_gb * cells / instance.memory_per_instance_gb)


def simulation_nodes(
    config: models.Simulation,
    instance: ClusterInstanceInfo,
    db_client: Client,
) -> int:
    """Return the number of nodes the simulation needs."""
    cells = config.number_neurons
    # 0: not counted (simulations from before the counts, or not countable).
    synapses = config.number_synapses
    if not synapses:
        return nodes_per_cell(MEMORY_MODEL.per_uncounted_cell_gb, cells, instance)
    spikes = config.number_spikes_in_replay
    replayed = config.number_synapses_in_replay

    per_node = MEMORY_MODEL.per_node_gb(
        instance.ranks_per_instance, spikes, lfp=bool(config.recording_arrays)
    )
    shared = MEMORY_MODEL.shared_by_nodes_gb(
        cells, synapses, replayed, lfp_weights_gb(config, db_client)
    )
    usable = (1 - MEMORY_MODEL.reserved_node_memory_fraction) * instance.memory_per_instance_gb
    room = usable - per_node
    if room <= 0:
        raise ApiError(
            message=(
                f"The spike inputs of the simulation hold {spikes:,} spikes. Every one of the "
                f"{instance.ranks_per_instance} processes of a node reads them all, which needs "
                f"{per_node:,.0f} GB of the {instance.memory_per_instance_gb} GB of a node, "
                "however many nodes run it. Lower the rate, the duration or the sources of the "
                "spike stimuli."
            ),
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
        )
    nodes = max(
        math.ceil(shared / room),
        nodes_per_cell(MEMORY_MODEL.per_cell_floor_gb, cells, instance),
    )
    if instance.max_instances is not None and nodes > instance.max_instances:
        raise ApiError(
            message=(
                f"The simulation needs {nodes} nodes of {instance.memory_per_instance_gb} GB for "
                f"its {cells:,} neurons and {synapses:,} synapses, and at most "
                f"{instance.max_instances} are available. Simulate fewer neurons, or replay fewer "
                "sources."
            ),
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
        )
    return nodes


def estimate_task_resources(
    json_model: TaskLaunchSubmit,
    db_client: Client,
    task_definition: LaunchableTaskDefinition,
    compute_cell: str,
) -> ClusterResources:
    if compute_cell not in CLUSTER_INSTANCES_INFO:
        raise ApiError(
            message=(
                f"There is no cluster isntance info declared for compute_cell '{compute_cell}'"
            ),
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
        )

    config = db_client.get_entity(
        entity_id=json_model.config_id,
        entity_type=models.Simulation,
    )
    number_of_neurons = config.number_neurons

    # get instance types that support the neuron number in ascending order
    instances = sorted(
        [
            info
            for info in CLUSTER_INSTANCES_INFO[compute_cell]
            if info.max_neurons >= number_of_neurons
        ],
        key=lambda o: o.max_neurons,
    )

    if not instances:
        raise ApiError(
            message=(
                "No cluster instances are available that can support simulations "
                f"with {number_of_neurons} neurons. Available instances: {CLUSTER_INSTANCES_INFO}"
            ),
            error_code=ApiErrorCode.RESOURCE_ESTIMATION_ERROR,
        )

    # The smallest instance type that can run the simulation, e.g. whose nodes hold its spikes;
    # the refusal of the largest if none can.
    for instance in instances[:-1]:
        with contextlib.suppress(ApiError):
            n_nodes = simulation_nodes(config, instance, db_client)
            break
    else:
        instance = instances[-1]
        n_nodes = simulation_nodes(config, instance, db_client)

    return ClusterResources(
        **task_definition.resources.model_dump()
        | {"instances": n_nodes, "instance_type": instance.name, "compute_cell": compute_cell}
    )
