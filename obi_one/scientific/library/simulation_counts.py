"""Count the synapses, replayed synapses and replay spikes recorded on a Simulation.

See docs/circuit-simulation-resources.md.
"""

from collections.abc import Iterable
from pathlib import Path

import h5py
import libsonata
import numpy as np
from entitysdk.client import Client
from pydantic import BaseModel, ConfigDict

from obi_one.db_sdk.circuit import circuit_file_opener
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.circuit_staging import SONATA_CIRCUIT_ASSET_SELECTION
from obi_one.scientific.library.circuit_synapses import CircuitSynapses, worst_case_share
from obi_one.scientific.library.constants import SONATA

CHUNK = 1_000_000


class ReplayCounts(BaseModel):
    """Sources and spikes found in a simulation's replay spike files.

    Attributes:
        sources: Number of distinct spiking nodes, by population.
        spikes: Total number of spikes in all the files.
    """

    model_config = ConfigDict(frozen=True)

    sources: dict[str, int] = {}
    spikes: int = 0


def count_replay(spike_files: Iterable[Path], population_sizes: dict[str, int]) -> ReplayCounts:
    """Count the spiking nodes and the spikes in SONATA spike files, reading them in chunks.

    Args:
        spike_files: Spike files of the replay inputs.
        population_sizes: Number of nodes in each population of the circuit.
    """
    masks: dict[str, np.ndarray] = {}
    spikes = 0
    for path in spike_files:
        with h5py.File(path, "r") as f:
            for population, group in f.get("spikes", {}).items():
                node_ids = group["node_ids"]
                spikes += node_ids.shape[0]
                size = population_sizes.get(population)
                if size is None:
                    continue
                mask = masks.setdefault(population, np.zeros(size, dtype=bool))
                for start in range(0, node_ids.shape[0], CHUNK):
                    ids = node_ids[start : start + CHUNK].astype(np.int64)
                    mask[ids[(ids >= 0) & (ids < size)]] = True
    return ReplayCounts(
        sources={population: int(mask.sum()) for population, mask in masks.items()},
        spikes=spikes,
    )


def replayed_synapses(
    synapses_by_source: dict[str, float],
    replayed_sources: dict[str, int],
    population_sizes: dict[str, int],
) -> int:
    """Estimate the synapses with a spiking source, from each source's share of spiking nodes."""
    return round(
        sum(
            synapses * worst_case_share(replayed_sources.get(source, 0), size)
            for source, synapses in synapses_by_source.items()
            if (size := population_sizes.get(source))
        )
    )


def replay_spike_files(sonata_config: dict, directory: Path) -> list[Path]:
    """Return the spike files of the replay inputs in a SONATA simulation config."""
    return [
        Path(directory, config["spike_file"])
        for config in sonata_config.get("inputs", {}).values()
        if config.get("module") == SONATA.SPIKE_STIMULUS_MODULE and config.get("spike_file")
    ]


def _circuit_synapses(
    db_client: Client,
    circuit: CircuitFromID,
    staged: Circuit,
    config: libsonata.CircuitConfig,
    synapses_file: Path | None,
) -> CircuitSynapses:
    if synapses_file is not None and synapses_file.exists():
        return CircuitSynapses.load(synapses_file)
    open_edges_file = None
    if not staged.has_staged_edges:
        entity = circuit.entity(db_client)
        open_edges_file = circuit_file_opener(
            db_client,
            entity_id=entity.id,
            asset=db_client.select_assets(entity, SONATA_CIRCUIT_ASSET_SELECTION).one(),
            dest_dir=Path(staged.path).parent.resolve(),
        )
    synapses = CircuitSynapses.from_circuit_config(config, open_edges_file)
    if synapses_file is not None:
        synapses.save(synapses_file)
    return synapses


def count_simulation(
    db_client: Client,
    circuit: CircuitFromID,
    staged: Circuit,
    node_ids: dict[str, list[int]],
    spike_files: list[Path],
    synapses_file: Path | None = None,
) -> tuple[int, int, int]:
    """Count the synapses onto the simulated cells, those with a replayed source, and the spikes.

    Args:
        db_client: Client of the entitycore the circuit is in.
        circuit: The circuit simulated.
        staged: The circuit as staged for generation, with or without its edge files.
        node_ids: The simulated cells, by population.
        spike_files: The spike files of the simulation's replay inputs.
        synapses_file: Where the synapses per cell of the circuit are kept for the next
            simulations of the campaign: loaded if it exists, written otherwise.

    Returns:
        ``number_synapses``, ``number_synapses_in_replay`` and ``number_spikes_in_replay``.
    """
    config = libsonata.CircuitConfig.from_file(staged.path)
    synapses = _circuit_synapses(db_client, circuit, staged, config, synapses_file)
    by_source = synapses.count_by_source(node_ids)
    if not spike_files:
        return round(sum(by_source.values())), 0, 0
    sizes = {pop: config.node_population(pop).size for pop in config.node_populations}
    replay = count_replay(spike_files, sizes)
    return (
        round(sum(by_source.values())),
        replayed_synapses(by_source, replay.sources, sizes),
        replay.spikes,
    )
