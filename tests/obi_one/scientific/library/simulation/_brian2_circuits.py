"""A Brian2 circuit with a `virtual` population, as the `sonata_brian2` spec describes.

The circuit has a `brian2_point` population, `cortex` (2 neurons), and a `virtual` one, `thalamus`
(2 nodes), which projects one-to-one onto it. Its layout follows a simplified circuit:

* the neuron template takes `tau` per node, from `/0/dynamics_params/tau`;
* the projection's synapse template names `w` and `delay` in `dynamics_params`, read from
  `/0/dynamics_params/w` and `/0/delay`, so each edge has its own delay;
* the recurrent edge, cortex 1 to cortex 0, uses the older `dynamics` key and `/0/w`, which the
  runner still reads.

The neurons are normalised LIFs, firing at 1 V and resetting to 0 V. Started at 0.5 V, a thalamic
spike's 0.6 V makes a cortical neuron fire once its edge delivers it.
"""

import json
from pathlib import Path

import h5py
import libsonata
import numpy as np

POINT = "cortex"
VIRTUAL = "thalamus"
PROJECTION = f"{VIRTUAL}__{POINT}__brian2_synapse"
RECURRENT = f"{POINT}__{POINT}__brian2_synapse"

TAU_MS = np.array([1000.0, 2000.0])
PROJECTION_DELAY_MS = np.array([2.0, 0.5])
PROJECTION_WEIGHT_MV = 600.0
V_INIT_MV = 500.0
DT_MS = 0.1

NEURON_TEMPLATE = {
    "params": {
        "model": [
            "dv/dt = (I_inj * R_membrane - v) / tau : volt",
            "I_inj : amp",
            "tau : second (constant)",
        ],
        "method": "linear",
        "threshold": "v > 1*volt",
        "reset": "v = 0*volt",
        "refractory": "0*ms",
    },
    "namespace": {"R_membrane": [1, "ohm"]},
    "dynamics_params": {"tau": "ms"},
}
PROJECTION_TEMPLATE = {
    "params": {"model": "w : volt", "on_pre": "v += w"},
    "dynamics_params": {"w": "mV", "delay": "ms"},
}
RECURRENT_TEMPLATE = {
    "params": {"model": "w : volt", "on_pre": "v += w", "delay": [0, "ms"]},
    "dynamics": {"w": "mV"},
}


def _write_nodes(path: Path) -> None:
    string = h5py.string_dtype()
    with h5py.File(path, "w") as h5:
        point = h5.create_group(f"/nodes/{POINT}")
        point.create_dataset("node_type_id", data=[-1, -1])
        point.create_dataset("0/model_type", data=["point_neuron"] * 2, dtype=string)
        point.create_dataset("0/model_template", data=["json:lif"] * 2, dtype=string)
        point.create_dataset("0/dynamics_params/tau", data=TAU_MS)

        virtual = h5.create_group(f"/nodes/{VIRTUAL}")
        virtual.create_dataset("node_type_id", data=[-1, -1])
        virtual.create_dataset("0/model_type", data=["virtual"] * 2, dtype=string)


def _write_edges(path: Path) -> None:
    string = h5py.string_dtype()
    with h5py.File(path, "w") as h5:
        projection = h5.create_group(f"/edges/{PROJECTION}")
        projection.create_dataset("source_node_id", data=[0, 1], dtype=np.uint64)
        projection.create_dataset("target_node_id", data=[0, 1], dtype=np.uint64)
        projection["source_node_id"].attrs["node_population"] = VIRTUAL
        projection["target_node_id"].attrs["node_population"] = POINT
        projection.create_dataset("edge_type_id", data=[-1, -1])
        projection.create_dataset("0/model_template", data=["json:synapse"] * 2, dtype=string)
        projection.create_dataset(
            "0/dynamics_params/w", data=[PROJECTION_WEIGHT_MV] * 2, dtype=np.float32
        )
        projection.create_dataset("0/delay", data=PROJECTION_DELAY_MS, dtype=np.float32)

        recurrent = h5.create_group(f"/edges/{RECURRENT}")
        recurrent.create_dataset("source_node_id", data=[1], dtype=np.uint64)
        recurrent.create_dataset("target_node_id", data=[0], dtype=np.uint64)
        recurrent["source_node_id"].attrs["node_population"] = POINT
        recurrent["target_node_id"].attrs["node_population"] = POINT
        recurrent.create_dataset("edge_type_id", data=[-1])
        recurrent.create_dataset("0/model_template", data=["json:synapse"], dtype=string)
        recurrent.create_dataset("0/w", data=[10.0], dtype=np.float32)

    for name, source_count, target_count in ((PROJECTION, 2, 2), (RECURRENT, 2, 2)):
        libsonata.EdgePopulation.write_indices(
            str(path), name, source_node_count=source_count, target_node_count=target_count
        )


def _write_json(path: Path, content: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding="utf-8")


def write_brian2_virtual_circuit(circuit: Path) -> Path:
    """Write the circuit into the directory `circuit`; return its circuit config."""
    circuit.mkdir(parents=True)
    _write_nodes(circuit / "nodes.h5")
    _write_edges(circuit / "edges.h5")
    _write_json(circuit / "model_templates" / POINT / "lif.json", NEURON_TEMPLATE)
    _write_json(circuit / "model_templates" / PROJECTION / "synapse.json", PROJECTION_TEMPLATE)
    _write_json(circuit / "model_templates" / RECURRENT / "synapse.json", RECURRENT_TEMPLATE)
    _write_json(
        circuit / "node_sets.json",
        {
            "All": [POINT],
            POINT: {"population": POINT},
            VIRTUAL: {"population": VIRTUAL},
            "first": {"population": POINT, "node_id": [0]},
            "with_thalamus": [POINT, VIRTUAL],
        },
    )

    def models_dir(population: str) -> dict:
        return {"point_neuron_models_dir": f"$BASE_DIR/model_templates/{population}"}

    _write_json(
        circuit / "circuit_config.json",
        {
            "manifest": {"$BASE_DIR": "."},
            "target_simulator": "Brian2",
            "node_sets_file": "$BASE_DIR/node_sets.json",
            "networks": {
                "nodes": [
                    {
                        "nodes_file": "$BASE_DIR/nodes.h5",
                        "populations": {
                            POINT: {"type": "brian2_point", **models_dir(POINT)},
                            VIRTUAL: {"type": "virtual"},
                        },
                    }
                ],
                "edges": [
                    {
                        "edges_file": "$BASE_DIR/edges.h5",
                        "populations": {
                            PROJECTION: {"type": "brian2_synapse", **models_dir(PROJECTION)},
                            RECURRENT: {"type": "brian2_synapse", **models_dir(RECURRENT)},
                        },
                    }
                ],
            },
        },
    )
    return circuit / "circuit_config.json"


# A circuit with two `brian2_point` populations, `cortex_a` (2 neurons) and `cortex_b` (1), and a
# `virtual` one, `input` (1 node), with the same neurons and synapse template as above:
#
# * `input` 0 projects onto `cortex_a` 0 (1 ms) and `cortex_b` 0 (2 ms), each strong enough to
#   make its target fire;
# * `cortex_b` 0 projects onto `cortex_a` 1 (0.5 ms), strong enough too;
# * `cortex_a` 1 projects onto `cortex_a` 0 and `cortex_a` 0 onto `cortex_b` 0, both weak.
#
# So a spike of `input` at 1 ms makes `cortex_a` 0 fire at about 2 ms, `cortex_b` 0 at about 3 ms,
# and `cortex_a` 1 at about 3.5 ms.
POINT_A = "cortex_a"
POINT_B = "cortex_b"
INPUT = "input"
STRONG_MV = 600.0
WEAK_MV = 10.0
# (source, target, source ids, target ids, weights in mV, delays in ms)
TWO_POINT_EDGES = (
    (INPUT, POINT_A, [0], [0], [STRONG_MV], [1.0]),
    (INPUT, POINT_B, [0], [0], [STRONG_MV], [2.0]),
    (POINT_B, POINT_A, [0], [1], [STRONG_MV], [0.5]),
    (POINT_A, POINT_A, [1], [0], [WEAK_MV], [0.5]),
    (POINT_A, POINT_B, [0], [0], [WEAK_MV], [0.5]),
)
TWO_POINT_SIZES = {POINT_A: 2, POINT_B: 1, INPUT: 1}


def edge_population_name(source: str, target: str) -> str:
    return f"{source}__{target}__brian2_synapse"


def write_brian2_two_point_circuit(circuit: Path) -> Path:
    """Write the two-point-population circuit into `circuit`; return its circuit config."""
    circuit.mkdir(parents=True)
    string = h5py.string_dtype()
    with h5py.File(circuit / "nodes.h5", "w") as h5:
        for name in (POINT_A, POINT_B):
            size = TWO_POINT_SIZES[name]
            population = h5.create_group(f"/nodes/{name}")
            population.create_dataset("node_type_id", data=[-1] * size)
            population.create_dataset("0/model_type", data=["point_neuron"] * size, dtype=string)
            population.create_dataset("0/model_template", data=["json:lif"] * size, dtype=string)
            population.create_dataset("0/dynamics_params/tau", data=[1000.0] * size)
        virtual = h5.create_group(f"/nodes/{INPUT}")
        virtual.create_dataset("node_type_id", data=[-1])
        virtual.create_dataset("0/model_type", data=["virtual"], dtype=string)

    with h5py.File(circuit / "edges.h5", "w") as h5:
        for source, target, sources, targets, weights, delays in TWO_POINT_EDGES:
            population = h5.create_group(f"/edges/{edge_population_name(source, target)}")
            population.create_dataset("source_node_id", data=sources, dtype=np.uint64)
            population.create_dataset("target_node_id", data=targets, dtype=np.uint64)
            population["source_node_id"].attrs["node_population"] = source
            population["target_node_id"].attrs["node_population"] = target
            population.create_dataset("edge_type_id", data=[-1] * len(sources))
            population.create_dataset(
                "0/model_template", data=["json:synapse"] * len(sources), dtype=string
            )
            population.create_dataset("0/dynamics_params/w", data=weights, dtype=np.float32)
            population.create_dataset("0/delay", data=delays, dtype=np.float32)
    for source, target, *_ in TWO_POINT_EDGES:
        libsonata.EdgePopulation.write_indices(
            str(circuit / "edges.h5"),
            edge_population_name(source, target),
            source_node_count=TWO_POINT_SIZES[source],
            target_node_count=TWO_POINT_SIZES[target],
        )

    _write_json(circuit / "model_templates" / "lif.json", NEURON_TEMPLATE)
    _write_json(circuit / "model_templates" / "synapse.json", PROJECTION_TEMPLATE)
    _write_json(
        circuit / "node_sets.json",
        {
            "All": [POINT_A, POINT_B],
            POINT_A: {"population": POINT_A},
            POINT_B: {"population": POINT_B},
            INPUT: {"population": INPUT},
        },
    )
    models_dir = {"point_neuron_models_dir": "$BASE_DIR/model_templates"}
    _write_json(
        circuit / "circuit_config.json",
        {
            "manifest": {"$BASE_DIR": "."},
            "target_simulator": "Brian2",
            "node_sets_file": "$BASE_DIR/node_sets.json",
            "networks": {
                "nodes": [
                    {
                        "nodes_file": "$BASE_DIR/nodes.h5",
                        "populations": {
                            POINT_A: {"type": "brian2_point", **models_dir},
                            POINT_B: {"type": "brian2_point", **models_dir},
                            INPUT: {"type": "virtual"},
                        },
                    }
                ],
                "edges": [
                    {
                        "edges_file": "$BASE_DIR/edges.h5",
                        "populations": {
                            edge_population_name(source, target): {
                                "type": "brian2_synapse",
                                **models_dir,
                            }
                            for source, target, *_ in TWO_POINT_EDGES
                        },
                    }
                ],
            },
        },
    )
    return circuit / "circuit_config.json"
