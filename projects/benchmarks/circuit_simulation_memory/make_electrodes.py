"""Write a synthetic LFP electrodes file for the cells of a run.

    python make_electrodes.py <simulation_config.json> <n_electrodes> <out.h5>

The cells are created with neurodamus (no synapses), and their segments counted as
``CompartmentMapping.register_mapping`` walks them (BaseCell.SECTION_TYPES, every segment of
every section). The file has the layout ``LFPFileReader`` reads:

    <population>/node_ids, <population>/offsets, electrodes/<population>/scaling_factors

with one row per segment and one column per electrode. A production file covers every cell of
the circuit; neurodamus reads the rows of its own cells only, so a file of the simulated cells
gives the same memory.
"""

import json
import sys
from pathlib import Path

import h5py
import numpy as np


def segment_counts(config_path):
    from neurodamus.core.configuration import SimConfig  # noqa: F401
    from neurodamus.metype import BaseCell
    from neurodamus.node import Node

    node = Node(config_path, {"disable_reports": True})
    node.load_targets()
    node.compute_load_balance()
    node.create_cells()
    manager = node._circuits.global_manager
    counts, population = {}, None
    for gid in manager.getGidListForProcessor():
        cell = manager.get_cell(gid)
        population, offset = manager.getPopulationInfo(gid)
        n = 0
        for _, sec_list in BaseCell.SECTION_TYPES:
            for sec in getattr(cell._cellref, sec_list, None) or []:
                n += sum(1 for _ in sec)
        counts[int(gid - offset)] = n
    return population, counts


def main():
    config_path, n_electrodes, out = sys.argv[1], int(sys.argv[2]), Path(sys.argv[3])
    population, counts = segment_counts(config_path)
    ids = np.array(sorted(counts), dtype=np.uint64)
    offsets = np.concatenate([[0], np.cumsum([counts[int(i)] for i in ids])]).astype(np.uint64)
    rng = np.random.default_rng(0)
    with h5py.File(out, "w") as f:
        f.create_dataset(
            f"electrodes/{population}/scaling_factors",
            data=rng.normal(size=(int(offsets[-1]), n_electrodes)),
        )
        g = f.create_group(population)
        g.create_dataset("node_ids", data=ids)
        g.create_dataset("offsets", data=offsets)
    print(
        json.dumps(
            {
                "cells": len(ids),
                "segments": int(offsets[-1]),
                "electrodes": n_electrodes,
                "file_MB": round(out.stat().st_size / 2**20, 1),
            }
        )
    )


if __name__ == "__main__":
    main()
