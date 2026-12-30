---
tags:
  - circuit-simulation
---

# EM Synapse Mapping

The "Map synapse locations" task (`EMSynapseMappingTask`) maps the afferent synapses of an EM dataset onto one or more neurons and registers the result as a SONATA circuit. The circuit has a biophysical node population, a virtual population for the presynaptic partners, and chemical edge populations for the mapped synapses.

## Mechanisms

The circuit's `components.mechanisms_dir` is always `$BASE_DIR/mod`. The task stages the standard synaptic mechanisms `ProbAMPANMDA_EMS.mod` and `ProbGABAAB_EMS.mod` into that folder. For ME-model inputs, the folder also holds the e-model's intrinsic mechanisms. A mechanism file already in the folder is never overwritten.

## Synaptic physiology

The task writes synapse anatomy only: positions and pre/post node IDs. It writes no synaptic physiology, such as `conductance`, `u_syn`, `depression_time` or `facilitation_time`. The circuit can't be simulated as it is: Neurodamus fails with `AttributeError: Missing attribute depression_time in the SONATA edge file`.

To simulate it, first run Synapse parameterization (`SynapseParameterizationTask`) on the registered circuit, then simulate the parameterized circuit it registers.
