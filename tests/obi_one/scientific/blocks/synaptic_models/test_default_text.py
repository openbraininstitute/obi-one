import pytest

from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.discrete import IntDiscreteDistribution
from obi_one.scientific.blocks.distributions.gamma import GammaDistribution
from obi_one.scientific.blocks.distributions.normal import NormalDistribution
from obi_one.scientific.blocks.distributions.uniform import FloatUniformDistribution
from obi_one.scientific.blocks.synaptic_models.default_text import describe_default_for_tooltip


def test_constant_with_and_without_units():
    distribution = FloatConstantDistribution(value=2.5)
    assert describe_default_for_tooltip(distribution) == "Model default: fixed value 2.5."
    assert describe_default_for_tooltip(distribution, "ms") == "Model default: fixed value 2.5 ms."


def test_constant_accepts_list_valued_parameter():
    distribution = FloatConstantDistribution(value=[1.0, 2.0])
    assert describe_default_for_tooltip(distribution) == "Model default: fixed value [1.0, 2.0]."


def test_discrete_single_value_is_fixed():
    distribution = IntDiscreteDistribution(values=(3,), probabilities=(1.0,))
    assert describe_default_for_tooltip(distribution, "ms") == "Model default: fixed value 3 ms."


def test_discrete_several_values_are_sampled():
    distribution = IntDiscreteDistribution(values=(1, 2), probabilities=(0.25, 0.75))
    assert describe_default_for_tooltip(distribution) == (
        "Model default: sampled per synapse from the values 1 (25%), 2 (75%)."
    )
    assert describe_default_for_tooltip(distribution, "ms") == (
        "Model default: sampled per synapse from the values 1 (25%), 2 (75%) ms."
    )


def test_gamma_with_and_without_units():
    distribution = GammaDistribution(shape=2.0, scale=3.0)
    assert describe_default_for_tooltip(distribution) == (
        "Model default: sampled per synapse from a gamma distribution (shape 2.0, scale 3.0)."
    )
    assert describe_default_for_tooltip(distribution, "ms").endswith("scale 3.0 ms).")


def test_gamma_with_shift_is_not_described():
    with pytest.raises(NotImplementedError, match="shifted gamma"):
        describe_default_for_tooltip(GammaDistribution(shape=2.0, scale=3.0, shift=1.0))


def test_normal_without_bounds():
    distribution = NormalDistribution(mean=1.0, standard_deviation=0.5)
    assert describe_default_for_tooltip(distribution) == (
        "Model default: sampled per synapse from a normal distribution (mean 1.0, sd 0.5)."
    )


@pytest.mark.parametrize(
    ("bounds", "clip"),
    [
        ({"min": 0.0, "max": 5.0}, "[0.0, 5.0]"),
        ({"min": 0.0}, "[0.0, inf]"),
        ({"max": 5.0}, "[-inf, 5.0]"),
    ],
)
def test_normal_bounds_are_described_as_clipping(bounds, clip):
    distribution = NormalDistribution(mean=1.0, standard_deviation=0.5, **bounds)
    text = describe_default_for_tooltip(distribution)
    assert text.endswith(f"sd 0.5), clipped to {clip}.")
    assert describe_default_for_tooltip(distribution, "ms").endswith(
        f"sd 0.5 ms), clipped to {clip} ms."
    )


def test_unsupported_distribution_is_rejected():
    with pytest.raises(NotImplementedError, match="FloatUniformDistribution"):
        describe_default_for_tooltip(FloatUniformDistribution(low=0.0, high=1.0))
