# Poisson spike stimuli

Two spike stimuli send Poisson spike trains from every neuron in the source neuron set: `PoissonSpikeStimulus` ("Poisson spikes (efferent)") at a constant frequency, and `SinusoidalPoissonSpikeStimulus` ("Sinusoidal Poisson spikes (efferent)") at a rate that oscillates between a minimum and a maximum.
Each timestamp (plus its offset) opens a window of "Duration" milliseconds, and every source neuron spikes independently in each window.
Both are offered wherever spike stimuli are: NEURON circuit, Brian2 and NEST simulations.

## How the spikes are drawn

Time is cut into slices of at most about `MAX_SPIKES_PER_CHUNK` (500,000, in `obi_one/scientific/library/spike_trains.py`) expected spikes, counting every window open at once.
In each slice, every source neuron's spike count is drawn once from a Poisson distribution with mean rate × the total time of the windows open in the slice, and that many spikes are placed uniformly at random over those windows.
This is the same process as drawing each window separately, and as summing exponential inter-spike intervals, drawn for all neurons at once.
The sinusoidal stimulus draws spikes at its maximum rate and keeps each one with probability λ(t) / maximum rate, where λ(t) is the sinusoidal rate and t is measured from the start of the spike's window, so the phase restarts in every window.
Each slice is sorted by time and written to the spike file before the next slice is drawn, so memory use does not grow with the number of spikes.

## Spike limit

One block may generate at most 50,000,000 spikes (`MAX_POISSON_SPIKE_LIMIT`), counted as rate × duration × number of windows × number of source neurons, with the maximum rate for the sinusoidal stimulus.
A block over the limit fails when the simulations are generated; split the input into several blocks or shorten it to stay below.
The limit applies to every simulator.

A campaign generated from the platform also has a budget of 150,000,000 replay spikes (`MAX_CAMPAIGN_REPLAY_SPIKES`) over all its spike stimuli and simulations, since the simulations are generated and uploaded within one request that must finish in 300 s.
Poisson stimuli count their expected spikes as above, and other spike stimuli the spikes they send.
Poisson stimuli are counted before their spikes are drawn, other spike stimuli before their spikes are written, and a campaign over the budget fails with a config error, removing what it had registered.
Generating simulations with obi-one outside the platform has no campaign budget.

## Random seed

The same "Random seed" always gives the same spikes, for a given version of obi-one.
The spikes it gives changed when generation was vectorised, and again when it was split into slices written to the file one at a time: re-running a campaign saved before these changes, with the same seed, gives different spike trains with the same statistics.
The slice boundaries set the order of the random draws, so changing `MAX_SPIKES_PER_CHUNK` also changes the spikes a seed gives.

## Order of spikes

The spike file is always sorted by time.
Each neuron's spike list is sorted too, also when windows overlap.
