"""Import boundaries for task packages with split config/task modules."""

import json
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys

import pytest


def _config_import_does_not_load_task(package: str) -> str:
    return f"""
import obi_one.scientific.tasks.{package}.config
assert "obi_one.scientific.tasks.{package}.task" not in sys.modules
"""


# Each check runs on a fresh import of obi_one; the snippets see ``sys``.
CHECKS: dict[str, str] = {
    **{
        f"simulation_execution{package}_config": f"""
import obi_one.scientific.tasks.simulation_execution{package}.config
loaded = [m for m in sys.modules if m.startswith("obi_one.scientific.tasks.simulation_execution")
          and m.endswith(".task")]
assert not loaded, loaded
"""
        for package in ("", ".neuron", ".nest")
    },
    "task_spec_neurodamus_execution_single_config_ref": """
from obi_one.scientific.mappings_and_registry.config_task_map import TASK_SPECS
from obi_one.types import TaskType
from obi_one.utils.lazy_import import import_class

spec = TASK_SPECS[TaskType.circuit_simulation_neurodamus_machine]
import_class(spec.single_config_ref)
assert "obi_one.scientific.tasks.simulation_execution.neuron.task" not in sys.modules
""",
    **{
        f"{package}_config": _config_import_does_not_load_task(package)
        for package in (
            "ephys_extraction",
            "morphology_decontainerization",
            "morphology_containerization",
            "build_synaptome",
            "folder_compression",
            "basic_connectivity_plots",
            "morphology_metrics",
        )
    },
    # schema_example is config-only (no task); its package __init__ must stay empty.
    "schema_example_package_init_does_not_reexport_config": """
import obi_one.scientific.tasks.schema_example as pkg
assert not hasattr(pkg, "SchemaExampleScanConfig")
import obi_one.scientific.tasks.schema_example.config
""",
}

# One interpreter runs every check, so the heavy third-party imports are paid once. obi_one is
# dropped from sys.modules before each check, so a check never sees modules another one loaded.
_RUNNER = """
import json
import sys
import traceback

failures = {}
for name, code in json.loads(sys.argv[1]).items():
    for module in [m for m in sys.modules if m.split(".", 1)[0] == "obi_one"]:
        del sys.modules[module]
    try:
        exec(code, {"sys": sys})
    except BaseException:
        failures[name] = traceback.format_exc()
print(json.dumps(failures))
"""


@pytest.fixture(scope="module")
def failures() -> dict[str, str]:
    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [sys.executable, "-c", _RUNNER, json.dumps(CHECKS)],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("check", CHECKS)
def test_import_boundary(failures, check):
    assert check not in failures, failures[check]
