import abc
import logging
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, ClassVar

from entitysdk.client import Client
from entitysdk.models import Simulation, SimulationCampaign, SimulationGeneration
from entitysdk.types import AssetLabel, ContentType
from libsonata import SimulatorType
from pydantic import Field, NonNegativeFloat, PositiveFloat

from obi_one.core.block import Block
from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.serialization_constants import (
    COORDINATE_CONFIG_FILENAME,
    SCAN_CONFIG_FILENAME,
)
from obi_one.core.single import SingleConfigMixin
from obi_one.core.units import Units
from obi_one.scientific.blocks.neuron_sets.specific import (
    AllBiophysicalNeurons,
    AllPointNeurons,
    AllVirtualNeurons,
)
from obi_one.scientific.from_id.circuit_from_id import (
    CircuitFromID,
    MEModelWithSynapsesCircuitFromID,
)
from obi_one.scientific.from_id.memodel_from_id import MEModelFromID
from obi_one.scientific.library.constants import (
    DEFAULT_SIMULATION_LENGTH_MILLISECONDS,
    MAX_SIMULATION_LENGTH_MILLISECONDS,
    MIN_SIMULATION_LENGTH_MILLISECONDS,
)
from obi_one.scientific.library.entity_property_types import (
    MappedPropertiesGroup,
)
from obi_one.scientific.library.info_scan_config.config import InfoScanConfig
from obi_one.scientific.library.ion_channel_model_circuit import CircuitFromIonChannelModels
from obi_one.scientific.unions_and_references.neuron_sets import (
    BiophysicalNeuronSetReference,
    PointNeuronSetReference,
    VirtualNeuronSetReference,
)

if TYPE_CHECKING:
    from obi_one.scientific.library.circuit import Circuit

SONATA_VERSION = 2.4

L = logging.getLogger(__name__)


DEFAULT_TIMESTAMPS_NAME = "Default: Simulation Start (0 ms)"
DEFAULT_DISTRIBUTION_NAME = "Default: Exponential, scale 50 ms"
DEFAULT_MORPHOLOGY_LOCATIONS_NAME = "Default: Soma (no explicit compartment)"


class BlockGroup(StrEnum):
    """Enumeration of block groups for simulation configuration."""

    SETUP_BLOCK_GROUP = "Setup"
    STIMULI_RECORDINGS_BLOCK_GROUP = "Stimuli & recordings"
    TARGETING_BLOCK_GROUP = "Targets"
    DISTRIBUTIONS_BLOCK_GROUP = "Distributions"
    CIRCUIT_COMPONENTS_BLOCK_GROUP = "Circuit components"
    CIRCUIT_MANIPULATIONS_GROUP = "Manipulations"
    EVENTS_GROUP = "Events"


# NEURON and CoreNEURON simulate the same circuits.
NEURON_SIMULATORS = {SimulatorType.NEURON.name, SimulatorType.CORENEURON.name}


class BaseSimulationScanConfig(InfoScanConfig, abc.ABC):
    """Abstract base class for simulation scan configurations."""

    name: ClassVar[str] = "Simulation Campaign"
    description: ClassVar[str] = "SONATA simulation campaign"

    _campaign: SimulationCampaign | None = None
    _sonata_version: ClassVar[float] = SONATA_VERSION
    _target_simulator: ClassVar[SimulatorType] = None
    _timestep: ClassVar[None] = None
    default_node_set_name: ClassVar[str] = "Default: All Biophysical Neurons"
    default_neuron_set_type: ClassVar[type[AllBiophysicalNeurons]] = AllBiophysicalNeurons

    # A neuron set reference left unset is filled in with the default for its own population
    # type, which may differ from the simulation-wide default. Every simulation config needs all
    # three, whatever its own default is: a point-only config can still hold a virtual set, and a
    # biophysical one can hold both.
    default_virtual_node_set_name: ClassVar[str] = "Default: All Virtual Neurons"
    default_point_node_set_name: ClassVar[str] = "Default: All Point Neurons"
    default_virtual_neuron_set_type: ClassVar[type[AllVirtualNeurons]] = AllVirtualNeurons
    default_point_neuron_set_type: ClassVar[type[AllPointNeurons]] = AllPointNeurons

    @property
    def default_neuron_set_reference(
        self,
    ) -> BiophysicalNeuronSetReference:
        """The default neuron set reference for the simulation."""
        default_neuron_set_block_reference = BiophysicalNeuronSetReference(
            block_dict_name="neuron_sets", block_name=self.default_node_set_name
        )

        default_neuron_set_block_reference.block = self.default_neuron_set_type()
        default_neuron_set_block_reference.block.set_block_name(self.default_node_set_name)

        return default_neuron_set_block_reference

    @property
    def default_virtual_neuron_set_reference(
        self,
    ) -> VirtualNeuronSetReference:
        """The default virtual neuron set reference for the simulation."""
        ref = VirtualNeuronSetReference(
            block_dict_name="neuron_sets", block_name=self.default_virtual_node_set_name
        )
        ref.block = self.default_virtual_neuron_set_type()
        ref.block.set_block_name(self.default_virtual_node_set_name)
        return ref

    @property
    def default_point_neuron_set_reference(
        self,
    ) -> PointNeuronSetReference:
        """The default point neuron set reference for the simulation."""
        ref = PointNeuronSetReference(
            block_dict_name="neuron_sets", block_name=self.default_point_node_set_name
        )
        ref.block = self.default_point_neuron_set_type()
        ref.block.set_block_name(self.default_point_node_set_name)
        return ref

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.PROPERTY_ENDPOINTS: {
            MappedPropertiesGroup.CIRCUIT: "/mapped-circuit-properties/{circuit_id}",
            MappedPropertiesGroup.NEURONAL_MANIPULATION: (
                "/circuit-neuronal-manipulation-properties-by-neuron-set"
            ),
        },
    }

    class Initialize(Block):
        simulation_length: (
            Annotated[
                NonNegativeFloat,
                Field(ge=MIN_SIMULATION_LENGTH_MILLISECONDS, le=MAX_SIMULATION_LENGTH_MILLISECONDS),
            ]
            | Annotated[
                list[
                    Annotated[
                        NonNegativeFloat,
                        Field(
                            ge=MIN_SIMULATION_LENGTH_MILLISECONDS,
                            le=MAX_SIMULATION_LENGTH_MILLISECONDS,
                        ),
                    ]
                ],
                Field(min_length=1),
            ]
        ) = Field(
            default=DEFAULT_SIMULATION_LENGTH_MILLISECONDS,
            title="Duration",
            description="Simulation length in milliseconds (ms).",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
                SchemaKey.UNITS: Units.MILLISECONDS,
            },
        )

        v_init: float | list[float] = Field(
            default=-80.0,
            title="Initial voltage",
            description="Initial membrane potential in millivolts (mV).",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.FLOAT_PARAMETER_SWEEP,
                SchemaKey.UNITS: Units.MILLIVOLTS,
            },
        )
        random_seed: int | list[int] = Field(
            default=1,
            title="Random seed",
            description="Random seed for the simulation.",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.INT_PARAMETER_SWEEP,
            },
        )

    initialize: Initialize

    def validate_circuit(self, circuit: "Circuit | None") -> None:
        """Check the resolved circuit can be simulated by this configuration's simulator.

        Called by the generation task once the circuit is staged. The job is dispatched on the
        ``target_simulator`` this configuration writes, so a circuit that declares another
        simulator would only fail once launched. A circuit that declares none is accepted.
        Simulators with structural requirements extend this to fail early with a clear message.
        """
        if circuit is None:
            return
        circuit_simulator = circuit.sonata_circuit.config.get("target_simulator")
        if circuit_simulator is None:
            return
        simulators = {circuit_simulator, self.target_simulator.name}
        if len(simulators) > 1 and not simulators <= NEURON_SIMULATORS:
            msg = (
                f"Circuit '{circuit.name}' targets the {circuit_simulator} simulator, but this "
                f"configuration simulates with {self.target_simulator.name}."
            )
            raise ConfigValidationError(msg)

    def validate_recordings(self, circuit: "Circuit") -> None:
        """Check the simulator's job can hold every recording this configuration asks for.

        Called by the generation task once every recording has a neuron set, so the recorded
        neurons can be counted. The default accepts anything; simulators whose recordings are
        bounded by the job's memory override it to fail before anything is launched.
        """

    def validate_sonata_config(self, sonata_config: dict, circuit: "Circuit | None") -> None:
        """Check the assembled SONATA config can be run by this configuration's simulator.

        Called by the generation task once the inputs, reports and connection overrides are in
        *sonata_config*, before it is written. The default accepts anything; simulators that
        refuse some of them when they run override it to refuse them here instead.
        """

    def base_sonata_config(self, sonata_config: dict | None = None) -> dict:
        """Returns the base SONATA configuration for the simulation campaign."""
        if sonata_config is None:
            sonata_config = {}

        sonata_config["version"] = self._sonata_version
        if self._target_simulator is None:
            msg = "Target simulator not specified for simulation campaign."
            raise NotImplementedError(msg)
        sonata_config["target_simulator"] = self._target_simulator.name

        sonata_config["run"] = {}
        sonata_config["run"]["dt"] = self.timestep
        sonata_config["run"]["random_seed"] = self.initialize.random_seed
        sonata_config["run"]["tstop"] = self.initialize.simulation_length

        sonata_config["conditions"] = {}
        sonata_config["conditions"]["v_init"] = self.initialize.v_init

        sonata_config["output"] = {}
        sonata_config["output"]["output_dir"] = "output"
        sonata_config["output"]["spikes_file"] = "spikes.h5"

        return sonata_config

    @property
    def target_simulator(self) -> SimulatorType:
        """The target simulator for the simulation campaign."""
        if self._target_simulator is None:
            msg = "Target simulator not specified for simulation campaign."
            raise NotImplementedError(msg)
        return self._target_simulator

    @property
    def timestep(self) -> PositiveFloat:
        """The simulation timestep."""
        if self._timestep is None:
            msg = "Timestep not specified for simulation campaign."
            raise NotImplementedError(msg)
        return self._timestep

    def entity_id_for_campaign_entity_generation(self) -> str:
        """Determines the entity ID for the simulation campaign based on the circuit."""
        if isinstance(self.initialize.circuit, list):  # ty:ignore[unresolved-attribute]
            if len(self.initialize.circuit) != 1:  # ty:ignore[unresolved-attribute]
                msg = "Only single circuit/MEModel currently supported for \
                    simulation campaign database persistence."
                raise OBIONEError(msg)
            return self.initialize.circuit[0].id_str  # ty:ignore[unresolved-attribute]
        if self.initialize.circuit is None:  # ty:ignore[unresolved-attribute]
            msg = "Circuit must be specified to determine entity ID for simulation campaign."
            raise OBIONEError(msg)
        try:
            return self.initialize.circuit.id_str  # ty:ignore[unresolved-attribute]
        except AttributeError as err:
            msg = "self.initialize.circuit must have an id_str attribute."
            raise OBIONEError(msg) from err

    def create_campaign_entity_with_config(  # ty:ignore[invalid-method-override]
        self,
        output_root: Path,
        multiple_value_parameters_dictionary: dict | None = None,
        *,
        db_client: Client,
    ) -> SimulationCampaign:
        """Initializes the simulation campaign in the database."""
        L.info("1. Initializing simulation campaign in the database...")
        if multiple_value_parameters_dictionary is None:
            multiple_value_parameters_dictionary = {}

        L.info("-- Register SimulationCampaign Entity")

        self._campaign = db_client.register_entity(
            SimulationCampaign(
                name=self.info.campaign_name,
                description=self.info.campaign_description,
                entity_id=self.entity_id_for_campaign_entity_generation(),
                scan_parameters=multiple_value_parameters_dictionary,
            )
        )

        L.info("-- Upload campaign_generation_config")
        _ = db_client.upload_file(
            entity_id=self._campaign.id,
            entity_type=SimulationCampaign,
            file_path=output_root / SCAN_CONFIG_FILENAME,
            file_content_type=ContentType.application_json,
            asset_label=AssetLabel.campaign_generation_config,
        )

        return self._campaign

    def create_campaign_generation_entity(
        self,
        simulations: list[Simulation],
        db_client: Client,
    ) -> SimulationGeneration:  # ty:ignore[invalid-method-override]
        L.info("3. Saving completed simulation campaign generation")

        L.info("-- Register SimulationGeneration Entity")
        return db_client.register_entity(
            SimulationGeneration(
                start_time=datetime.now(UTC),
                used=[self._campaign],
                generated=simulations,
            )
        )


class SimulationSingleConfigMixin(SingleConfigMixin):
    """Mixin for CircuitSimulationSingleConfig and MEModelSimulationSingleConfig.

    Inherits from SingleConfigMixin and overrides create_single_entity_with_config
    to register a Simulation entity instead of a generic TaskConfig.
    """

    def create_single_entity_with_config(  # ty:ignore[invalid-method-override]
        self,
        campaign: SimulationCampaign,
        db_client: Client,
    ) -> Simulation:
        """Saves the simulation to the database."""
        L.info(f"2.{self.idx} Saving simulation {self.idx} to database...")

        if hasattr(self.initialize, "circuit"):  # ty:ignore[unresolved-attribute]
            circuit = self.initialize.circuit  # ty:ignore[unresolved-attribute]
        elif hasattr(self, "circuit"):
            circuit = self.circuit

        if not isinstance(
            circuit,
            (
                CircuitFromID,
                MEModelFromID,
                MEModelWithSynapsesCircuitFromID,
                CircuitFromIonChannelModels,
            ),
        ):
            msg = (
                "Simulation can only be saved to entitycore if circuit is CircuitFromID "
                "or MEModelFromID"
            )
            raise OBIONEError(msg)

        L.info("-- Register Simulation Entity")
        self._single_entity = db_client.register_entity(
            Simulation(
                name=f"Simulation {self.idx}",
                description=f"Simulation {self.idx}",
                scan_parameters=self.single_coordinate_scan_params.dictionary_representation(),
                entity_id=self.entity_id_for_campaign_entity_generation(),  # ty:ignore[unresolved-attribute]
                simulation_campaign_id=campaign.id,
                number_neurons=-1,
            )
        )

        L.info("-- Upload simulation_generation_config")
        _ = db_client.upload_file(
            entity_id=self.single_entity.id,
            entity_type=Simulation,
            file_path=Path(self.coordinate_output_root, COORDINATE_CONFIG_FILENAME),
            file_content_type=ContentType.application_json,
            asset_label=AssetLabel.simulation_generation_config,
        )

        return self._single_entity
