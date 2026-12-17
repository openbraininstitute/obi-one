# Spike file replay

`SpikeFileStimulus` ("Spike file replay (efferent)") replays the spikes of a SONATA spike file uploaded to entitycore as a `SpikeReportFile` of the simulated circuit, instead of generating spikes. The populations of the file are the source, so the block has no source neuron set.
The spikes from "Time window start" (included) to "Time window end" (excluded, unset means up to the last spike) are shifted so that the window starts at each timestamp (plus its offset), and replayed once per timestamp. For example, a window from 400 to 800 ms with timestamps every 500 ms from 500 ms replays the spikes between 500 and 900 ms, then again between 1000 and 1400 ms.

At generation, the block downloads the file and writes the replayed spikes to the simulation's own spike file, uploaded as `replay_spikes` like the spike files of the other spike stimuli. Spikes that would be replayed after the end of the simulation are left out. It refuses, with a validation error:

- a spike file uploaded for another circuit, or without exactly one uploaded `spike_report` asset,
- a file that isn't a plain SONATA spike file: not HDF5, populations without 1-D integer `node_ids` and float `timestamps` of the same length, times that aren't finite or not in `ms` (no `units` attribute means `ms`), or data stored in other files (external links, virtual datasets, external storage), which could make the generation read other files of the host,
- a window end not after its start (refused when the config is built), no timestamp within the simulation, no spikes in the window before the end of the simulation, or repeats that reach the next timestamp,
- populations that aren't node populations of the circuit, node ids outside their population, or populations without edges to the target (when the edges are staged),
- more than `MAX_POISSON_SPIKE_LIMIT` (5 million) replayed spikes, as for the other spike stimuli. The count stored on the `SpikeReportFile` is client-supplied metadata, so it only lets a file that is over the limit be refused before the download; the spikes read are counted again, and the reading stops at the first chunk over the limit,
- a spike file over `MAX_SPIKE_FILE_SIZE_BYTES` (1 GiB) or declaring more than `MAX_SPIKE_FILE_ROWS` (100 million) spikes, checked before it is read.

It is offered wherever spike stimuli are: NEURON circuit and synaptome, Brian2 and NEST simulations.

To register a spike file, `read_spike_report_metadata` (`obi_one/scientific/library/spike_files.py`) reads the metadata entitysdk's `register_spike_report_file` takes, in one pass over the file: the spikes and spiking nodes of each population, and the first and last spike. The example `examples/obi_one/scientific/tasks/generate_simulations/NEURON/circuit/entitysdk_spike_file_simulation.ipynb` writes a spike file, registers it and generates a simulation that replays it.
