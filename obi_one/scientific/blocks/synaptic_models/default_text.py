from obi_one.scientific.blocks.distributions.base import Distribution
from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.discrete import IntDiscreteDistribution
from obi_one.scientific.blocks.distributions.gamma import GammaDistribution
from obi_one.scientific.blocks.distributions.normal import NormalDistribution

_PREFIX = "Model default: "


def _with_units(value: float | list[float], units: str | None) -> str:
    return f"{value!r} {units}" if units else f"{value!r}"


def describe_default_for_tooltip(distribution: Distribution, units: str | None = None) -> str:
    """One-sentence description of a built-in default, for a field's tooltip.

    Separate from `describe_distribution`, which names the synapse-parameterization blocks.
    Fixed values and sampled distributions are worded differently, and normal bounds are
    described as clipping because that is what `Distribution.sample` does.
    """
    if isinstance(distribution, FloatConstantDistribution):
        return f"{_PREFIX}fixed value {_with_units(distribution.value, units)}."
    if isinstance(distribution, IntDiscreteDistribution):
        values, probabilities = distribution.values, distribution.probabilities
        if len(values) == 1 and probabilities[0] == 1:
            return f"{_PREFIX}fixed value {_with_units(values[0], units)}."
        entries = ", ".join(
            f"{value} ({probability * 100:g}%)"
            for value, probability in zip(values, probabilities, strict=True)
        )
        suffix = f" {units}" if units else ""
        return f"{_PREFIX}sampled per synapse from the values {entries}{suffix}."
    if isinstance(distribution, GammaDistribution):
        if distribution.shift != 0:
            msg = "The default description does not cover a shifted gamma distribution."
            raise NotImplementedError(msg)
        return (
            f"{_PREFIX}sampled per synapse from a gamma distribution "
            f"(shape {distribution.shape!r}, scale {_with_units(distribution.scale, units)})."
        )
    if isinstance(distribution, NormalDistribution):
        text = (
            f"{_PREFIX}sampled per synapse from a normal distribution "
            f"(mean {_with_units(distribution.mean, units)}, "
            f"sd {_with_units(distribution.standard_deviation, units)})"
        )
        if distribution.min is not None or distribution.max is not None:
            low = "-inf" if distribution.min is None else repr(distribution.min)
            high = "inf" if distribution.max is None else repr(distribution.max)
            suffix = f" {units}" if units else ""
            text += f", clipped to [{low}, {high}]{suffix}"
        return f"{text}."
    msg = f"No default description for {type(distribution).__name__}."
    raise NotImplementedError(msg)
