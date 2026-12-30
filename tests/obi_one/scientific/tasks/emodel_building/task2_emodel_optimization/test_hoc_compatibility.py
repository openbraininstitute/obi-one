"""Distance functions accepted for an optimisation give the same values in the exported HOC."""

import math
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("bluepyemodel")

import neuron
from bluepyopt import ephys
from bluepyopt.ephys.create_hoc import range_exprs_to_hoc

from obi_one.core.exception import ConfigValidationError
from obi_one.core.scan_generation import ScanGenerationTask
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import blocks
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.blocks import (
    CustomDistanceDependentDistribution,
    DistanceDependentDistribution,
    check_distance_function,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationScanConfig,
    EModelOptimizationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.hoc_compatibility import (
    _HOC_FUNCTIONS,
)

from tests.obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    test_parameter_selection as selection_tests,
)

STEP_BEGIN = 300.0
STEP_END = 500.0
VALUE = 0.37
CLIP = "(0.1 + 0.9*min(1.0, max(0.0, ({distance} - 50.)/300.)))*{value}"

BUILT_IN = [
    distribution
    for distribution in vars(blocks).values()
    if isinstance(distribution, type)
    and issubclass(distribution, DistanceDependentDistribution)
    and isinstance(distribution.model_fields["function"].default, str)
]
SUPPORTED = [
    *(
        f"{{value}}*{'' if name in {'abs', 'float'} else 'math.'}{name}"
        f"({{distance}}/1000.{', 2.' if n_arguments > 1 else ''})"
        for name, n_arguments in _HOC_FUNCTIONS.items()
    ),
    *(f"{{value}}*({{distance}} {op} 300.)" for op in ("<", "<=", ">", ">=", "==", "!=")),
    "-{distance}*{value} + 2. - {distance}/3.",
    "{value}*(({distance} > 100.) & ({distance} < 500.) & ({value} > 0.))",
    "{value}*(float(({distance} > 100.) & ({distance} < 500.)) < 0.5)",
]
UNSUPPORTED = [
    ("{value}*min({distance}, 200.)", "min({distance}, 200.)", "use (a + b - abs(a - b))/2."),
    ("{value}*math.pow({distance}, 2.)", "math.pow({distance}, 2.)", "pow()"),
    ("{value}*math.fabs({distance})", "math.fabs({distance})", "use abs(x)"),
    ("{value}*math.fmod({distance}, 2.)", "math.fmod({distance}, 2.)", "does not support."),
    ("{value}*{distance}*math.pi", "math.pi", "use 3.14159"),
    ("{value}*({distance} < math.inf)", "math.inf", "math.inf"),
    ("{value}*math.log({distance}, 2.)", "math.log({distance}, 2.)", "2 arguments"),
    ("{value}*math.exp({distance},)", "math.exp({distance},)", "comma"),
    ("{value}*math .exp({distance})", "math .exp", "space"),
    ("{value}*{distance}*abs", "abs", "without arguments"),
    ("{value}*({distance} // 7.)", "{distance} // 7.", "'//'"),
    ("{value}*({distance}%5.e0)", "{distance}%5.e0", "'%'"),
    ("{value}*(+{distance})", "+{distance}", "a leading '+'"),
    ("{value}*(not {distance} > 1.)", "not {distance} > 1.", "use (1. - (a))"),
    ("{value}*{distance}*True", "True", "use 1."),
    ("{value}*{distance}/1_000.", "1_000.", "'_'"),
    ("{value}*(\n{distance})", "\n", "line break"),
    ("{value}*(100. < {distance} < 500.)", "100. < {distance} < 500.", "(a < x) & (x < b)"),
    (
        "{value}*({distance} > 1. and {distance} < 5.)",
        "{distance} > 1. and {distance} < 5.",
        "use (a) & (b)",
    ),
    (
        "{value}*({distance} < 1. or {distance} > 5.)",
        "{distance} < 1. or {distance} > 5.",
        "use ((a) + (b) > 0.)",
    ),
    (
        "{value}*((({distance} > 1.) + ({distance} > 2.)) & ({value} < 5.))",
        "(({distance} > 1.) + ({distance} > 2.)) & ({value} < 5.)",
        "not comparisons",
    ),
    (
        "{value}*(({distance} > 9.) & ({distance} < 1.) == (2. < 1.))",
        "({distance} > 9.) & ({distance} < 1.) == (2. < 1.)",
        "float(...)",
    ),
    ("{value}*({distance} + {distance} + {distance})", "{distance}", "3 times"),
]


@pytest.fixture(scope="module")
def hoc_values():
    """Values set by the ``distribute_distance`` of BluePyOpt's own HOC template."""
    h = neuron.h
    soma = h.Section(name="soma")
    soma.L = soma.diam = 10
    dend = h.Section(name="dend")
    dend.L, dend.nseg = 700, 7
    dend.insert("pas")
    dend.connect(soma(1))
    sections = h.SectionList([dend])

    template = Path(ephys.__file__).parent / "templates" / "cell_template.jinja2"
    procedure = re.search(
        r"proc distribute_distance\(\)\{.*?\n\}\n", template.read_text(), re.DOTALL
    ).group(0)
    origin = "this.soma[0] distance(0, 0.5)"
    assert origin in procedure
    procedure = procedure.replace(origin, "").replace("distribute_distance", "obi_test_distribute")
    assert h(procedure)

    def evaluate(function):
        h.distance(0, soma(0.5))
        distances = [h.distance(segment) for segment in dend]
        scaler = SimpleNamespace(
            inst_distribution=function, step_begin=STEP_BEGIN, step_end=STEP_END
        )
        parameter = SimpleNamespace(value_scaler=scaler, value=VALUE, location="", name="")
        (exported,) = range_exprs_to_hoc([parameter])
        h.obi_test_distribute(sections, "g_pas", exported.value)
        return distances, [segment.g_pas for segment in dend]

    return evaluate


def _python_value(function, distance):
    expression = function.format(
        value=VALUE, distance=distance, step_begin=STEP_BEGIN, step_end=STEP_END
    )
    return float(eval(expression, {"math": math}))  # ruff: ignore[suspicious-eval-usage]


@pytest.mark.parametrize("function", [*SUPPORTED, *(d().function for d in BUILT_IN)])
def test_accepted_functions_have_the_same_value_in_hoc(function, hoc_values):
    assert check_distance_function(function).valid
    exported = CustomDistanceDependentDistribution.model_construct(
        function=function, parameters=()
    ).to_bpem_payload()["function"]
    distances, values = hoc_values(exported)
    assert values == pytest.approx([_python_value(function, d) for d in distances], rel=1e-9)


@pytest.mark.parametrize(("function", "span", "message"), UNSUPPORTED)
def test_unsupported_functions_are_reported_with_their_position(function, span, message):
    check = check_distance_function(function)
    assert not check.valid
    assert message in check.error
    assert function[check.from_ : check.to] == span


def test_parameter_names_with_an_underscore_are_accepted():
    function = "{value}*{distance}*{my_scale}"
    assert check_distance_function(function, ("my_scale",)).valid


def _config_data(function):
    return selection_tests._scan_config_data(
        distance_dependent_distributions={
            "ramp": {"type": "CustomDistanceDependentDistribution", "function": function}
        }
    )


@pytest.mark.parametrize("scan_type", ["grid", "coupled"])
def test_campaign_with_an_unsupported_function_is_refused(tmp_path, scan_type):
    config = EModelOptimizationScanConfig.model_validate(
        _config_data(CLIP) | {"scan_type": scan_type}
    )
    scan = ScanGenerationTask.from_config(config, output_root=tmp_path / "scan")
    with pytest.raises(ConfigValidationError, match=r"'ramp': .*min\(\)"):
        scan.execute()
    assert not (tmp_path / "scan").exists()


def test_campaign_with_supported_distributions_is_accepted():
    """Including ``uniform``, which has no function to check."""
    data = _config_data("math.exp(-{distance}/50.)*{value}")
    data["distance_dependent_distributions"]["uniform"] = {
        "type": "UniformDistanceDependentDistribution"
    }
    config = EModelOptimizationScanConfig.model_validate(data)
    assert config.distance_dependent_distributions["uniform"].function is None
    config.check_runnable()


def test_saved_config_with_an_unsupported_function_can_be_read():
    config = EModelOptimizationSingleConfig.model_validate(_config_data(CLIP))
    assert config.distance_dependent_distributions["ramp"].function == CLIP
