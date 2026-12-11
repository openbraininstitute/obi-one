"""Each launched task must import with only the optional packages its launch deps provide."""

import ast
import json
import re
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
from pathlib import Path

import pytest

from obi_one.scientific.mappings_and_registry.config_task_map import TASK_SPECS
from obi_one.types import TaskType

_REPO_ROOT = Path(__file__).resolve().parents[4]
_MAPPINGS_PATH = _REPO_ROOT / "app" / "mappings.py"
_LAUNCH_SCRIPTS = _REPO_ROOT / "launch_scripts"

# Top-level import names that each obi-one extra provides (excluding common transitive deps).
_EXTRA_IMPORT_NAMES: dict[str, frozenset[str]] = {
    "bluecellulab": frozenset({"bluecellulab"}),
    "bluerecording": frozenset({"bluerecording", "neurodamus"}),
    "brian2": frozenset({"brian2"}),
    "circuit-extraction": frozenset({"brainbuilder"}),
    "connectivity": frozenset({"conntility", "connectome_manipulator", "connalysis"}),
    "emodel": frozenset({"bluepyemodel", "bluecellulab"}),
    "meshing": frozenset({"ultraliser"}),
    "simplification": frozenset({"sonata_simplify"}),
    "notebooks": frozenset(),
    "service": frozenset(),
    "all": frozenset(),
}

_ALL_OPTIONAL_IMPORT_NAMES: frozenset[str] = frozenset().union(*_EXTRA_IMPORT_NAMES.values())

# Import names of packages in ``*.in`` files that differ from their distribution name.
_DIST_IMPORT_NAMES: dict[str, str] = {
    "connectome_utilities": "conntility",
    "connectome_analysis": "connalysis",
}

# Optional packages a task needs at run time but not at import, which the import test misses.
_RUNTIME_OPTIONAL_IMPORTS: dict[TaskType, frozenset[str]] = {
    TaskType.circuit_single_build: frozenset({"conntility"}),
    TaskType.em_synapse_mapping: frozenset({"conntility"}),
}

# Packages that launch jobs only get if their compiled ``*.txt`` pins them, usually because another
# dependency needs them. They can disappear when that dependency does.
_TRANSITIVE_IMPORT_NAMES = frozenset({"httpx"})

# Deps file of each launch script that runs outside the task system.
_LAUNCH_SCRIPT_DEPS: dict[str, str] = {
    "launch_circuit_asset_generation": "default",
    "launch_circuit_validation": "bluecellulab",
    "launch_mesh_lod_generation": "mesh_lod_generation",
}

_OBI_ONE_REQ = re.compile(
    r"^obi-one(?:\[(?P<extras>[^\]]*)\])?(?:==| @|@|$)",
    re.IGNORECASE,
)
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _norm_pkg(name: str) -> str:
    return name.lower().replace("-", "_").replace(".", "_")


def _parse_in_allowed_imports(in_path: Path) -> frozenset[str]:
    """Return the optional packages, by import name, that a launch ``*.in`` file provides."""
    allowed: set[str] = set()
    for raw in in_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        obi = _OBI_ONE_REQ.match(line)
        if obi:
            extras = obi.group("extras") or ""
            for extra in (part.strip() for part in extras.split(",") if part.strip()):
                allowed.update(_EXTRA_IMPORT_NAMES.get(extra, ()))
            continue
        match = _REQ_NAME.match(line)
        if match:
            name = _norm_pkg(match.group(1))
            allowed.add(_DIST_IMPORT_NAMES.get(name, name))
    return frozenset(allowed)


def _blocked_imports(in_path: Path) -> tuple[str, ...]:
    """Return the packages, by import name, that the job of a launch ``*.in`` file doesn't have."""
    pins = in_path.with_suffix(".txt").read_text(encoding="utf-8").splitlines()
    pinned = {_norm_pkg(match.group(1)) for line in pins if (match := _REQ_NAME.match(line))}
    return tuple(
        sorted(
            (_ALL_OPTIONAL_IMPORT_NAMES - _parse_in_allowed_imports(in_path))
            | (_TRANSITIVE_IMPORT_NAMES - pinned)
        )
    )


def _obi_one_imports(script: Path) -> list[tuple[str, str]]:
    """Return ``(module, name)`` for everything a launch script imports from obi_one."""
    return [
        (node.module, alias.name)
        for node in ast.walk(ast.parse(script.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "obi_one"
        for alias in node.names
    ]


def _attr_name(node: ast.AST) -> str | None:
    return node.attr if isinstance(node, ast.Attribute) else None


def _const_str(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _task_type_name(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "TaskType"
    ):
        return node.attr
    return None


def _keyword_str(call: ast.Call, name: str) -> str | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return _const_str(keyword.value)
    return None


def _deps_basename_from_code_value(node: ast.AST) -> str | None:
    """Return the name of the launch deps ``*.txt`` file that a ``code=`` value uses."""
    if not isinstance(node, ast.Call):
        return None
    fn = node.func.id if isinstance(node.func, ast.Name) else _attr_name(node.func)
    if fn == "_neurodamus_image_code":
        return "neurodamus_image.txt"
    if fn == "_obi_one_code":
        if node.args:
            return _const_str(node.args[0])
        return _keyword_str(node, "deps_name")
    if fn == "PythonRepositoryCode":
        dep = _keyword_str(node, "dependencies")
        return Path(dep).name if dep else None
    return None


def launch_deps_by_task_type() -> dict[TaskType, Path]:
    """Return the ``*.in`` file under ``launch_scripts/`` for each launchable TaskType."""
    tree = ast.parse(_MAPPINGS_PATH.read_text(encoding="utf-8"))
    txt_by_task: dict[str, str] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func.id if isinstance(node.func, ast.Name) else _attr_name(node.func)
        if fn not in {"TaskDefinition", "TaskDefinitionLegacy"}:
            continue
        task_name = None
        deps_txt = None
        for keyword in node.keywords:
            if keyword.arg == "task_type":
                task_name = _task_type_name(keyword.value)
            elif keyword.arg == "code":
                deps_txt = _deps_basename_from_code_value(keyword.value)
        if task_name and deps_txt:
            txt_by_task[task_name] = deps_txt

    in_files = {
        path.with_suffix(".txt").name: path
        for path in _LAUNCH_SCRIPTS.rglob("*.in")
        if path.parent.name == "dependencies"
    }
    out: dict[TaskType, Path] = {}
    for name, txt_name in txt_by_task.items():
        in_path = in_files.get(txt_name)
        if in_path is None:
            continue
        out[TaskType[name]] = in_path
    return out


_LAUNCH_DEPS_BY_TASK = launch_deps_by_task_type()


# Runs in one subprocess to import the shared heavy deps once. Before each group of tasks with the
# same blocked set, obi_one and all optional packages are dropped from sys.modules.
_IMPORT_CHECK_SCRIPT = """
import json
import sys
import traceback

from obi_one.utils.lazy_import import import_class

GROUPS = json.loads(sys.argv[1])
OPTIONAL = set(json.loads(sys.argv[2]))
BLOCK = set()


class BlockFinder:
    def find_spec(self, fullname, path, target=None):
        if fullname.split(".", 1)[0] in BLOCK:
            raise ImportError(f"blocked optional package: {fullname}")
        return None


sys.meta_path.insert(0, BlockFinder())
failures = {}
for blocked, tasks in GROUPS:
    BLOCK.clear()
    for name in list(sys.modules):
        if name.split(".", 1)[0] in OPTIONAL | {"obi_one"}:
            del sys.modules[name]
    BLOCK.update(blocked)
    for task, refs in tasks:
        try:
            for module, cls in refs:
                import_class((module, cls))
            loaded = sorted(m for m in sys.modules if m.split(".", 1)[0] in BLOCK)
            assert not loaded, f"blocked packages loaded: {loaded}"
        except BaseException:
            failures[task] = traceback.format_exc()
print(json.dumps(failures))
"""


def test_task_imports_with_only_its_launch_optional_packages():
    """Import each task's classes with every optional package outside its launch deps blocked."""
    groups: dict[tuple[str, ...], list] = {}
    for task_type, in_path in sorted(_LAUNCH_DEPS_BY_TASK.items(), key=lambda item: item[0].name):
        spec = TASK_SPECS.get(task_type)
        if spec is None:
            continue
        refs = [ref for ref in (spec.task_ref, spec.single_config_ref, spec.scan_config_ref) if ref]
        groups.setdefault(_blocked_imports(in_path), []).append((task_type.name, refs))
    for script_dir, deps_name in _LAUNCH_SCRIPT_DEPS.items():
        in_path = _LAUNCH_SCRIPTS / script_dir / "dependencies" / f"{deps_name}.in"
        refs = _obi_one_imports(_LAUNCH_SCRIPTS / script_dir / "main.py")
        assert refs, script_dir
        groups.setdefault(_blocked_imports(in_path), []).append((script_dir, refs))
    assert groups

    result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
        [
            sys.executable,
            "-c",
            _IMPORT_CHECK_SCRIPT,
            json.dumps(list(groups.items())),
            json.dumps(sorted(_ALL_OPTIONAL_IMPORT_NAMES | _TRANSITIVE_IMPORT_NAMES)),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    failures = json.loads(result.stdout.strip().splitlines()[-1])
    assert not failures, "\n".join(f"{task}:\n{tb}" for task, tb in failures.items())


def test_launch_deps_mapping_covers_obi_one_code_tasks():
    """Check the deps files of a few tasks and the optional packages they provide."""
    assert TaskType.circuit_extraction in _LAUNCH_DEPS_BY_TASK
    assert TaskType.circuit_single_build in _LAUNCH_DEPS_BY_TASK
    assert TaskType.em_synapse_mapping in _LAUNCH_DEPS_BY_TASK
    assert TaskType.circuit_simulation_neurodamus_machine in _LAUNCH_DEPS_BY_TASK
    allowed = _parse_in_allowed_imports(_LAUNCH_DEPS_BY_TASK[TaskType.circuit_single_build])
    assert "conntility" in allowed
    assert "connectome_manipulator" not in allowed


@pytest.mark.parametrize(
    ("task_type", "required"),
    sorted(_RUNTIME_OPTIONAL_IMPORTS.items(), key=lambda item: item[0].name),
)
def test_launch_deps_provide_runtime_optional_packages(task_type: TaskType, required: frozenset):
    """Check that tasks needing optional packages at run time get them from their launch deps."""
    allowed = _parse_in_allowed_imports(_LAUNCH_DEPS_BY_TASK[task_type])
    assert required <= allowed, sorted(required - allowed)
