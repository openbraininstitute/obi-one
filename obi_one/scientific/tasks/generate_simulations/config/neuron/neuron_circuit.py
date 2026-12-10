import logging
from typing import ClassVar, Literal, override

from pydantic import Field

from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.scientific.blocks.stimuli.stimulus import ContinuousStimulusWithoutTimestamps
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.entity_property_types import MappedPropertiesGroup
from obi_one.scientific.library.gap_junction_corrections import (
    cells_with_gap_junction_corrections,
)
from obi_one.scientific.tasks.generate_simulations.config.base import (
    DEFAULT_DISTRIBUTION_NAME,
    DEFAULT_MORPHOLOGY_LOCATIONS_NAME,
    DEFAULT_TIMESTAMPS_NAME,
    BlockGroup,
    SimulationSingleConfigMixin,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_base import (
    NeuronSimulationScanConfig,
)
from obi_one.scientific.unions_and_references.circuit import CircuitDiscriminator
from obi_one.scientific.unions_and_references.combined_neuron_sets import (
    ALL_NEURON_SETS_REFERENCE_TYPES,
    NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
    NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION,
    NEURONSimulationNeuronSetUnion,
)
from obi_one.scientific.unions_and_references.distributions import (
    AllDistributionsReference,
    AllDistributionsUnion,
)
from obi_one.scientific.unions_and_references.manipulations import (
    SynapticManipulationsReference,
    SynapticManipulationsUnion,
)
from obi_one.scientific.unions_and_references.morphology_locations import (
    CircuitMorphologyLocationUnion,
    MorphologyLocationsReference,
)
from obi_one.scientific.unions_and_references.neuron_sets import (
    BiophysicalNeuronSetReference,
    PointNeuronSetReference,
    VirtualNeuronSetReference,
)
from obi_one.scientific.unions_and_references.neuronal_manipulations import (
    CircuitNeuronalManipulationReference,
    CircuitNeuronalManipulationUnion,
)
from obi_one.scientific.unions_and_references.recordings import (
    CircuitRecordingUnion,
    RecordingReference,
)
from obi_one.scientific.unions_and_references.stimuli import (
    CircuitStimulusUnion,
    StimulusReference,
)
from obi_one.scientific.unions_and_references.timestamps import TimestampsReference

L = logging.getLogger(__name__)


class CircuitSimulationScanConfig(NeuronSimulationScanConfig):
    """CircuitSimulationScanConfig."""

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.UI_ENABLED: True,
        SchemaKey.GROUP_ORDER: [
            BlockGroup.SETUP_BLOCK_GROUP,
            BlockGroup.TARGETING_BLOCK_GROUP,
            BlockGroup.STIMULI_RECORDINGS_BLOCK_GROUP,
            BlockGroup.DISTRIBUTIONS_BLOCK_GROUP,
            BlockGroup.CIRCUIT_MANIPULATIONS_GROUP,
            BlockGroup.EVENTS_GROUP,
        ],
        SchemaKey.DEFAULT_BLOCK_REFERENCE_LABELS: {
            BiophysicalNeuronSetReference.__name__: (
                NeuronSimulationScanConfig.default_node_set_name
            ),
            VirtualNeuronSetReference.__name__: (
                NeuronSimulationScanConfig.default_virtual_node_set_name,
            ),
            PointNeuronSetReference.__name__: (
                NeuronSimulationScanConfig.default_point_node_set_name,
            ),
            TimestampsReference.__name__: DEFAULT_TIMESTAMPS_NAME,
            AllDistributionsReference.__name__: DEFAULT_DISTRIBUTION_NAME,
            MorphologyLocationsReference.__name__: DEFAULT_MORPHOLOGY_LOCATIONS_NAME,
        },
        SchemaKey.PROPERTY_ENDPOINTS: {
            MappedPropertiesGroup.CIRCUIT: "/mapped-circuit-properties/{circuit_id}",
            MappedPropertiesGroup.MORPHOLOGY: ("/mapped-morphology-properties/{circuit_id}"),
            MappedPropertiesGroup.NEURONAL_MANIPULATION: (
                "/circuit-neuronal-manipulation-properties-by-neuron-set"
            ),
        },
    }

    class Initialize(NeuronSimulationScanConfig.Initialize):
        circuit: CircuitDiscriminator | list[CircuitDiscriminator] = Field(
            title="Circuit",
            description="Circuit to simulate.",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.MODEL_IDENTIFIER,
                SchemaKey.PARAMETER_ORDER_PRIORITY: 100,
            },
        )
        node_set: NON_VIRTUAL_NEURON_SETS_REFERENCE_UNION | None = Field(  # ty:ignore[no-matching-overload]
            default=None,
            title="Neuron set",
            description="Neuron set to simulate.",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
                SchemaKey.REFERENCE_TYPES: NON_VIRTUAL_NEURON_SETS_REFERENCE_TYPES,
                SchemaKey.PARAMETER_ORDER_PRIORITY: 99,
            },
        )
        simulator: Literal["NEURON", "CORENEURON"] = Field(
            default="NEURON",
            title="Simulator",
            description=(
                "Simulator to run the simulation with. LFP recordings need CoreNEURON, and "
                "electric field stimuli need NEURON."
            ),
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.STRING_SELECTION_ENHANCED,
                SchemaKey.TITLE_BY_KEY: {"NEURON": "NEURON", "CORENEURON": "CoreNEURON"},
                SchemaKey.DESCRIPTION_BY_KEY: {
                    "NEURON": "Supports electric field stimuli, but not LFP recordings.",
                    "CORENEURON": (
                        "Required for LFP recordings, but cannot apply electric field stimuli."
                    ),
                },
            },
        )

    initialize: Initialize = Field(
        title="Initialization",
        description="Parameters for initializing the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.SETUP_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    synaptic_manipulations: dict[str, SynapticManipulationsUnion] = Field(
        title="Synaptic manipulations",
        default_factory=dict,
        description="Synaptic manipulations for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [SynapticManipulationsReference.__name__],
            SchemaKey.SINGULAR_NAME: "Synaptic Manipulation",
            SchemaKey.GROUP: BlockGroup.CIRCUIT_MANIPULATIONS_GROUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    neuronal_manipulations: dict[str, CircuitNeuronalManipulationUnion] = Field(
        default_factory=dict,
        title="Neuronal manipulations",
        description="Neuronal manipulations for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [CircuitNeuronalManipulationReference.__name__],
            SchemaKey.SINGULAR_NAME: "Neuronal Manipulation",
            SchemaKey.GROUP: BlockGroup.CIRCUIT_MANIPULATIONS_GROUP,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    stimuli: dict[str, CircuitStimulusUnion] = Field(
        default_factory=dict,
        title="Stimuli",
        description="Stimuli for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [StimulusReference.__name__],
            SchemaKey.SINGULAR_NAME: "Stimulus",
            SchemaKey.GROUP: BlockGroup.STIMULI_RECORDINGS_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    recordings: dict[str, CircuitRecordingUnion] = Field(
        default_factory=dict,
        description="Recordings for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [RecordingReference.__name__],
            SchemaKey.SINGULAR_NAME: "Recording",
            SchemaKey.GROUP: BlockGroup.STIMULI_RECORDINGS_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    distributions: dict[str, AllDistributionsUnion] = Field(
        default_factory=dict,
        title="Distributions",
        description="Distributions used by stimuli (e.g. inter-spike interval distributions).",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SINGULAR_NAME: "Distribution",
            SchemaKey.GROUP: BlockGroup.DISTRIBUTIONS_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    neuron_sets: dict[str, NEURONSimulationNeuronSetUnion] = Field(  # ty:ignore[no-matching-overload]
        title="Neuron sets",
        default_factory=dict,
        description="Neuron sets for the simulation.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: ALL_NEURON_SETS_REFERENCE_TYPES,
            SchemaKey.SINGULAR_NAME: "Neuron Set",
            SchemaKey.GROUP: BlockGroup.TARGETING_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    # Narrowed to exclude explicit locations: a section id and offset name a different branch on
    # every morphology, so hand-picked points are only meaningful for a single neuron.
    morphology_locations: dict[str, CircuitMorphologyLocationUnion] = Field(
        default_factory=dict,
        title="Morphology locations",
        description=(
            "Reusable rules for selecting precise locations on neuronal morphologies. "
            "Stimuli can reference these locations to target compartments instead of whole cells."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: [MorphologyLocationsReference.__name__],
            SchemaKey.SINGULAR_NAME: "Morphology Location",
            SchemaKey.GROUP: BlockGroup.TARGETING_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    def base_sonata_config(self, sonata_config: dict | None = None) -> dict:
        """Returns the base SONATA configuration for the simulation campaign."""
        sonata_config = super().base_sonata_config(sonata_config)
        sonata_config["target_simulator"] = self.initialize.simulator

        sonata_config["conditions"]["extracellular_calcium"] = (
            self.initialize.extracellular_calcium_concentration
        )

        sonata_config["conditions"]["mechanisms"] = {
            "ProbAMPANMDA_EMS": {"init_depleted": True, "minis_single_vesicle": True},
            "ProbGABAAB_EMS": {"init_depleted": True, "minis_single_vesicle": True},
        }

        return sonata_config

    @override
    def validate_sonata_config(self, sonata_config: dict, circuit: Circuit | None) -> None:
        """Refuse stimuli that rely on cell calibrations on cells with gap junction corrections.

        Such stimuli scale with each cell's holding current, threshold current or input
        conductance, all calibrated without gap junctions, and the gap junction corrections were
        calibrated without such inputs. A stimulus targeting morphology locations reaches every
        cell of the default population.
        """
        super().validate_sonata_config(sonata_config, circuit)
        if circuit is None:
            return
        corrected = cells_with_gap_junction_corrections(circuit)
        if not corrected:
            return

        refused = {}
        for name, stimulus in self.stimuli.items():
            if not (
                isinstance(stimulus, ContinuousStimulusWithoutTimestamps)
                and stimulus.uses_cell_calibration
            ):
                continue
            neuron_set = stimulus.neuron_set
            if neuron_set is None:
                msg = f"Stimulus '{name}' has no target, but generation sets one before this check."
                raise OBIONEError(msg)
            if isinstance(neuron_set, MorphologyLocationsReference):
                population = circuit.default_population_name
                targets = {population: range(circuit.sonata_circuit.nodes[population].size)}
            else:
                targets = neuron_set.block.get_neuron_ids(circuit)
            count = sum(len(corrected.get(pop, set()) & set(ids)) for pop, ids in targets.items())
            if count:
                refused[name] = count
        if refused:
            msg = (
                f"Stimuli {refused} (name: number of cells) target cells with gap junction "
                "corrections (gj_g_pas, gj_holding_current). These stimuli depend on each cell's "
                "holding current, threshold current or input conductance, calibrated without gap "
                "junctions, and the corrections were calibrated without them. Using them on these "
                "cells requires recalibrating the gap junction corrections."
            )
            raise ConfigValidationError(msg)


class CircuitSimulationSingleConfig(CircuitSimulationScanConfig, SimulationSingleConfigMixin):
    """Only allows single values."""
