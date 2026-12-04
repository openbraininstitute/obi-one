"""Layer 1 validation of circuit customization override files.

Shared by the ``POST /declared/circuit/customize`` endpoint and the SDK customization
function. These are fast structural checks; the full validation of the merged circuit
runs afterwards as a launch-system job.
"""

import json
import logging
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import h5py
import libsonata
from bluepysnap import Circuit as SnapCircuit
from entitysdk import Client, models
from entitysdk.staging.circuit import stage_circuit
from entitysdk.types import EntityLifecycleStatus

from obi_one.scientific.validations.emodels import (
    BUILTIN_NEURON_MECHANISMS,
    check_mechanisms,
    check_structure,
)

L = logging.getLogger(__name__)


class EdgeValidationError(ValueError):
    """Raised when an edge file fails validation."""


class HocValidationError(ValueError):
    """Raised when a HOC file fails validation."""


class ModValidationError(ValueError):
    """Raised when a MOD file fails validation."""


class NodeValidationError(ValueError):
    """Raised when a node file fails validation."""


class NodeSetsValidationError(ValueError):
    """Raised when a nodeset file fails validation."""


@dataclass(frozen=True)
class ParentCircuitContext:
    """What the cross-file validations need to know about the parent circuit.

    Collected in a single staging pass, since staging the parent is the expensive
    part.

    Mechanisms are tracked two ways because the two consumers need different keys:
    ``mechanism_suffixes`` holds the parsed ``SUFFIX`` tokens, which is what HOC
    ``insert <mechanism>`` statements reference, while ``mechanism_filenames`` holds
    the ``.mod`` file stems, used to decide whether an uploaded mod modifies an
    existing parent file. These differ whenever a mod's filename != its SUFFIX
    (a common legacy pattern, e.g. ``cacumm.mod`` declaring ``SUFFIX cacum``).
    """

    mechanism_suffixes: set[str]
    mechanism_filenames: set[str]
    hoc_stems: set[str]
    model_template_stems: set[str]


def _validate_edge_population(path: Path, pop_name: str, pop: h5py.Group) -> None:
    """Validate the structure of a single edge population group."""
    for required in ("source_node_id", "target_node_id", "edge_type_id"):
        if required not in pop:
            msg = f"'{path.name}' population '{pop_name}': missing '{required}'"
            raise EdgeValidationError(msg)


def validate_edges(paths: list[Path]) -> None:
    """Layer 1 validation for edge files."""
    for path in paths:
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            with h5py.File(path, "r") as f:
                if "edges" not in f:
                    msg = f"'{path.name}': missing 'edges' group"
                    raise EdgeValidationError(msg)
                for pop_name in f["edges"]:
                    pop = f["edges"][pop_name]
                    _validate_edge_population(path, pop_name, pop)
        except OSError as e:
            msg = f"'{path.name}': not a valid HDF5 file: {e}"
            raise EdgeValidationError(msg) from e


def validate_hoc(paths: list[Path]) -> None:
    """Layer 1 validation for HOC files: check template structure (begintemplate/endtemplate)."""
    for path in paths:
        if path.suffix.lower() != ".hoc":
            msg = f"'{path.name}': expected .hoc extension"
            raise HocValidationError(msg)
        try:
            check_structure(path)
        except ValueError as e:
            raise HocValidationError(str(e)) from e


def validate_mod(paths: list[Path]) -> None:
    """Sync validation for MOD files: check structure only. Compilation runs in ECS task."""
    for path in paths:
        if path.suffix.lower() != ".mod":
            msg = f"'{path.name}': expected .mod extension"
            raise ModValidationError(msg)
        content = path.read_text(encoding="utf-8", errors="replace")
        if "NEURON" not in content:
            msg = f"'{path.name}': missing NEURON block"
            raise ModValidationError(msg)


def extract_mod_mechanism_names(mod_paths: list[Path]) -> set[str]:
    """Extract SUFFIX names from MOD files (the mechanism names they define)."""
    names = set()
    for path in mod_paths:
        content = path.read_text(encoding="utf-8", errors="replace")
        for line in content.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0] == "SUFFIX":  # ruff: ignore[magic-value-comparison]
                names.add(parts[1])
    return names


def validate_nodes(paths: list[Path]) -> None:
    """Layer 1 validation for node files."""
    for path in paths:
        try:  # ruff: ignore[too-many-statements-in-try-clause]
            with h5py.File(path, "r") as f:
                if "nodes" not in f:
                    msg = f"'{path.name}': missing 'nodes' group"
                    raise NodeValidationError(msg)
                for pop_name in f["nodes"]:
                    pop = f["nodes"][pop_name]
                    if "node_type_id" not in pop and "0" not in pop:
                        msg = f"'{path.name}' population '{pop_name}': missing 'node_type_id'"
                        raise NodeValidationError(msg)
        except OSError as e:
            msg = f"'{path.name}': not a valid HDF5 file: {e}"
            raise NodeValidationError(msg) from e


def _validate_nodeset_expression(path: Path, key: str, expr: object) -> None:
    """Validate a single SONATA nodeset expression (recursive for compound expressions)."""
    if isinstance(expr, dict):
        _validate_nodeset_dict(path, key, expr)
    elif isinstance(expr, list):
        _validate_nodeset_list(path, key, expr)
    else:
        msg = f"'{path.name}' nodeset '{key}': expression must be a dict or list"
        raise NodeSetsValidationError(msg)


def _validate_nodeset_dict(path: Path, key: str, expr: dict) -> None:
    """Validate a dict-based nodeset expression."""
    VALID_OPERATORS = {"$regex", "$gt", "$lt", "$gte", "$lte"}  # ruff: ignore[non-lowercase-variable-in-function]

    for k, v in expr.items():
        if k == "population":
            if not isinstance(v, str | list):
                msg = f"'{path.name}' nodeset '{key}': 'population' value must be a string or list"
                raise NodeSetsValidationError(msg)
        elif k == "node_id":
            if not isinstance(v, list) or not all(isinstance(i, int) for i in v):
                msg = f"'{path.name}' nodeset '{key}': 'node_id' value must be a list of ints"
                raise NodeSetsValidationError(msg)
        elif k in VALID_OPERATORS:
            pass  # operator values are unconstrained at this layer
        elif not isinstance(v, str | int | float | bool | list):
            msg = (
                f"'{path.name}' nodeset '{key}': "
                f"attribute filter value for '{k}' must be a scalar or list"
            )
            raise NodeSetsValidationError(msg)


def _validate_nodeset_list(path: Path, key: str, expr: list) -> None:
    """Validate a list-based compound nodeset expression (names of other node sets)."""
    for item in expr:
        if not isinstance(item, str):
            msg = (
                f"'{path.name}' nodeset '{key}': "
                "compound expression items must be strings (node set names)"
            )
            raise NodeSetsValidationError(msg)


def validate_node_sets(path: Path) -> None:
    """Layer 1 validation for a SONATA nodeset JSON file."""
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        msg = f"'{path.name}': invalid JSON: {e}"
        raise NodeSetsValidationError(msg) from e

    if not isinstance(content, dict):
        msg = f"'{path.name}': must be a JSON object at top level"
        raise NodeSetsValidationError(msg)

    for key, expr in content.items():
        if not isinstance(key, str):
            msg = f"'{path.name}': all top-level keys must be strings"
            raise NodeSetsValidationError(msg)
        _validate_nodeset_expression(path, key, expr)


def validate_hoc_mechanisms(
    hoc_paths: list[Path], mod_paths: list[Path], parent_mechanism_names: set[str] | None = None
) -> None:
    """Check that mechanisms used in HOC files are available (built-in or from provided MODs)."""
    available = BUILTIN_NEURON_MECHANISMS | extract_mod_mechanism_names(mod_paths)
    if parent_mechanism_names:
        available |= parent_mechanism_names

    for hoc_path in hoc_paths:
        try:
            check_mechanisms(hoc_path, available)  # ty:ignore[invalid-argument-type]
        except ValueError as e:
            raise HocValidationError(str(e)) from e


def _template_stems(templates: Iterable[str]) -> set[str]:
    """Reduce SONATA model_template values ('hoc:MyCell') to their file stems."""
    return {t.split(":", 1)[1] for t in templates if ":" in t}


def _read_model_templates(node_path: Path) -> set[str]:
    """Read the model_template values of every population in a SONATA nodes file.

    libsonata resolves the ``@library`` indirection, so enumerated and plain string
    storage are read the same way.
    """
    templates: set[str] = set()
    storage = libsonata.NodeStorage(str(node_path))
    for pop_name in storage.population_names:
        pop = storage.open_population(pop_name)
        if "model_template" in pop.enumeration_names:
            templates.update(pop.enumeration_values("model_template"))
        elif "model_template" in pop.attribute_names and pop.size:
            selection = libsonata.Selection([(0, pop.size)])
            templates.update(pop.get_attribute("model_template", selection))
    return templates


def collect_uploaded_model_templates(node_paths: list[Path]) -> set[str]:
    """Collect the model_template values declared by the uploaded node files."""
    templates: set[str] = set()
    for node_path in node_paths:
        try:
            templates |= _read_model_templates(node_path)
        except (libsonata.SonataError, OSError, RuntimeError) as e:
            # Structure was already checked by validate_nodes; a file libsonata
            # cannot read simply contributes no templates.
            L.warning("Could not read model templates from '%s': %s", node_path.name, e)
            continue
    return templates


def validate_nodes_hoc_consistency(
    node_paths: list[Path],
    hoc_paths: list[Path],
    parent: ParentCircuitContext | None = None,
) -> None:
    """Check consistency between the uploaded nodes and HOC files.

    Validates:
    1. Every model_template in the uploaded nodes resolves to a HOC file, either
       uploaded here or already present in the parent.
    2. Every uploaded HOC file is referenced by a model_template, either in the
       uploaded nodes or in one of the parent's node populations. The latter covers
       replacing a HOC used by populations the customization does not touch.
    """
    parent_hoc_stems = parent.hoc_stems if parent else set()
    parent_template_stems = parent.model_template_stems if parent else set()

    templates_in_nodes = collect_uploaded_model_templates(node_paths)
    if not templates_in_nodes:
        return

    uploaded_hoc_stems = {p.stem for p in hoc_paths}
    node_template_stems = _template_stems(templates_in_nodes)

    missing_hoc = node_template_stems - uploaded_hoc_stems - parent_hoc_stems
    if missing_hoc:
        msg = (
            f"model_template(s) {sorted(missing_hoc)} in the uploaded nodes files have no"
            " matching HOC file, neither uploaded nor present in the parent circuit"
        )
        raise ValueError(msg)

    unused_hoc = uploaded_hoc_stems - node_template_stems - parent_template_stems
    if unused_hoc:
        msg = (
            f"Uploaded HOC file(s) {sorted(unused_hoc)} are not referenced by any model_template,"
            " neither in the uploaded nodes files nor in the parent circuit"
        )
        raise ValueError(msg)


def run_cross_validations(
    hoc_paths: list[Path],
    mod_paths: list[Path],
    node_paths: list[Path],
    parent: ParentCircuitContext | None = None,
) -> list[str]:
    """Run cross-file validations and return collected error messages."""
    errors: list[str] = []
    if hoc_paths:
        try:
            validate_hoc_mechanisms(
                hoc_paths, mod_paths, parent.mechanism_suffixes if parent else None
            )
        except HocValidationError as e:
            errors.append(f"hoc/mod cross-check: {e}")
    if node_paths and hoc_paths and not errors:
        try:
            validate_nodes_hoc_consistency(node_paths, hoc_paths, parent)
        except ValueError as e:
            errors.append(f"nodes/hoc cross-check: {e}")
    if mod_paths and parent is not None:
        synapse_errors = validate_new_mod_not_synapse(mod_paths, parent.mechanism_filenames)
        errors.extend(synapse_errors)
    return errors


def validate_new_mod_not_synapse(
    mod_paths: list[Path], parent_mechanism_names: set[str]
) -> list[str]:
    """Reject new MOD files that are synapse mechanisms (contain NET_RECEIVE).

    Modification of existing MODs (same name as parent) is always allowed.
    New MODs are only allowed if they are ion channels (no NET_RECEIVE).
    """
    errors: list[str] = []
    for path in mod_paths:
        # Check if this MOD name already exists in the parent
        stem = path.stem
        if stem in parent_mechanism_names:
            continue  # modification of existing MOD — allowed
        # New MOD — check for NET_RECEIVE
        content = path.read_text(encoding="utf-8", errors="replace")
        if "NET_RECEIVE" in content:
            errors.append(
                f"mechanisms: '{path.name}' is a new synapse mechanism (contains NET_RECEIVE). "
                f"New synapse mechanisms are not supported — only ion channel MODs can be added."
            )
    return errors


def collect_parent_node_facts(
    circuit: SnapCircuit,
) -> tuple[set[str], set[str], set[str], set[str]]:
    """Collect mechanism, HOC, and model_template names from each node population.

    Returns (mechanism_suffixes, mechanism_filenames, hoc_stems, template_stems).
    Suffixes are parsed from each .mod's ``SUFFIX`` declaration (what HOC ``insert``
    references); filenames are the .mod stems (used for the modification check). These
    differ whenever a mod's filename != its SUFFIX.
    """
    mechanism_suffixes: set[str] = set()
    mechanism_filenames: set[str] = set()
    hoc_stems: set[str] = set()
    template_stems: set[str] = set()

    for pop_name in circuit.nodes.population_names:
        pop = circuit.nodes[pop_name]

        mech_dir_str = pop.config.get("mechanisms_dir")
        if mech_dir_str and Path(mech_dir_str).is_dir():
            mod_paths = list(Path(mech_dir_str).glob("*.mod"))
            mechanism_filenames |= {p.stem for p in mod_paths}
            mechanism_suffixes |= extract_mod_mechanism_names(mod_paths)

        hoc_dir_str = pop.config.get("biophysical_neuron_models_dir")
        if hoc_dir_str and Path(hoc_dir_str).is_dir():
            hoc_stems |= {p.stem for p in Path(hoc_dir_str).glob("*.hoc")}

        if "model_template" in pop.property_names:
            template_stems |= _template_stems(pop.property_values("model_template"))

    return mechanism_suffixes, mechanism_filenames, hoc_stems, template_stems


def get_parent_context(client: Client, parent: models.Circuit) -> ParentCircuitContext:
    """Stage the parent circuit once and read what the cross-checks need via SNAP."""
    with tempfile.TemporaryDirectory() as ptmp:
        config_path = stage_circuit(client, model=parent, output_dir=Path(ptmp))
        circuit = SnapCircuit(str(config_path))
        mechanism_suffixes, mechanism_filenames, hoc_stems, template_stems = (
            collect_parent_node_facts(circuit)
        )

        if not mechanism_filenames:
            # Fallback for circuits predating per-population "mechanisms_dir"
            fallback_mods = list(Path(ptmp).rglob("*.mod"))
            mechanism_filenames = {p.stem for p in fallback_mods}
            mechanism_suffixes = extract_mod_mechanism_names(fallback_mods)

        return ParentCircuitContext(
            mechanism_suffixes=mechanism_suffixes,
            mechanism_filenames=mechanism_filenames,
            hoc_stems=hoc_stems,
            model_template_stems=template_stems,
        )


class ParentCircuitNotActiveError(ValueError):
    """Raised when the parent circuit is not ``active`` and therefore cannot be customized."""


def check_parent_circuit(parent: models.Circuit) -> tuple[models.BrainRegion, models.Subject]:
    """Check that a circuit can be used as the parent of a customization.

    Returns:
        The parent's brain region and subject, which the customized circuit inherits.

    Raises:
        ParentCircuitNotActiveError: If the parent's lifecycle status is not ``active``.
        ValueError: If the parent has no brain region or subject for the child to inherit.
    """
    if parent.lifecycle_status != EntityLifecycleStatus.active:
        msg = (
            f"Parent circuit must have lifecycle_status 'active' "
            f"(got '{parent.lifecycle_status}'). "
            "Only validated circuits can be customized."
        )
        raise ParentCircuitNotActiveError(msg)
    if parent.brain_region is None or parent.subject is None:
        msg = f"Parent circuit {parent.id} has no brain region or subject to inherit from."
        raise ValueError(msg)
    return parent.brain_region, parent.subject


def validate_overrides(
    client: Client,
    parent: models.Circuit,
    *,
    edge_overrides: list[Path] | None = None,
    emodel_overrides: list[Path] | None = None,
    mechanism_overrides: list[Path] | None = None,
    node_overrides: list[Path] | None = None,
    node_sets_override: Path | None = None,
) -> list[str]:
    """Run the Layer 1 checks on the override files and return all error messages.

    The per-file checks run first. The cross-file checks run only if those pass, and
    read the parent circuit only when HOC or MOD files are given.

    Args:
        client: EntitySDK client, used to stage the parent for the cross-file checks.
        parent: The parent circuit entity.
        edge_overrides: Edge H5 files.
        emodel_overrides: HOC files.
        mechanism_overrides: MOD files.
        node_overrides: Node H5 files.
        node_sets_override: SONATA nodeset JSON file.

    Returns:
        Error messages, each prefixed with the file group. Empty if all checks pass.
    """
    errors: list[str] = []
    file_checks = (
        ("edges", edge_overrides, validate_edges),
        ("emodels", emodel_overrides, validate_hoc),
        ("mechanisms", mechanism_overrides, validate_mod),
        ("nodes", node_overrides, validate_nodes),
    )
    for label, paths, check in file_checks:
        if not paths:
            continue
        try:
            check(paths)
        except ValueError as e:
            errors.append(f"{label}: {e}")

    if node_sets_override:
        try:
            validate_node_sets(node_sets_override)
        except NodeSetsValidationError as e:
            errors.append(f"node_sets: {e}")

    if errors:
        return errors

    parent_context = (
        get_parent_context(client, parent) if (mechanism_overrides or emodel_overrides) else None
    )
    return run_cross_validations(
        emodel_overrides or [], mechanism_overrides or [], node_overrides or [], parent_context
    )
