# Repeated synchronous spikes

Two spike stimuli send spikes from every neuron in the source neuron set at the same moments, a set number of times from each timestamp: `FrequencyRepeatingSynchronousSpikeStimulus` ("Repeated synchronous spikes (frequency)") spaces them by a frequency in Hz, and `IntervalRepeatingSynchronousSpikeStimulus` ("Repeated synchronous spikes (inter-spike interval)") by an interval in milliseconds.
The first spikes are sent at each timestamp (plus its offset), and "Repetitions" sets how many are sent from it.
Both are offered wherever spike stimuli are: NEURON circuit, Brian2 and NEST simulations.
One block may send at most 5,000,000 spikes (repetitions × timestamps × source neurons): unlike the Poisson stimuli, these spikes are held in memory before being written.
They also count towards a campaign's budget of replay spikes, described in [Poisson spike stimuli](poisson-spike-stimuli.md).
