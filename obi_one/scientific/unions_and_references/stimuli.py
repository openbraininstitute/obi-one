from typing import Annotated, Any, ClassVar

from pydantic import Discriminator

from obi_one.core.block_reference import BlockReference
from obi_one.scientific.blocks.stimuli.brian2_poisson import Brian2DirectPoissonStimulus
from obi_one.scientific.blocks.stimuli.electric_field import (
    SpatiallyUniformElectricFieldStimulus,
    TemporallyCosineSpatiallyUniformElectricFieldStimulus,
)
from obi_one.scientific.blocks.stimuli.ornstein_uhlenbeck import (
    OrnsteinUhlenbeckConductanceSomaticStimulus,
    OrnsteinUhlenbeckCurrentSomaticStimulus,
    RelativeOrnsteinUhlenbeckConductanceSomaticStimulus,
    RelativeOrnsteinUhlenbeckCurrentSomaticStimulus,
)
from obi_one.scientific.blocks.stimuli.spike.fully_synchronous import (
    FullySynchronousSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.spike.isi_distribution import (
    InterSpikeIntervalDistributionSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.spike.poisson import PoissonSpikeStimulus
from obi_one.scientific.blocks.stimuli.spike.repeating_synchronous import (
    FrequencyRepeatingSynchronousSpikeStimulus,
    IntervalRepeatingSynchronousSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.spike.sinusoidal_poisson import (
    SinusoidalPoissonSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.spike.time_distribution import (
    SpikeTimeDistributionSpikeStimulus,
)
from obi_one.scientific.blocks.stimuli.stimulus import (
    ConstantCurrentClampSomaticStimulus,
    HyperpolarizingCurrentClampSomaticStimulus,
    LinearCurrentClampSomaticStimulus,
    MultiLevelSEClampSomaticStimulus,
    MultiPulseCurrentClampSomaticStimulus,
    NormallyDistributedCurrentClampSomaticStimulus,
    RelativeConstantCurrentClampSomaticStimulus,
    RelativeLinearCurrentClampSomaticStimulus,
    RelativeNormallyDistributedCurrentClampSomaticStimulus,
    SEClampSomaticStimulus,
    SimulationDtSinusoidalCurrentClampSomaticStimulus,
    SinusoidalCurrentClampSomaticStimulus,
    SubthresholdCurrentClampSomaticStimulus,
)

_ABSOLUTE_CURRENT_STIMULI = (
    ConstantCurrentClampSomaticStimulus
    | LinearCurrentClampSomaticStimulus
    | MultiPulseCurrentClampSomaticStimulus
    | NormallyDistributedCurrentClampSomaticStimulus
    | SinusoidalCurrentClampSomaticStimulus
    | OrnsteinUhlenbeckCurrentSomaticStimulus
)

_RELATIVE_CURRENT_STIMULI = (
    RelativeNormallyDistributedCurrentClampSomaticStimulus
    | RelativeConstantCurrentClampSomaticStimulus
    | RelativeLinearCurrentClampSomaticStimulus
    | SubthresholdCurrentClampSomaticStimulus
    | RelativeOrnsteinUhlenbeckCurrentSomaticStimulus
)

_ABSOLUTE_INJECTION_STIMULI = (
    _ABSOLUTE_CURRENT_STIMULI
    | HyperpolarizingCurrentClampSomaticStimulus
    | OrnsteinUhlenbeckConductanceSomaticStimulus
)

# Ordered by StimulusGroup, which is the order the UI lists the groups in.
_INJECTION_STIMULI = (
    _ABSOLUTE_CURRENT_STIMULI
    | _RELATIVE_CURRENT_STIMULI
    | HyperpolarizingCurrentClampSomaticStimulus
    | OrnsteinUhlenbeckConductanceSomaticStimulus
    | RelativeOrnsteinUhlenbeckConductanceSomaticStimulus
)

_SPIKE_STIMULI = (
    PoissonSpikeStimulus
    | FullySynchronousSpikeStimulus
    | FrequencyRepeatingSynchronousSpikeStimulus
    | IntervalRepeatingSynchronousSpikeStimulus
    | SinusoidalPoissonSpikeStimulus
    | InterSpikeIntervalDistributionSpikeStimulus
    | SpikeTimeDistributionSpikeStimulus
)

_FIELD_STIMULI = (
    SpatiallyUniformElectricFieldStimulus | TemporallyCosineSpatiallyUniformElectricFieldStimulus
)

_SE_CLAMP_STIMULI = SEClampSomaticStimulus | MultiLevelSEClampSomaticStimulus

# The Brian2 runner turns SONATA `linear`, `pulse` and `sinusoidal` inputs into current
# injections, `poisson` into a direct membrane kick, and `synapse_replay` into a
# SpikeGeneratorGroup wired through the circuit's own connectivity. Relative-to-threshold, noise,
# electric field and voltage clamp modules have no counterpart there.
_BRIAN2_STIMULI = (
    ConstantCurrentClampSomaticStimulus
    | LinearCurrentClampSomaticStimulus
    | MultiPulseCurrentClampSomaticStimulus
    | SimulationDtSinusoidalCurrentClampSomaticStimulus
    | Brian2DirectPoissonStimulus
    | _SPIKE_STIMULI
)

# The NEST runner turns SONATA `linear`, `pulse` and `sinusoidal` inputs into step and AC
# current generators, and `synapse_replay` into spike generators wired through the circuit's own
# edges. It has no `poisson` kick, and NEST samples a sinusoid on the simulation timestep, so the
# variant with a Timestep of its own is not offered.
_NEST_STIMULI = (
    ConstantCurrentClampSomaticStimulus
    | LinearCurrentClampSomaticStimulus
    | MultiPulseCurrentClampSomaticStimulus
    | SimulationDtSinusoidalCurrentClampSomaticStimulus
    | _SPIKE_STIMULI
)

_LE_ABSOLUTE_INJECTION_STIMULI = (
    ConstantCurrentClampSomaticStimulus
    | RelativeConstantCurrentClampSomaticStimulus
    | MultiPulseCurrentClampSomaticStimulus
    | SinusoidalCurrentClampSomaticStimulus
    | SubthresholdCurrentClampSomaticStimulus
)

StimulusUnion = Annotated[
    _INJECTION_STIMULI | _SPIKE_STIMULI,
    Discriminator("type"),
]

CircuitStimulusUnion = Annotated[
    _INJECTION_STIMULI | _SPIKE_STIMULI | _FIELD_STIMULI,
    Discriminator("type"),
]

MEModelStimulusUnion = Annotated[
    _INJECTION_STIMULI,
    Discriminator("type"),
]

IonChannelModelStimulusUnion = Annotated[
    _SE_CLAMP_STIMULI | _ABSOLUTE_INJECTION_STIMULI,
    Discriminator("type"),
]

Brian2CircuitStimulusUnion = Annotated[
    _BRIAN2_STIMULI,
    Discriminator("type"),
]


NestCircuitStimulusUnion = Annotated[
    _NEST_STIMULI,
    Discriminator("type"),
]


LearningEngineCircuitStimulusUnion = Annotated[
    _LE_ABSOLUTE_INJECTION_STIMULI,
    Discriminator("type"),
]


_ALL_STIMULI = (
    _INJECTION_STIMULI
    | _SPIKE_STIMULI
    | _FIELD_STIMULI
    | _SE_CLAMP_STIMULI
    | _LE_ABSOLUTE_INJECTION_STIMULI
    | _BRIAN2_STIMULI
)


class StimulusReference(BlockReference):
    """A reference to a StimulusUnion block."""

    allowed_block_types: ClassVar[Any] = StimulusUnion

    json_schema_extra_additions: ClassVar[dict] = {
        "allowed_block_types": BlockReference.get_class_names(_ALL_STIMULI)
    }
