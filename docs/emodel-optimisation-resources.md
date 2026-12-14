---
tags:
  - build-single-neuron-model
---

# E-model Optimisation Resources

An e-model optimisation runs on one exclusive cluster node (an `hpc7a.96xlarge`, 192 cores without hyperthreading). The optimiser evaluates `offspring_size` candidate models per generation, and the candidates are independent of each other, so they are the unit of parallelism.

`run_optimization_pipeline` (`obi_one/scientific/tasks/emodel_building/task2_emodel_optimization/task.py`) evaluates them with a `ProcessPoolExecutor` of `min(offspring_size, available CPUs)` processes (`determine_core_count` in `obi_one/scientific/tasks/emodel_building/utils.py`). Available CPUs come from the process's CPU affinity mask, so a Slurm or cpuset CPU binding is respected. A CPU quota (cgroup `cpu.max`, Docker `--cpus`, a Kubernetes CPU limit) does not change the mask and is not taken into account. Its workers are not daemonic, which they must not be: BluePyOpt runs every protocol in a child process of the worker. If a worker dies (OOM kill, a segfault in a C extension), the executor raises `BrokenProcessPool` and stops the other workers, so the job fails instead of hanging; a `multiprocessing.Pool` would wait forever. Plotting and export handle only the final models and stay serial.

With IBEA and SO-CMA (the default), each generation therefore takes about as long as its slowest candidate rather than the sum of all candidates. MO-CMA gains noticeably less: about 2× instead of about 6× in a small test with 8 processes. Before this, candidates ran one after another on one core: with `offspring_size=20` and `max_ngen=50`, a run took 41–44 h at ~2.5 min per candidate (openbraininstitute/prod-build-emodel#241), and a later serial run kept the node at ~0.6 % CPU (EC2 CPU utilisation), i.e. one of its 192 cores.

Because every protocol runs in its own child process, a worker never builds a cell itself and keeps no NEURON state between candidates. Which worker evaluates which candidate therefore does not change the scores, and a run with a given seed gives the same result as before.

A candidate is not one simulation: it runs the RMP and Rin protocols, the holding-current and threshold-current bisection searches (up to 8 and 11 runs), then each target protocol, and every run rebuilds the cell from the morphology file. Very densely sampled morphologies, such as skeletonised MICrONS cells with ~200k points, add ~1.5 s per build; resampling them to ~1 µm cuts that to ~0.13 s without changing the compartment count.
