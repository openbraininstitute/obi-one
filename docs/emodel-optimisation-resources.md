---
tags:
  - build-single-neuron-model
---

# E-model Optimisation Resources

An e-model optimisation runs on one exclusive cluster node (an `hpc7a.96xlarge`, 192 cores without hyperthreading). The optimiser evaluates `offspring_size` candidate models per generation, and the candidates are independent of each other, so they are the unit of parallelism.

`run_optimization_pipeline` (`obi_one/scientific/tasks/emodel_building/task2_emodel_optimization/task.py`) evaluates them with a BluePyEModel `NestedPool` of `min(offspring_size, available CPUs)` processes (`determine_core_count` in `obi_one/scientific/tasks/emodel_building/utils.py`). Available CPUs come from the process's CPU affinity mask, so a Slurm or cpuset CPU binding is respected. A CPU quota (cgroup `cpu.max`, Docker `--cpus`, a Kubernetes CPU limit) does not change the mask and is not taken into account. The pool's workers are non-daemonic because BluePyOpt runs every protocol in a child process, which a plain `multiprocessing.Pool` does not allow. Plotting and export handle only the final models and stay serial.

Because every protocol runs in its own child process, a worker never builds a cell itself and keeps no NEURON state between candidates. Which worker evaluates which candidate therefore does not change the scores, and a run with a given seed gives the same result as before.

Each generation therefore takes about as long as its slowest candidate rather than the sum of all candidates. Before this, candidates ran one after another on one core: with `offspring_size=20` and `max_ngen=50`, a run took 41–44 h at ~2.5 min per candidate while the node's CPU use stayed at ~0.6 % (openbraininstitute/prod-build-emodel#241).

A candidate is not one simulation: it runs the RMP and Rin protocols, the holding-current and threshold-current bisection searches (up to 8 and 11 runs), then each target protocol, and every run rebuilds the cell from the morphology file. Very densely sampled morphologies, such as skeletonised MICrONS cells with ~200k points, add ~1.5 s per build; resampling them to ~1 µm cuts that to ~0.13 s without changing the compartment count.
