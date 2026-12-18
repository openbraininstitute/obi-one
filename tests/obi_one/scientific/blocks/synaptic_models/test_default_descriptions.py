import re

import numpy as np
import pytest

from obi_one.core.schema import SchemaKey
from obi_one.scientific.blocks.distributions.constant import FloatConstantDistribution
from obi_one.scientific.blocks.distributions.defaults import resolve_distribution
from obi_one.scientific.blocks.distributions.discrete import IntDiscreteDistribution
from obi_one.scientific.blocks.distributions.gamma import GammaDistribution
from obi_one.scientific.blocks.distributions.normal import NormalDistribution
from obi_one.scientific.blocks.synaptic_models.tsodyks_markram.block import (
    ExcitatoryTsodyksMarkramSynapticModel,
    InhibitoryTsodyksMarkramSynapticModel,
    TsodyksMarkramSynapticModel,
)

MODELS = (ExcitatoryTsodyksMarkramSynapticModel, InhibitoryTsodyksMarkramSynapticModel)
CASES = [
    pytest.param(model, field_name, id=f"{model.__name__}-{field_name}")
    for model in MODELS
    for field_name, _default in model._parameter_defaults.values()
]
NUMBER = r"-?\d+(?:\.\d+)?"


def _numbers(text: str) -> list[float]:
    return [float(x) for x in re.findall(NUMBER, text)]


def _default_line(model, field_name: str) -> str:
    description = model.model_fields[field_name].description
    assert description.count("Model default:") == 1
    return description.split("\n\n")[-1]


def test_all_18_fields_have_a_default_line():
    assert len(CASES) == 18


@pytest.mark.parametrize(("model", "field_name"), CASES)
def test_description_matches_default_used_at_generation(model, field_name):
    default = dict(model._parameter_defaults.values())[field_name]
    # The same resolution path `sample` uses when the reference is None.
    distribution = resolve_distribution(None, default)
    line = _default_line(model, field_name)
    units = model.model_fields[field_name].json_schema_extra.get(SchemaKey.UNITS)
    assert (" ms" in line) == (units == "ms")
    numbers = _numbers(line.removeprefix("Model default:"))
    indices = np.arange(1000)
    samples = np.asarray(distribution.sample_with_constraints(len(indices)))

    if isinstance(distribution, FloatConstantDistribution):
        assert line.startswith("Model default: fixed value ")
        assert numbers == [distribution.value]
        assert np.all(samples == distribution.value)
    elif isinstance(distribution, IntDiscreteDistribution):
        if len(distribution.values) == 1:
            assert line.startswith("Model default: fixed value ")
            assert numbers == [distribution.values[0]]
            assert np.all(samples == distribution.values[0])
        else:
            assert "sampled per synapse" in line
            expected = []
            for value, probability in zip(
                distribution.values, distribution.probabilities, strict=True
            ):
                expected += [value, probability * 100]
            assert numbers == pytest.approx(expected)
            assert set(np.unique(samples)) <= set(distribution.values)
    elif isinstance(distribution, GammaDistribution):
        assert "sampled per synapse from a gamma distribution" in line
        assert "clipped" not in line
        assert numbers == [distribution.shape, distribution.scale]
    elif isinstance(distribution, NormalDistribution):
        assert "sampled per synapse from a normal distribution" in line
        assert ", clipped to [" in line
        assert numbers == [
            distribution.mean,
            distribution.standard_deviation,
            distribution.min,
            distribution.max,
        ]
        assert samples.min() >= distribution.min
        assert samples.max() <= distribution.max
    else:
        pytest.fail(f"Unhandled default type {type(distribution).__name__}")


def test_fixed_values_are_labelled_fixed_and_others_sampled():
    for model in MODELS:
        for field_name, default in model._parameter_defaults.values():
            line = _default_line(model, field_name)
            fixed = isinstance(default.create(), FloatConstantDistribution) or (
                isinstance(default.create(), IntDiscreteDistribution)
                and len(default.create().values) == 1
            )
            assert ("fixed value" in line) == fixed
            assert ("sampled per synapse" in line) == (not fixed)


def test_parent_and_siblings_keep_their_own_descriptions():
    parent = TsodyksMarkramSynapticModel.model_fields["decay_time"].description
    assert "Model default" not in parent
    excitatory = _default_line(ExcitatoryTsodyksMarkramSynapticModel, "decay_time")
    inhibitory = _default_line(InhibitoryTsodyksMarkramSynapticModel, "decay_time")
    assert excitatory != inhibitory


def test_schema_publishes_the_default_line():
    for model in MODELS:
        properties = model.model_json_schema()["properties"]
        for field_name, _default in model._parameter_defaults.values():
            assert properties[field_name]["description"].endswith(_default_line(model, field_name))


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        (ExcitatoryTsodyksMarkramSynapticModel, "Controls the NMDA component relative to AMPA."),
        (
            InhibitoryTsodyksMarkramSynapticModel,
            (
                "Controls the GABA-B component relative to GABA-A. A value of 0 disables the "
                "GABA-B component, leaving GABA-A active."
            ),
        ),
    ],
)
def test_conductance_scale_factor_description_is_per_class(model, expected):
    description = model.model_fields["conductance_scale_factor_distribution"].description
    assert description.startswith(expected)
    assert "multiplies the synaptic conductance" not in description
    _text, default_line = description.split("\n\n")
    assert default_line == _default_line(model, "conductance_scale_factor_distribution")
    assert default_line.startswith("Model default: fixed value ")
    schema_description = model.model_json_schema()["properties"][
        "conductance_scale_factor_distribution"
    ]["description"]
    assert schema_description == description
