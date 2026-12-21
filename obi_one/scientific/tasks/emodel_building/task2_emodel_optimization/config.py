"""ScanConfig and SingleConfig for the 02_emodel_optimization stage."""

from collections.abc import Mapping
from enum import StrEnum
from typing import ClassVar, Literal

from bluepyemodel.preprocessing import TASK2_CONFIG_CONTRACT_VERSION
from bluepyemodel.preprocessing.distributions import resolve_distance_dependent_distribution
from entitysdk import Client
from entitysdk.types import TaskActivityType, TaskConfigType
from pydantic import Field, model_validator

from obi_one.core.exception import ConfigValidationError
from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.single import SingleConfigMixin
from obi_one.scientific.library.info_scan_config.config import (
    BlockGroup as InfoBlockGroup,
    InfoScanConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.blocks import (
    AXON_REPLACEMENT_SPEC_URL,
    CellMorphologyInput,
    DistanceDependentDistributionUnion,
    EModelOptimisationParameters,
    MorphologySettings,
    OptimizationInitialize,
    OptimizationParams,
    OptimizationSettings,
    ParametersSelection,
    TargetEFeaturesInput,
    check_distance_function,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.utils import (
    bpem_distribution_name,
    to_bpem_custom_distributions,
    to_bpem_distributions,
)


class BlockGroup(StrEnum):
    """Block groups for the optimisation stage, matching the Figma left navigation.

    Figma renders ``SETUP`` (Info, Initialization), ``INPUTS`` (Extraction TaskResult,
    Morphology, Mechanisms), and ``SETTINGS`` (the single "Optimisation settings" tab,
    which also holds morphology/axon settings and optimisation parameters).
    """

    SETUP = "Setup"
    INPUTS = "Inputs"
    SETTINGS = "Settings"


def _used_distribution_names(
    selection: ParametersSelection,
    distributions: Mapping[str, DistanceDependentDistributionUnion],
) -> set[str]:
    """Collect the names of distributions referenced by parameters, as the resolver sees them.

    Parameters reference a distribution by its ``distance_dependent_distributions`` key, which
    is also the resolver name for every distribution except runtime-name standards (``step``);
    those are translated to their canonical name via :func:`bpem_distribution_name`. References
    that are not keys (e.g. a bare ``uniform``) pass through unchanged.
    """

    def resolver_name(reference: str) -> str:
        distribution = distributions.get(reference)
        if distribution is None:
            return reference
        return bpem_distribution_name(reference, distribution)

    used_distributions = {"uniform"}
    used_distributions.update(
        resolver_name(parameter.distribution)
        for selections in selection.mechanism_regions.values()
        for assignment in selections
        for parameter in assignment.parameters.values()
    )
    used_distributions.update(
        resolver_name(parameter.distribution)
        for parameters in selection.base_parameters.values()
        for parameter in parameters.values()
    )
    return used_distributions


def _validate_section_list_availability(
    morphology_settings: MorphologySettings,
    selection: ParametersSelection,
) -> None:
    """Reject section-list rows stale for the selected axon modifier."""
    choices = {choice.name: choice for choice in morphology_settings.section_list_choices()}
    for field_name, regions in (
        ("base_parameters", selection.base_parameters),
        ("mechanism_regions", selection.mechanism_regions),
    ):
        for location in regions:
            choice = choices[location]
            if choice.available:
                continue
            msg = (
                f"emodel_optimisation_parameters.{field_name}.{location}: section list "
                f"is unavailable for morphology_settings.axon_modifier="
                f"'{morphology_settings.axon_modifier.value}': {choice.disabled_reason}"
            )
            raise ValueError(msg)


def _validate_used_distributions(
    selection: ParametersSelection,
    distributions: Mapping[str, DistanceDependentDistributionUnion],
) -> None:
    bpem_custom_distributions = to_bpem_custom_distributions(distributions)
    used_distributions = _used_distribution_names(selection, distributions)
    resolved = {
        name: resolve_distance_dependent_distribution(name, bpem_custom_distributions)
        for name in used_distributions
    }
    missing_distributions = {
        name for name, distribution in resolved.items() if distribution is None
    }
    if missing_distributions:
        msg = f"Parameters reference undeclared distributions: {sorted(missing_distributions)}."
        raise ValueError(msg)


class EModelOptimizationScanConfig(InfoScanConfig):
    """ScanConfig for the e-model optimisation step.

    Registered TaskConfigs from this class are normally executed by a remote
    launch-system worker: the worker stages entity assets, compiles this config
    into the versioned params/recipe artifacts, runs the optimisation in NEURON, and
    registers the result. See ``EModelOptimizationTask.execute()`` for the
    optional local diagnostic path.
    """

    single_coord_class_name: ClassVar[str] = "EModelOptimizationSingleConfig"
    name: ClassVar[str] = "EModel Optimization"
    description: ClassVar[str] = (
        "Find ion channel densities that make the neuron model reproduce the "
        "extracted e-features, then analyse and save the resulting e-model."
    )

    json_schema_extra_additions: ClassVar[dict] = {
        SchemaKey.UI_ENABLED: True,
        # InfoBlockGroup.SETUP_BLOCK_GROUP and BlockGroup.SETUP share the value "Setup" by
        # design, so `info` and `initialize` render under one Figma "Setup" section.
        SchemaKey.GROUP_ORDER: [
            InfoBlockGroup.SETUP_BLOCK_GROUP,
            BlockGroup.INPUTS,
            BlockGroup.SETTINGS,
        ],
    }

    _campaign_task_config_type: ClassVar[TaskConfigType] = (
        TaskConfigType.emodel_optimization__campaign
    )
    _campaign_generation_task_activity_type: ClassVar[TaskActivityType] = (
        TaskActivityType.emodel_optimization__config_generation
    )

    @property
    def parameters_selection(self) -> ParametersSelection:
        """Canonical selection used by existing runtime code."""
        return self.emodel_optimisation_parameters.to_parameters_selection(
            self.distance_dependent_distributions,
        )

    def input_entities(self, db_client: Client) -> list:
        entities: list = [
            self.target_efeatures.task_result.entity(db_client=db_client),
            self.morphology.cell_morphology.entity(db_client=db_client),
        ]
        entities.extend(
            reference.entity(db_client=db_client)
            for reference in self.parameters_selection.ion_channel_model_references
        )
        return entities

    def check_runnable(self) -> None:
        """Refuse a distance function that the exported HOC model could not evaluate.

        Checked when a campaign is created and not when a config is read, so e-models optimised
        with such a function can still be validated.
        """
        for name, distribution in self.distance_dependent_distributions.items():
            if distribution.function is None:
                continue
            check = check_distance_function(
                distribution.function, distribution.declared_parameter_names
            )
            if not check.valid:
                msg = f"Distance-dependent distribution '{name}': {check.error}"
                raise ConfigValidationError(msg)

    @model_validator(mode="after")
    def validate_params_source(self) -> "EModelOptimizationScanConfig":
        """Ensure ion channel models are provided for the dynamic params builder."""
        if len(self.parameters_selection.ion_channel_models) == 0:
            msg = (
                "ion_channel_models must be set: the dynamic builder needs ion"
                " channel models to build the params file."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def validate_optimization_settings(self) -> "EModelOptimizationScanConfig":
        """Reject algorithm-specific optimizer fields for another algorithm."""
        self.optimization_params.validate_for_optimiser(self.optimization_settings.optimiser)
        return self

    @model_validator(mode="after")
    def validate_parameter_selection(self) -> "EModelOptimizationScanConfig":
        """Validate section-list and distribution references across sibling blocks."""
        to_bpem_distributions(self.distance_dependent_distributions)
        _validate_section_list_availability(
            self.morphology_settings,
            self.parameters_selection,
        )
        _validate_used_distributions(
            self.parameters_selection,
            self.distance_dependent_distributions,
        )
        return self

    contract_version: Literal["task2-config-v2"] = Field(
        default=TASK2_CONFIG_CONTRACT_VERSION,
        frozen=True,
        title="Task 2 configuration contract version",
        description="Compatibility version consumed by the launch-system optimization runner.",
        json_schema_extra={SchemaKey.UI_HIDDEN: True},
    )

    # --- Setup ---

    initialize: OptimizationInitialize = Field(
        title="Initialize",
        description="Name and e-type of the e-model being built.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: InfoBlockGroup.SETUP_BLOCK_GROUP,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    # --- Inputs ---

    target_efeatures: TargetEFeaturesInput = Field(
        title="Target e-features",
        description="E-feature extraction result used as the optimisation target.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.INPUTS,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    morphology: CellMorphologyInput = Field(
        title="Cell morphology",
        description="Cell morphology the e-model is optimised on.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.INPUTS,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    emodel_optimisation_parameters: EModelOptimisationParameters = Field(
        title="Mechanisms",
        description=(
            "Select mechanisms, assign them to section lists, and configure optimization "
            "parameters. Distance-dependent distribution declarations remain a top-level "
            "sibling and are displayed as step 3 of the Mechanisms workflow."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.EMODEL_OPTIMISATION_PARAMETERS,
            SchemaKey.GROUP: BlockGroup.INPUTS,
            SchemaKey.GROUP_ORDER: 2,
        },
    )

    distance_dependent_distributions: dict[str, DistanceDependentDistributionUnion] = Field(
        default={},
        title="Distance-dependent distributions",
        description=(
            "Distance-dependent parameter transformations: standard ones (uniform, exp, "
            "step, ...) or custom formulas. Parameters reference standard distributions by "
            "their fixed name, which works even if they are not added here, and custom "
            "distributions by their key."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_DICTIONARY,
            SchemaKey.GROUP: BlockGroup.INPUTS,
            SchemaKey.GROUP_ORDER: 3,
            SchemaKey.SINGULAR_NAME: "Distance-dependent distribution",
        },
    )

    # --- Settings ---

    morphology_settings: MorphologySettings = Field(
        default_factory=MorphologySettings,
        title="Morphology settings",
        description=(
            "Axon replacement and morphology section-list behavior. See "
            f"[axon replacement in the SONATA hoc e-model spec]({AXON_REPLACEMENT_SPEC_URL})."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.SETTINGS,
            SchemaKey.GROUP_ORDER: 0,
        },
    )

    optimization_settings: OptimizationSettings = Field(
        default_factory=OptimizationSettings,
        title="Optimization settings",
        description=("Settings controlling the optimisation run, the analysis, and the export."),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.SETTINGS,
            SchemaKey.GROUP_ORDER: 1,
        },
    )

    optimization_params: OptimizationParams = Field(
        default_factory=OptimizationParams,
        title="Optimisation parameters",
        description=(
            "Settings specific to the chosen algorithm (CMA sigma, IBEA probabilities, ...). "
            "Offspring size is set in the optimization settings."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.BLOCK_SINGLE,
            SchemaKey.GROUP: BlockGroup.SETTINGS,
            SchemaKey.GROUP_ORDER: 2,
        },
    )

    @property
    def campaign_name(self) -> str:
        return self.info.campaign_name

    @property
    def campaign_description(self) -> str:
        return self.info.campaign_description


class EModelOptimizationSingleConfig(EModelOptimizationScanConfig, SingleConfigMixin):
    """Single-coordinate variant of :class:`EModelOptimizationScanConfig`."""
