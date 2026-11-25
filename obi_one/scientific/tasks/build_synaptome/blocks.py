"""Blocks for ME-model synapse placement."""

from enum import StrEnum
from typing import Annotated, ClassVar

from pydantic import Discriminator, Field

from obi_one.core.block import Block
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.scientific.unions_and_references.morphology_locations import (
    MorphologyLocationsReference,
)
from obi_one.scientific.unions_and_references.synaptic_models import (
    SynapticModelReference,
)


class BlockGroup(StrEnum):
    """Block groups for the Build Synaptome form."""

    INFO = "Info"
    POSTSYNAPTIC_NEURON = "Postsynaptic neuron"
    SYNAPSE_PLACEMENT = "Synapse placement"
    SYNAPTIC_PHYSIOLOGY = "Synaptic physiology"
    SYNAPTOME_ASSEMBLY = "Synaptome assembly"


class SynapticModelPlacer(Block):
    """Assign a synaptic model to a set of morphology locations.

    One synapse is placed at each location, with the model's physiology. A block and a
    model can be reused by several groups.
    """

    title: ClassVar[str] = "Synapse group"

    placement_strategy: MorphologyLocationsReference = Field(
        title="Morphology locations",
        description=(
            "Morphology locations block that decides where this group's synapses go. One "
            "synapse is placed at each location, so the number of synapses equals the block's "
            "number of locations (or its number of explicit points). Locations on the soma are "
            "not supported. Each location group becomes one presynaptic neuron. Grouped blocks "
            "(for example Random grouped morphology locations) use their number of groups for "
            "this. All other blocks give a single presynaptic neuron."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [MorphologyLocationsReference.__name__],
        },
    )
    synaptic_model: SynapticModelReference = Field(
        title="Synaptic model",
        description=(
            "Synaptic model that sets the physiology of every synapse in this group (for "
            "example conductance, delay and short-term plasticity). Defined in the Synaptic "
            "models block."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [SynapticModelReference.__name__],
        },
    )


SynapticModelPlacerUnion = Annotated[
    SynapticModelPlacer,
    Discriminator("type"),
]
