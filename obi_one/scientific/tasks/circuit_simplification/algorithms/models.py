import sys
from typing import Annotated, Any, ClassVar, Literal

from pydantic import BeforeValidator, ConfigDict, Discriminator, Field

from obi_one.core.schema import SchemaKey, UIElement
from obi_one.scientific.tasks.circuit_simplification.algorithms.base import SimplificationAlgorithm
from obi_one.scientific.tasks.circuit_simplification.algorithms.metadata import (
    ALGORITHM_EXPORT_DESCRIPTIONS,
    ALGORITHM_EXPORT_TITLES,
)

# sonata_simplify fits 1-4 poles; 1 and 2 map to dedicated ProbFilt mods, 3-4 use the
# zero-padded ProbFilt5 mods. Only 1 is offered until simulators load synapse models shipped
# with the circuit (openbraininstitute/prod-circuit-simulation#279).
MAX_FILTER_POLES = 1


def _check_filter_poles(value: Any) -> Any:
    """Refuse more poles than offered with a message for configs stored before the limit."""
    if isinstance(value, int) and value > MAX_FILTER_POLES:
        msg = (
            f"filter_poles={value} is not offered any more: only {MAX_FILTER_POLES} until"
            " simulators load synapse models shipped with the circuit"
            " (openbraininstitute/prod-circuit-simulation#279). Set filter_poles to 1."
        )
        raise ValueError(msg)
    return value


FilterPoles = Annotated[int, Field(ge=1, le=MAX_FILTER_POLES), BeforeValidator(_check_filter_poles)]


class FilterAlgorithm(SimplificationAlgorithm):
    """Algorithm that computes Rössert synaptic correction filters on the detailed cells."""

    filter_poles: FilterPoles | list[FilterPoles] = Field(
        default=1,
        title="Filter poles",
        description=(
            "Number of exponential poles of the Rössert synaptic correction filter fit."
            " Only 1 for now."
        ),
        json_schema_extra={SchemaKey.UI_ELEMENT: UIElement.INT_PARAMETER_SWEEP},
    )
    filter_method: Literal["timedomain", "impedance"] = Field(
        default="timedomain",
        title="Filter method",
        description=(
            "How dendritic filters are computed: 'timedomain' runs NEURON simulations of"
            " the detailed cell; 'impedance' uses a much faster passive frequency-domain"
            " approximation."
        ),
        json_schema_extra={SchemaKey.UI_ELEMENT: UIElement.STRING_SELECTION},
    )
    strict_filters: bool = Field(
        default=True,
        title="Strict filters",
        description=(
            "Fail the task when filter computation errors instead of silently using"
            " pass-through filters (no dendritic correction)."
        ),
        json_schema_extra={SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT},
    )

    def pipeline_kwargs(self) -> dict[str, Any]:
        """Filter settings forwarded to ``SimplificationPipeline``."""
        return {
            "filter_poles": self.filter_poles,
            "filter_method": self.filter_method,
            "strict_filters": self.strict_filters,
        }


class SingleCompartmentAlgorithm(FilterAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["single_compartment"]
    algorithm_name: ClassVar[str] = "single_compartment"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["single_compartment"]}
    )


class RossertDetailedAlgorithm(FilterAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["rossert_detailed"]
    algorithm_name: ClassVar[str] = "rossert_detailed"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["rossert_detailed"]}
    )


class RossertGifAlgorithm(FilterAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["rossert_gif"]
    algorithm_name: ClassVar[str] = "rossert_gif"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["rossert_gif"]}
    )

    failure_policy: Literal["error", "etype_fallback", "report_only"] = Field(
        default="error",
        title="Fit failure policy",
        description=(
            "What happens when a cell's GIF fit fails the quality thresholds: 'error' fails"
            " the task; 'etype_fallback' gives the cell the median parameters of the fitted"
            " cells of its e-type (and fails the task if there are none); 'report_only' keeps"
            " the failed fit and flags it. gif_fit_report.json records every cell's fit."
        ),
        json_schema_extra={SchemaKey.UI_ELEMENT: UIElement.STRING_SELECTION},
    )

    def recipe_params(self) -> dict[str, Any]:
        """The fit failure policy, a parameter of sonata-simplify's rossert_gif recipe target."""
        return {"failure_policy": self.failure_policy}


class LifNestAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["lif_nest"]
    algorithm_name: ClassVar[str] = "lif_nest"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["lif_nest"]}
    )


class AdexNestAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["adex_nest"]
    algorithm_name: ClassVar[str] = "adex_nest"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["adex_nest"]}
    )


class AdexBrian2Algorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["adex_brian2"]
    algorithm_name: ClassVar[str] = "adex_brian2"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["adex_brian2"]}
    )


class IzhikevichNestAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["izhikevich_nest"]
    algorithm_name: ClassVar[str] = "izhikevich_nest"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["izhikevich_nest"]}
    )


class GlifNestAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["glif_nest"]
    algorithm_name: ClassVar[str] = "glif_nest"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["glif_nest"]}
    )


class GifNestAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["gif_nest"]
    algorithm_name: ClassVar[str] = "gif_nest"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["gif_nest"]}
    )


class NeuronReduceAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["neuron_reduce"]
    algorithm_name: ClassVar[str] = "neuron_reduce"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["neuron_reduce"]}
    )


class NeatReductionAlgorithm(SimplificationAlgorithm):
    title: ClassVar[str] = ALGORITHM_EXPORT_TITLES["neat_reduction"]
    algorithm_name: ClassVar[str] = "neat_reduction"
    model_config = ConfigDict(
        json_schema_extra={"description": ALGORITHM_EXPORT_DESCRIPTIONS["neat_reduction"]}
    )

    def pipeline_kwargs(self) -> dict[str, Any]:  # ruff: ignore[no-self-use]
        """Run the NEAT subprocess with the task's interpreter (default is ``python3``)."""
        return {"neat_config": {"python_executable": sys.executable}}


SIMPLIFICATION_ALGORITHM_BLOCKS = (
    SingleCompartmentAlgorithm
    | LifNestAlgorithm
    | AdexNestAlgorithm
    | AdexBrian2Algorithm
    | IzhikevichNestAlgorithm
    | GlifNestAlgorithm
    | GifNestAlgorithm
    | NeuronReduceAlgorithm
    | NeatReductionAlgorithm
    | RossertDetailedAlgorithm
    | RossertGifAlgorithm
)

SimplificationAlgorithmUnion = Annotated[
    SIMPLIFICATION_ALGORITHM_BLOCKS,
    Discriminator("type"),
]

ALGORITHM_BLOCK_CLASSES: dict[str, type[SimplificationAlgorithm]] = {
    cls.algorithm_name: cls
    for cls in (
        SingleCompartmentAlgorithm,
        LifNestAlgorithm,
        AdexNestAlgorithm,
        AdexBrian2Algorithm,
        IzhikevichNestAlgorithm,
        GlifNestAlgorithm,
        GifNestAlgorithm,
        NeuronReduceAlgorithm,
        NeatReductionAlgorithm,
        RossertDetailedAlgorithm,
        RossertGifAlgorithm,
    )
}


def default_simplification_algorithm() -> SingleCompartmentAlgorithm:
    """Return the default algorithm selection for a new simplification config."""
    return SingleCompartmentAlgorithm()
