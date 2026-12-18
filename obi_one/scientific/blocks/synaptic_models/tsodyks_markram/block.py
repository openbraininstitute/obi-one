"""The Tsodyks-Markram synaptic model: its parameters, their domains, and sampling."""

import abc
import logging
from functools import partial
from typing import ClassVar

from pydantic import Field

from obi_one.core.schema import SchemaKey, UIElement
from obi_one.core.units import Units
from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.defaults import (
    DistributionDefault,
)
from obi_one.scientific.blocks.distributions.discrete import IntDiscreteDistribution
from obi_one.scientific.blocks.distributions.gamma import GammaDistribution
from obi_one.scientific.blocks.distributions.normal import NormalDistribution
from obi_one.scientific.blocks.synaptic_models.base import (
    SynapseModelFamily,
    SynapticModelBase,
)
from obi_one.scientific.blocks.synaptic_models.domains import (
    ParameterDomain,
)
from obi_one.scientific.unions_and_references.distributions import (
    AllDistributionsReference,
)
from obi_one.scientific.unions_and_references.reference_tags import ReferenceTag

L = logging.getLogger(__name__)


class TsodyksMarkramSynapticModel(SynapticModelBase, abc.ABC):
    """Tsodyks-Markram synaptic model with optional distribution references."""

    _synapse_model_family: ClassVar[SynapseModelFamily] = SynapseModelFamily.TSODYKS_MARKRAM

    # Tsodyks-Markram parameters (Use, Dep, Fac, ...) are only meaningful on "chemical"
    # SONATA edge populations; "Exp2Syn_synapse" and "point_process" populations use
    # mechanisms with entirely different parameter sets, and electrical populations have
    # no synaptic mechanism at all.
    _compatible_edge_population_types: ClassVar[tuple[str, ...]] = ("chemical",)

    u_hill_coefficient_distribution: AllDistributionsReference | None = Field(
        default=None,
        title="U Hill coefficient distribution",
        description=(
            "Distribution of the Hill coefficient for the steady-state utilization of synaptic "
            "efficacy (u)."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "u_hill_coefficient",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, minimum_inclusive=False, description="a positive finite value"
            )._asdict(),
        },
    )

    conductance_distribution: AllDistributionsReference | None = Field(
        default=None,
        title="Conductance (g_syn) distribution",
        description="Distribution of synaptic conductance (g_syn).",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "conductance",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, description="a non-negative finite value"
            )._asdict(),
        },
    )

    conductance_scale_factor_distribution: AllDistributionsReference | None = Field(
        default=None,
        title="Conductance scale factor distribution",
        description="Distribution of the conductance scale factor.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "conductance_scale_factor",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, description="a non-negative finite value"
            )._asdict(),
        },
    )

    facilitation_time: AllDistributionsReference | None = Field(
        default=None,
        title="Facilitation time distribution",
        description="Distribution of facilitation time in milliseconds.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "facilitation_time",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, minimum_inclusive=False, description="a positive time in milliseconds"
            )._asdict(),
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    depression_time: AllDistributionsReference | None = Field(
        default=None,
        title="Depression time distribution",
        description="Distribution of depression time in milliseconds.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "depression_time",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, minimum_inclusive=False, description="a positive time in milliseconds"
            )._asdict(),
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    n_rrp_vesicles_distribution: AllDistributionsReference | None = Field(
        default=None,
        title="Number of RRP vesicles distribution",
        description="Distribution of the number of readily releasable pool (RRP) vesicles.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "n_rrp_vesicles",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=1.0, integer=True, description="an integer value greater than or equal to 1"
            )._asdict(),
        },
    )

    decay_time: AllDistributionsReference | None = Field(
        default=None,
        title="Decay time distribution",
        description="Distribution of decay time in milliseconds.",
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "decay_time",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, minimum_inclusive=False, description="a positive time in milliseconds"
            )._asdict(),
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    u_syn: AllDistributionsReference | None = Field(
        default=None,
        title="U_syn distribution",
        description=(
            "Distribution of the utilization of synaptic efficacy (u_syn) for the first spike "
            "in a spike train."
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "u_syn",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, maximum=1.0, description="a finite value between 0 and 1"
            )._asdict(),
        },
    )

    delay_distribution: AllDistributionsReference | None = Field(
        default=None,
        title="Delay distribution",
        description=(
            "Distribution for the synaptic delay from the presynaptic spike in milliseconds. "
        ),
        json_schema_extra={
            SchemaKey.UI_ELEMENT: UIElement.REFERENCE,
            SchemaKey.REFERENCE_TYPES: [AllDistributionsReference.__name__],
            SchemaKey.SAMPLED_PARAMETER: "delay",
            SchemaKey.PARAMETER_DOMAIN: ParameterDomain(
                minimum=0.0, description="a non-negative time in milliseconds"
            )._asdict(),
            SchemaKey.UNITS: Units.MILLISECONDS,
        },
    )

    u_hill_coefficient_shared_within: bool = Field(
        default=False,
        title="U Hill Coefficient Shared Within",
        description="Whether the Hill coefficient for the steady-state utilization of synaptic"
        " efficacy (u) is shared within the synapses between the source and target"
        " neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    conductance_distribution_shared_within: bool = Field(
        default=False,
        title="Conductance (g_syn) Distribution Shared Within",
        description="Whether the synaptic conductance (g_syn) is shared within the synapses"
        " between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    conductance_scale_factor_distribution_shared_within: bool = Field(
        default=False,
        title="Conductance Scale Factor Distribution Shared Within",
        description="Whether the conductance scale factor distribution is shared within "
        "the synapses between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    facilitation_time_shared_within: bool = Field(
        default=False,
        title="Facilitation Time Distribution Shared Within",
        description="Whether the facilitation time is shared within the synapses"
        " between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    depression_time_shared_within: bool = Field(
        default=False,
        title="Depression Time Distribution Shared Within",
        description="Whether the depression time is shared within the synapses"
        " between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    n_rrp_vesicles_shared_within: bool = Field(
        default=False,
        title="Number of RRP Vesicles Distribution Shared Within",
        description="Whether the number of RRP vesicles is shared within the synapses"
        " between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    decay_time_shared_within: bool = Field(
        default=False,
        title="Decay Time Distribution Shared Within",
        description="Whether the decay time is shared within the synapses"
        " between the source and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    u_syn_shared_within: bool = Field(
        default=False,
        title="U_syn Distribution Shared Within",
        description="Whether the utilization of synaptic efficacy (u_syn) for the first spike "
        "in a spike train is shared within the synapses between the source "
        "and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    delay_shared_within: bool = Field(
        default=False,
        title="Delay Distribution Shared Within",
        description="Whether the synaptic delay is shared within the synapses between the source "
        "and target neuron sets.",
        json_schema_extra={
            SchemaKey.UI_HIDDEN: True,
            SchemaKey.UI_ELEMENT: UIElement.BOOLEAN_INPUT,
        },
    )

    @property
    def cov_mat(self) -> list:
        return []

    @property
    def cov_dict(self) -> dict:
        return {}


class ExcitatoryTsodyksMarkramSynapticModel(TsodyksMarkramSynapticModel):
    """Tsodyks-Markram model of short-term plasticity at excitatory chemical synapses.

    It models how presynaptic activity changes synaptic efficacy through utilization and
    recovery of a finite pool of synaptic resources, capturing facilitation and depression.

    Original model: Tsodyks & Markram (1997)
    https://doi.org/10.1073/pnas.94.2.719
    """

    title: ClassVar[str] = "Excitatory Tsodyks-Markram"

    # AMPA/NMDA glutamatergic mechanism used for excitatory Tsodyks-Markram synapses.
    _mod_file_names: ClassVar[tuple[str, ...]] = ("ProbAMPANMDA_EMS.mod",)

    # The distribution each parameter falls back to, and the tag naming it. Declared here
    # rather than shared with the inhibitory model because the two take different values.
    #
    # Values are the excitatory example distributions from connectome-manipulator's
    # WireConnectomeExample notebook, translated into these blocks. Gamma parameters are
    # moment-matched from the notebook's mean/std (scale = std**2 / mean, shape = mean / scale);
    # truncated normals map onto NormalDistribution's mean/std/min/max.
    # https://github.com/openbraininstitute/connectome-manipulator/blob/main/examples/wire_connectome/WireConnectomeExample.ipynb
    _field_descriptions: ClassVar[dict[str, str]] = {
        "conductance_scale_factor_distribution": (
            "Controls the NMDA component relative to AMPA. The value is the ratio of the "
            "NMDA to the AMPA synaptic weight."
        ),
    }
    _parameter_defaults: ClassVar[dict[ReferenceTag, tuple[str, DistributionDefault]]] = {
        ReferenceTag.EXCITATORY_U_HILL_COEFFICIENT_DISTRIBUTION: (
            "u_hill_coefficient_distribution",
            DistributionDefault(partial(FloatConstantDistribution, value=2.79)),
        ),
        ReferenceTag.EXCITATORY_CONDUCTANCE_DISTRIBUTION: (
            "conductance_distribution",
            # mean=1.0, std=0.5
            DistributionDefault(partial(GammaDistribution, shape=4.0, scale=0.25)),
        ),
        ReferenceTag.EXCITATORY_CONDUCTANCE_SCALE_FACTOR_DISTRIBUTION: (
            "conductance_scale_factor_distribution",
            DistributionDefault(partial(FloatConstantDistribution, value=0.7)),
        ),
        ReferenceTag.EXCITATORY_FACILITATION_TIME_DISTRIBUTION: (
            "facilitation_time",
            # mean=17.0, std=5.0
            DistributionDefault(partial(GammaDistribution, shape=11.56, scale=1.4706)),
        ),
        ReferenceTag.EXCITATORY_DEPRESSION_TIME_DISTRIBUTION: (
            "depression_time",
            # mean=670.0, std=15.0
            DistributionDefault(partial(GammaDistribution, shape=1995.1111, scale=0.3358)),
        ),
        ReferenceTag.EXCITATORY_N_RRP_VESICLES_DISTRIBUTION: (
            "n_rrp_vesicles_distribution",
            DistributionDefault(
                partial(
                    IntDiscreteDistribution,
                    values=(1, 2, 3, 4, 5),
                    probabilities=(0.3, 0.3, 0.2, 0.1, 0.1),
                )
            ),
        ),
        ReferenceTag.EXCITATORY_DECAY_TIME_DISTRIBUTION: (
            "decay_time",
            DistributionDefault(
                partial(NormalDistribution, min=1.7, max=1.9, mean=1.7, standard_deviation=0.1)
            ),
        ),
        ReferenceTag.EXCITATORY_U_SYN_DISTRIBUTION: (
            "u_syn",
            DistributionDefault(
                partial(NormalDistribution, min=0.2, max=0.7, mean=0.5, standard_deviation=0.25)
            ),
        ),
        ReferenceTag.EXCITATORY_DELAY_DISTRIBUTION: (
            "delay_distribution",
            DistributionDefault(
                partial(NormalDistribution, min=0.1, max=5.0, mean=2.0, standard_deviation=1.0)
            ),
        ),
    }

    @property
    def syn_type_id(self) -> int:
        # Canonical SONATA value for excitatory synapses (no recipe rule offset).
        return 100


class InhibitoryTsodyksMarkramSynapticModel(TsodyksMarkramSynapticModel):
    """Tsodyks-Markram model of short-term plasticity at inhibitory chemical synapses.

    It models how presynaptic activity changes synaptic efficacy through utilization and
    recovery of a finite pool of synaptic resources, capturing facilitation and depression.

    Original model: Tsodyks & Markram (1997)
    https://doi.org/10.1073/pnas.94.2.719
    """

    title: ClassVar[str] = "Inhibitory Tsodyks-Markram"

    # GABA-A/B mechanism used for inhibitory Tsodyks-Markram synapses.
    _mod_file_names: ClassVar[tuple[str, ...]] = ("ProbGABAAB_EMS.mod",)

    # As above, for inhibitory synapses: the inhibitory example distributions from
    # connectome-manipulator's WireConnectomeExample notebook, translated the same way (gamma
    # moment-matched from mean/std, truncated normals mapped onto NormalDistribution).
    # https://github.com/openbraininstitute/connectome-manipulator/blob/main/examples/wire_connectome/WireConnectomeExample.ipynb
    _field_descriptions: ClassVar[dict[str, str]] = {
        "conductance_scale_factor_distribution": (
            "Controls the GABA-B component relative to GABA-A. A value of 0 disables the "
            "GABA-B component, leaving GABA-A active. The value is the ratio of the GABA-B "
            "to the GABA-A synaptic weight."
        ),
    }
    _parameter_defaults: ClassVar[dict[ReferenceTag, tuple[str, DistributionDefault]]] = {
        ReferenceTag.INHIBITORY_U_HILL_COEFFICIENT_DISTRIBUTION: (
            "u_hill_coefficient_distribution",
            DistributionDefault(partial(FloatConstantDistribution, value=1.94)),
        ),
        ReferenceTag.INHIBITORY_CONDUCTANCE_DISTRIBUTION: (
            "conductance_distribution",
            # mean=2.0, std=0.5
            DistributionDefault(partial(GammaDistribution, shape=16.0, scale=0.125)),
        ),
        ReferenceTag.INHIBITORY_CONDUCTANCE_SCALE_FACTOR_DISTRIBUTION: (
            "conductance_scale_factor_distribution",
            DistributionDefault(partial(FloatConstantDistribution, value=0.0)),
        ),
        ReferenceTag.INHIBITORY_FACILITATION_TIME_DISTRIBUTION: (
            "facilitation_time",
            # mean=20.0, std=8.0
            DistributionDefault(partial(GammaDistribution, shape=6.25, scale=3.2)),
        ),
        ReferenceTag.INHIBITORY_DEPRESSION_TIME_DISTRIBUTION: (
            "depression_time",
            # mean=700.0, std=300.0
            DistributionDefault(partial(GammaDistribution, shape=5.4444, scale=128.5714)),
        ),
        ReferenceTag.INHIBITORY_N_RRP_VESICLES_DISTRIBUTION: (
            "n_rrp_vesicles_distribution",
            DistributionDefault(
                partial(
                    IntDiscreteDistribution,
                    values=(1,),
                    probabilities=(1.0,),
                )
            ),
        ),
        ReferenceTag.INHIBITORY_DECAY_TIME_DISTRIBUTION: (
            "decay_time",
            DistributionDefault(
                partial(NormalDistribution, min=6.0, max=10.0, mean=8.0, standard_deviation=1.0)
            ),
        ),
        ReferenceTag.INHIBITORY_U_SYN_DISTRIBUTION: (
            "u_syn",
            DistributionDefault(
                partial(NormalDistribution, min=0.1, max=0.4, mean=0.25, standard_deviation=0.1)
            ),
        ),
        ReferenceTag.INHIBITORY_DELAY_DISTRIBUTION: (
            "delay_distribution",
            DistributionDefault(
                partial(NormalDistribution, min=0.1, max=5.0, mean=2.0, standard_deviation=1.0)
            ),
        ),
    }

    @property
    def syn_type_id(self) -> int:
        # Canonical SONATA value for inhibitory synapses (no recipe rule offset).
        return 0
