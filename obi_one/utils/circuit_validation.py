"""SONATA circuit validation utilities."""

import logging
from collections.abc import Collection
from pathlib import Path

import bluepysnap.circuit_validation as snap_circuit_validation
from bluepysnap.config import Parser
from bluepysnap.exceptions import BluepySnapValidationError

from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.circuit_constants import (
    ELECTRICAL_MODEL_NODE_PROPERTIES,
    SYNAPSE_PHYSIOLOGY_PROPERTIES,
)
from obi_one.utils.circuit import has_electrical_cell_models, has_synapse_physiology
from obi_one.utils.io import load_json

L = logging.getLogger(__name__)

# Properties to ignore in SNAP validation.
# TODO: Refine SNAP validation.
# https://github.com/openbraininstitute/prod-build-circuit/issues/49
IGNORE_EDGE_PROPERTIES: list[str] = [
    "afferent_surface_x",
    "afferent_surface_y",
    "afferent_surface_z",
    "spine_length",
    "afferent_section_type",
]


def _structural_ignore_properties(
    circuit_path: str | Path,
) -> tuple[list[str], list[str], list[str]]:
    """Return the edge and node properties to ignore, and the populations to check strictly.

    Synapse physiology properties are ignored when no edge population has them; electrical
    cell model properties are ignored when no node population has an e-model. NEST and Brian2
    point populations (bluepysnap's ``POINT_NEURON_TYPES``) are left out of that rule: they
    cannot run without a model template, so they are returned to be checked strictly, and
    their templates don't make the other populations strict. Falls back to strict validation
    (ignore nothing) if the circuit cannot be opened, so that SNAP reports the underlying
    problem instead of it being masked.
    """
    point_types = snap_circuit_validation.POINT_NEURON_TYPES
    try:
        c = Circuit(name="validation", path=str(circuit_path))
        ignore_edge = [] if has_synapse_physiology(c) else list(SYNAPSE_PHYSIOLOGY_PROPERTIES)
        ignore_node = (
            []
            if has_electrical_cell_models(c, skip_types=point_types)
            else list(ELECTRICAL_MODEL_NODE_PROPERTIES)
        )
        nodes = c.sonata_circuit.nodes
        point_populations = [
            name
            for name in nodes.population_names
            if nodes[name].type in point_types and nodes[name].size > 0
        ]
    except Exception as e:  # ruff: ignore[blind-except]
        L.warning(
            "Could not open %s to check circuit properties (%s); validating strictly",
            circuit_path,
            e,
        )
        return [], [], []
    return ignore_edge, ignore_node, point_populations


def _strict_node_errors(
    circuit_path: str | Path, populations: Collection[str]
) -> set[BluepySnapValidationError]:
    """Return SNAP's node checks of *populations*, with no property ignored.

    ``bluepysnap.circuit_validation.validate`` applies one ``ignore_node_properties`` list to
    every node population, so populations that must keep their model template are validated
    again on their own, as ``validate`` does for each population of the config.
    """
    config = Parser.parse(load_json(circuit_path), str(Path(circuit_path).parent))
    errors = set()
    for nodes_dict in config["networks"].get("nodes", []):
        selected = {
            name: population
            for name, population in nodes_dict.get("populations", {}).items()
            if name in populations
        }
        if selected and "nodes_file" in nodes_dict:
            errors.update(
                snap_circuit_validation.validate_nodes_dict(
                    {**nodes_dict, "populations": selected},
                    config.get("components", {}),
                    ignore_datatype_errors=False,
                    ignore_node_properties=(),
                )
            )
    return errors


def run_validation(
    circuit_path: str | Path,
    *,
    raise_on_error: bool = True,
) -> tuple[list[str], list[str]]:
    """Run SONATA circuit validation with OBI-specific ignore rules.

    Wraps ``bluepysnap.circuit_validation.validate`` and always applies
    ``IGNORE_EDGE_PROPERTIES``. For structural circuits, missing properties expected only on
    parameterized circuits are ignored: ``SYNAPSE_PHYSIOLOGY_PROPERTIES`` when there is no
    synapse physiology, and ``ELECTRICAL_MODEL_NODE_PROPERTIES`` when there are no electrical
    cell models. They are never ignored on NEST and Brian2 point populations, which cannot be
    simulated without a model template. Unlike calling SNAP directly with
    ``only_errors=True``, this collects both FATAL errors and WARNINGs.

    Args:
        circuit_path: Path to ``circuit_config.json``.
        raise_on_error: When True (default), raise ``ValueError`` if any FATAL
            errors are found. Callers that want to aggregate results (e.g. the
            async circuit validation task) should pass ``False``.

    Returns:
        ``(fatal_errors, warnings)`` as lists of string messages. Empty lists
        when validation is clean.
    """
    structural_edge_ignore, node_ignore, point_populations = _structural_ignore_properties(
        circuit_path
    )
    ignore_edge_properties = list(IGNORE_EDGE_PROPERTIES) + structural_edge_ignore

    errors = set(
        snap_circuit_validation.validate(
            str(circuit_path),
            skip_slow=False,
            only_errors=False,
            print_errors=False,
            ignore_edge_properties=ignore_edge_properties,
            ignore_node_properties=node_ignore,
        )
    )
    if node_ignore and point_populations:
        errors |= _strict_node_errors(circuit_path, point_populations)
    fatal_errors = [str(e) for e in errors if e.level == "FATAL"]
    warnings = [str(e) for e in errors if e.level == "WARNING"]

    if fatal_errors:
        L.warning("SONATA validation found %d fatal error(s)", len(fatal_errors))
        if raise_on_error:
            msg = f"Circuit validation error(s) found:\n{fatal_errors}"
            raise ValueError(msg)
        return fatal_errors, warnings

    if warnings:
        L.warning("SONATA validation found %d warning(s)", len(warnings))
    else:
        L.info("No SONATA validation errors found!")
    return fatal_errors, warnings
