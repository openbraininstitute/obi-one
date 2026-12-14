# Poisson spike stimuli

Two spike stimuli send Poisson spike trains from every neuron in the source neuron set: `PoissonSpikeStimulus` ("Poisson spikes (efferent)") at a constant frequency, and `SinusoidalPoissonSpikeStimulus` ("Sinusoidal Poisson spikes (efferent)") at a rate that oscillates between a minimum and a maximum.
Each timestamp (plus its offset) opens a window of "Duration" milliseconds, and every source neuron spikes independently in each window.
Both are offered wherever spike stimuli are: NEURON circuit, Brian2 and NEST simulations.

## How the spikes are drawn

For each window, every source neuron's spike count is drawn from a Poisson distribution with mean rate × duration, and that many spikes are placed uniformly at random in `[start, start + duration)`.
This is the same process as summing exponential inter-spike intervals, drawn for all neurons at once.
The sinusoidal stimulus draws spikes at its maximum rate and keeps each one with probability λ(t) / maximum rate, where λ(t) is the sinusoidal rate and t is measured from the start of the spike's window, so the phase restarts in every window.

## Random seed

The same "Random seed" always gives the same spikes.
The spikes it gives changed when generation was vectorised: re-running a campaign saved before that change, with the same seed, gives different spike trains with the same statistics.

## Order of spikes

The spike file is always sorted by time.
Each neuron's spike list is sorted when the windows do not overlap; when they do, it holds the spikes of each window in turn.
