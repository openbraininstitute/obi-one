"""Compute the synapse and replay counts recorded on a Simulation.

See docs/circuit-simulation-resources.md.
"""

from pathlib import Path

import libsonata
from entitysdk.client import Client
from pydantic import BaseModel, ConfigDict

from obi_one.db_sdk.circuit import circuit_file_opener
from obi_one.scientific.from_id.circuit_from_id import CircuitFromID
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.circuit_staging import SONATA_CIRCUIT_ASSET_SELECTION
from obi_one.scientific.library.circuit_synapses import (
    count_synapses_by_source,
    load_synapses_per_cell,
    read_synapses_per_cell,
    save_synapses_per_cell,
)
from obi_one.scientific.library.constants import SONATA
from obi_one.scientific.library.replay_inputs import count_replay, replayed_synapses


class SimulationCounts(BaseModel):
    """The counts the estimator sizes a simulation from; 0 is not counted."""

    model_config = ConfigDict(frozen=True)

    number_synapses: int = 0
    number_synapses_in_replay: int = 0
    number_spikes_in_replay: int = 0


def replay_spike_files(sonata_config: dict, directory: Path) -> list[Path]:
    """Return the spike files of the replay inputs in a SONATA simulation config."""
    return [
        Path(directory, config["spike_file"])
        for config in sonata_config.get("inputs", {}).values()
        if config.get("module") == SONATA.SPIKE_STIMULUS_MODULE and config.get("spike_file")
    ]


def simulation_synapse_counts(
    db_client: Client,
    circuit: CircuitFromID,
    staged: Circuit,
    node_ids: dict[str, list[int]],
    spike_files: list[Path],
    synapses_file: Path | None = None,
) -> SimulationCounts:
    """Count the synapses onto the simulated cells, those with a replayed source, and the spikes.

    Args:
        db_client: Client of the entitycore the circuit is in.
        circuit: The circuit simulated.
        staged: The circuit as staged for generation, with or without its edge files.
        node_ids: The simulated cells, by population.
        spike_files: The spike files of the simulation's replay inputs.
        synapses_file: Where the synapses per cell of the circuit are kept for the next
            simulations of the campaign: loaded if it exists, written otherwise.
    """
    if synapses_file is not None and synapses_file.exists():
        synapses = load_synapses_per_cell(synapses_file)
    else:
        open_edges_file = None
        if not staged.has_staged_edges:
            entity = circuit.entity(db_client)
            open_edges_file = circuit_file_opener(
                db_client,
                entity_id=entity.id,
                asset=db_client.select_assets(entity, SONATA_CIRCUIT_ASSET_SELECTION).one(),
                dest_dir=Path(staged.path).parent.resolve(),
            )
        synapses = read_synapses_per_cell(staged.path, open_edges_file)
        if synapses_file is not None:
            save_synapses_per_cell(synapses_file, synapses)

    by_source = count_synapses_by_source(synapses, node_ids)
    replayed, spikes = 0, 0
    if spike_files:
        config = libsonata.CircuitConfig.from_file(staged.path)
        sizes = {pop: config.node_population(pop).size for pop in config.node_populations}
        replay = count_replay(spike_files, sizes)
        replayed, spikes = replayed_synapses(by_source, replay.sources, sizes), replay.spikes
    return SimulationCounts(
        number_synapses=round(sum(by_source.values())),
        number_synapses_in_replay=replayed,
        number_spikes_in_replay=spikes,
    )
