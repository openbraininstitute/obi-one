"""Scan and single-config classes for circuit simplification."""

from enum import StrEnum
from typing import ClassVar, Self

from entitysdk import Client, models
from pydantic import Field, model_validator

from obi_one.core.block import Block
from obi_one.core.exception import ConfigValidationError
from obi_one.core.info import Info
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.single import SingleConfigMixin
from obi_one.scientific.blocks.neuron_sets.constants import (
    NEURON_SET_ADD_NEW_DESCRIPTION,
    NEURON_SET_ADD_NEW_TITLE,
)
from obi_one.scientific.blocks.neuron_sets.specific import AllBiophysicalNeurons
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.circuit_constants import TYPES_OF_BIOPHYS_NODES
from obi_one.scientific.library.entity_property_types import MappedPropertiesGroup
from obi_one.scientific.library.info_scan_config.config import InfoScanConfig
from obi_one.scientific.tasks.circuit_simplification.algorithms.metadata import (
    SIMPLIFIED_MODEL_ETYPES,
    algorithm_needs_simplified_models,
    algorithm_supports_node_selection,
)
from obi_one.scientific.tasks.circuit_simplification.algorithms.models import (
    SimplificationAlgorithmUnion,
    default_simplification_algorithm,
)
from obi_one.scientific.tasks.generate_simulations.config.neuron.neuron_circuit import (
    CircuitDiscriminator,
)
from obi_one.scientific.unions_and_references.neuron_sets import (
    ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_TYPES,
    ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_UNION,
    AtomicBiophysicalNeuronSetUnion,
    BiophysicalNeuronSetReference,
)

# How a neuron without an e-type is named in the error message
NO_ETYPE = "(no e-type)"


class BlockGroup(StrEnum):
    """Block groups for the simplification form."""

    SETUP = "Setup"
    CIRCUIT_COMPONENTS = "Circuit components"
    SIMPLIFICATION = "Simplification"


class CircuitSimplificationScanConfig(InfoScanConfig):
    """ScanConfig for simplifying SONATA circuits.

    Transforms detailed biophysical circuits into simplified representations
    while preserving network connectivity. One target model is selected per campaign and
    produces one simplified output circuit.
    """

    name: ClassVar[str] = "Circuit Simplification"
    description: ClassVar[str] = (
        "Simplifies a SONATA circuit by reducing biophysical complexity while preserving"
        " network connectivity. Supports one target model per campaign (single-compartment,"
        " LIF, AdEx, Izhikevich, GLIF, GIF, Neuron_Reduce, NEAT, and the two Rössert models:"
        " detailed cells with soma-corrected synapses, and fitted GIF point neurons)."
        " Point-neuron models are exported to NEST (or Brian2 for AdEx); single-compartment,"
        " Neuron_Reduce, NEAT and the Rössert models produce NEURON circuits."
    )

    default_target_neuron_set_name: ClassVar[str] = "Default: All Biophysical Neurons"
    default_neuron_set_type: ClassVar[type[AllBiophysicalNeurons]] = AllBiophysicalNeurons

    @property
    def default_neuron_set_reference(self) -> BiophysicalNeuronSetReference:
        """The default neuron set reference (all biophysical neurons)."""
        ref = BiophysicalNeuronSetReference(
            block_dict_name="neuron_sets", block_name=self.default_target_neuron_set_name
        )
        ref.block = self.default_neuron_set_type()
        ref.block.set_block_name(self.default_target_neuron_set_name)
        return ref

    @property
    def target_neuron_set_reference(self) -> ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_UNION:
        """The target neuron set, or all biophysical neurons without one."""
        if self.initialize.target_neuron_set is not None:
            return self.initialize.target_neuron_set
        return self.default_neuron_set_reference

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.UI_ENABLED: True,
        SchemaKey.GROUP_ORDER: [
            BlockGroup.SETUP,
            BlockGroup.CIRCUIT_COMPONENTS,
            BlockGroup.SIMPLIFICATION,
        ],
        SchemaKey.PROPERTY_ENDPOINTS: {
            MappedPropertiesGroup.CIRCUIT: "/mapped-circuit-properties/{circuit_id}",
        },
        SchemaKey.DEFAULT_BLOCK_REFERENCE_LABELS: {
            BiophysicalNeuronSetReference.__name__: default_target_neuron_set_name,
        },
    }

    @model_validator(mode="after")
    def check_neuron_set_supported(self) -> Self:
        """A target neuron set is only accepted when the selected algorithm supports it."""
        if self.initialize.target_neuron_set is None:
            return self
        if not algorithm_supports_node_selection(self.algorithm.algorithm_name):
            msg = (
                "A target neuron set is only supported by algorithms that allow partial"
                f" simplification; not supported by: {self.algorithm.algorithm_name}."
                " Remove the target neuron set to simplify all biophysical neurons."
            )
            raise ValueError(msg)
        return self

    def validate_circuit(
        self, circuit: Circuit, neuron_ids: dict[str, list[int]] | None = None
    ) -> None:
        """Check the algorithm has a simplified model for the e-type of every target neuron.

        Called on the circuit staged for the cost estimate, which every launch runs first, so a
        circuit the job would fail on is refused before anything is launched or charged.
        ``neuron_ids`` are the target neurons per population, if already resolved.

        Checks what sonata-simplify's preflight checks: the target neurons (all biophysical
        neurons by default) of the ``biophysical`` populations, as it simplifies only those, and
        refuses a neuron without an e-type, including an enumerated e-type index of -1.
        """
        algorithm_name = self.algorithm.algorithm_name
        if not algorithm_needs_simplified_models(algorithm_name):
            return
        if neuron_ids is None:
            neuron_ids = self.target_neuron_set_reference.block.get_neuron_ids(circuit=circuit)
        etypes: set[str] = set()
        nodes = circuit.sonata_circuit.nodes
        for population_name, ids in neuron_ids.items():
            population = nodes[population_name]
            if len(ids) == 0 or population.type not in TYPES_OF_BIOPHYS_NODES:
                continue
            if "etype" in population.property_names:
                values = population.get(ids, properties="etype").astype(object)
                etypes |= set(values.fillna(NO_ETYPE).unique())
            else:
                etypes.add(NO_ETYPE)
        unsupported = sorted(etypes - SIMPLIFIED_MODEL_ETYPES)
        if not unsupported:
            return
        msg = (
            f"The target neuron set has neurons of e-types that the {algorithm_name} algorithm"
            f" has no simplified model for: {', '.join(unsupported)}. It has simplified models"
            f" only for {', '.join(sorted(SIMPLIFIED_MODEL_ETYPES))}. Choose a target neuron set"
            " without them, or Neuron_Reduce (neuron_reduce) or NEAT (neat_reduction): they"
            " simplify any neuron with a morphology and an e-model."
        )
        raise ConfigValidationError(msg)

    def input_entities(self, db_client: Client) -> list[models.Entity]:
        input_entities = []
        if isinstance(self.initialize.circuit, CircuitFromID):
            input_entities.extend([self.initialize.circuit.entity(db_client=db_client)])
        elif isinstance(self.initialize.circuit, list):
            for circuit in self.initialize.circuit:
                if isinstance(circuit, CircuitFromID):
                    input_entities.extend([circuit.entity(db_client=db_client)])
        return input_entities

    class Initialize(Block):
        circuit: CircuitDiscriminator | list[CircuitDiscriminator] = Field(
            title="Circuit",
            description="Input SONATA circuit to be simplified.",
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.MODEL_IDENTIFIER,
                SchemaKey.PARAMETER_ORDER_PRIORITY: 100,
            },
        )
        target_neuron_set: ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_UNION | None = Field(  # ty:ignore[no-matching-overload]
            default=None,
            title="Target neuron set",
            description=(
                "Neuron set to simplify (e.g. by e-type or m-type). If empty, all biophysical"
                " neurons are simplified. Only supported by the single-compartment and Rössert"
                " algorithms."
            ),
            json_schema_extra={
                SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
                SchemaKey.REFERENCE_TYPES: ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_TYPES,
                SchemaKey.PARAMETER_ORDER_PRIORITY: 99,
            },
        )

    algorithm: SimplificationAlgorithmUnion = Field(
        default_factory=default_simplification_algorithm,
        title="Algorithm",
        description=(
            "Target model for simplification. The selected model produces one simplified"
            " output circuit."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_UNION,
            SchemaKey.GROUP: BlockGroup.SIMPLIFICATION,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    info: Info = Field(
        title="Info",
        description="Information about the simplification campaign.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_INFO,
            SchemaKey.GROUP: BlockGroup.SETUP,
            SchemaKey.GROUP_ORDER: 0,
        },
    )
    initialize: Initialize = Field(
        title="Initialization",
        description="Input circuit to be simplified.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.SETUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )
    neuron_sets: dict[str, AtomicBiophysicalNeuronSetUnion] = Field(  # ty:ignore[no-matching-overload]
        default_factory=dict,
        title="Neuron sets",
        description="Neuron sets that can be selected as the target of the simplification.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.REFERENCE_TYPES: ATOMIC_BIOPHYSICAL_NEURON_SETS_REFERENCE_TYPES,
            SchemaKey.SINGULAR_NAME: "Neuron Set",
            SchemaKey.ADD_NEW_TITLE: NEURON_SET_ADD_NEW_TITLE,
            SchemaKey.ADD_NEW_DESCRIPTION: NEURON_SET_ADD_NEW_DESCRIPTION,
            SchemaKey.GROUP: BlockGroup.CIRCUIT_COMPONENTS,
            SchemaKey.GROUP_ORDER: 0,
        },
    )


class CircuitSimplificationSingleConfig(CircuitSimplificationScanConfig, SingleConfigMixin):
    """Single-coordinate configuration for circuit simplification.

    Enforces that all parameters are single values (no scan dimensions).
    """
