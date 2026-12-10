"""Cells with gap junction corrections (SONATA extension, "Gap junction corrections").

A biophysical population can carry ``gj_g_pas`` and ``gj_holding_current`` in its
``dynamics_params``. The simulator applies them when the circuit's electrical edges are
instantiated; cells with NaN values have no correction.
"""

import numpy as np

from obi_one.scientific.library.circuit import Circuit

CORRECTION_PROPERTIES = ("@dynamics:gj_g_pas", "@dynamics:gj_holding_current")


def cells_with_gap_junction_corrections(circuit: Circuit) -> dict[str, set[int]]:
    """Return the node ids, per population, of the cells whose corrections apply.

    Simulation generation stages no edge files, so whether the circuit has electrical edges is
    read from the edge population types in its config.
    """
    sonata = circuit.sonata_circuit
    edge_types = {
        population.get("type")
        for edges in sonata.config["networks"].get("edges", [])
        for population in edges["populations"].values()
    }
    if "electrical" not in edge_types:
        return {}

    corrected = {}
    for name in sonata.nodes.population_names:
        nodes = sonata.nodes[name]
        properties = [prop for prop in CORRECTION_PROPERTIES if prop in nodes.property_names]
        if not properties:
            continue
        values = nodes.get(properties=properties)
        ids = values.index[np.isfinite(values.to_numpy(dtype=float)).any(axis=1)]
        if len(ids):
            corrected[name] = set(ids.tolist())
    return corrected
