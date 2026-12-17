"""Run one neurodamus simulation inside the simulation image and measure its memory.

    python run_one.py <spec.json>

Run by ``memory_campaign.py run``, one container per run, with the image's environment
(``source /opt/obi/env-neocortex.sh``). The spec is a run of ``experiments.py`` plus the paths the
host adds: ``run_dir``, ``circuit_config``, ``population`` and ``mods`` (the mechanisms compiled
for the circuit in this image).

The simulation config is written as obi-one writes it, and launched as launch-system's
``helpers/run_simulation.py`` does: ``mpirun -n R special -mpi -python $NEURODAMUS_PYTHON/init.py``.

Memory, sampled every 0.1 s: the anonymous and shared memory of the container's cgroup (what the
OOM killer counts), and each rank's RSS, PSS and exact peak (VmHWM). Writes ``result.json`` in the
run directory and prints it on a line starting with ``RESULT``.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import h5py
import libsonata
import numpy as np

CONDITIONS = {
    "v_init": -80.0,
    "spike_location": "soma",
    "extracellular_calcium": 2.0,
    "mechanisms": {
        "ProbAMPANMDA_EMS": {"init_depleted": True, "minis_single_vesicle": True},
        "ProbGABAAB_EMS": {"init_depleted": True, "minis_single_vesicle": True},
    },
}


def write_spikes(path, population, node_ids, spikes_per_source, pattern, tstop, rng):
    if pattern == "sync":
        times = np.repeat(np.linspace(tstop * 0.1, tstop * 0.9, spikes_per_source), len(node_ids))
        ids = np.tile(node_ids, spikes_per_source)
    else:
        ids = np.repeat(node_ids, spikes_per_source)
        times = rng.uniform(0, tstop, len(ids))
    order = np.argsort(times, kind="stable")
    with h5py.File(path, "w") as f:
        group = f.create_group(f"spikes/{population}")
        group.attrs["sorting"] = np.array(2, dtype=np.uint8)  # by time
        group.create_dataset("timestamps", data=times[order]).attrs["units"] = "ms"
        group.create_dataset("node_ids", data=ids[order].astype(np.uint64))
    return int(len(ids))


def write_config(spec, out):
    circuit = libsonata.CircuitConfig.from_file(spec["circuit_config"])
    population = spec["population"]
    rng = np.random.default_rng(spec["seed"])
    total = circuit.node_population(population).size
    cells = np.sort(rng.choice(total, spec["n_cells"], replace=False))
    tstop = float(spec["tstop"])
    inputs, replay = {}, []
    for i, r in enumerate(spec["replay"]):
        size = circuit.node_population(r["population"]).size
        sources = np.sort(rng.choice(size, round(r["fraction"] * size), replace=False))
        if not len(sources):
            continue
        path = out / f"replay_{i}.h5"
        n_spikes = write_spikes(
            path, r["population"], sources, r["spikes_per_source"], r["pattern"], tstop, rng
        )
        inputs[f"replay_{i}"] = {
            "delay": 0.0,
            "duration": tstop,
            "node_set": "Sel",
            "module": "synapse_replay",
            "input_type": "spikes",
            "spike_file": str(path),
        }
        replay.append({**r, "sources": int(len(sources)), "spikes": n_spikes})
    reports = {}
    for name in spec["reports"]:
        sections = "soma" if name == "soma" else "all"
        reports[name] = {
            "cells": "Sel",
            "sections": sections,
            "type": "compartment",
            "compartments": "center" if name == "soma" else "all",
            "variable_name": "v",
            "unit": "mV",
            "dt": 0.1,
            "start_time": 0.0,
            "end_time": tstop,
        }
    if spec["lfp"]:
        reports["lfp"] = {
            "cells": "Sel",
            "type": "lfp",
            "sections": "all",
            "unit": "V",
            "dt": 0.1,
            "start_time": 0.0,
            "end_time": tstop,
            "electrodes_file": str(out / "electrodes.h5"),
        }
        if spec["lfp"].get("method"):
            reports["lfp"]["method"] = spec["lfp"]["method"]
    config = {
        "version": 2.4,
        "target_simulator": spec["simulator"],
        "run": {"dt": 0.025, "random_seed": 1, "tstop": tstop},
        "conditions": CONDITIONS,
        "output": {"output_dir": str(out / "output"), "spikes_file": "spikes.h5"},
        "network": spec["circuit_config"],
        "node_set": "Sel",
        "node_sets_file": str(out / "node_sets.json"),
        "inputs": inputs,
        "reports": reports,
    }
    if spec.get("overrides"):
        config["connection_overrides"] = spec["overrides"]
    # Sel: the simulated cells. For the overrides: Half, the first half of them, and Population,
    # every cell of their population (to cover every edge of the intrinsic connectivity)
    node_sets = {
        "Sel": {"population": population, "node_id": cells.tolist()},
        "Half": {"population": population, "node_id": cells[: len(cells) // 2].tolist()},
        "Population": {"population": population},
    }
    (out / "node_sets.json").write_text(json.dumps(node_sets))
    (out / "simulation_config.json").write_text(json.dumps(config, indent=1))
    if spec["lfp"]:
        # make_electrodes.py builds the cells with this config, before the electrodes file exists
        counting = {
            **config,
            "reports": {k: v for k, v in reports.items() if k != "lfp"},
            "output": {**config["output"], "output_dir": str(out / "count_output")},
        }
        (out / "count_config.json").write_text(json.dumps(counting))
    return int(len(cells)), replay


def cgroup_unreclaimable():
    stat = dict(line.split() for line in open("/sys/fs/cgroup/memory.stat"))
    return int(stat["anon"]) + int(stat["shmem"])


def vmstat(key):
    return next((int(v) for k, v in (line.split() for line in open("/proc/vmstat")) if k == key), 0)


def ranks_memory(hwm):
    """The RSS and PSS of every rank, in kB, updating each rank's peak in ``hwm``"""
    rss, pss = [], []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = open(f"/proc/{pid}/cmdline", "rb").read()
            if b"special" not in cmd or b"-mpi" not in cmd:
                continue
            fields = dict(
                line.split()[:2] for line in open(f"/proc/{pid}/smaps_rollup") if ":" in line
            )
            rss.append(int(fields.get("Rss:", 0)))
            pss.append(int(fields.get("Pss:", 0)))
            status = dict(line.split()[:2] for line in open(f"/proc/{pid}/status") if ":" in line)
            hwm[pid] = max(hwm.get(pid, 0), int(status.get("VmHWM:", 0)))
        except (OSError, ValueError):
            pass
    return rss, pss


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    out = Path(spec["run_dir"])
    for stale in ("build", "output", "count_output"):  # neurodamus would reuse an earlier build
        shutil.rmtree(out / stale, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    (out / "output").mkdir()
    n_cells, replay = write_config(spec, out)
    lib = Path(spec["mods"]) / "x86_64"
    env = os.environ | {
        "NRNMECH_LIB_PATH": str(lib / "libnrnmech.so"),
        "HDF5_USE_FILE_LOCKING": "FALSE",
    }
    if spec["simulator"] == "CORENEURON":
        env["CORENEURONLIB"] = str(lib / "libcorenrnmech.so")
    electrodes = None
    if spec["lfp"]:
        made = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).parent / "make_electrodes.py"),
                str(out / "count_config.json"),
                str(spec["lfp"]["electrodes"]),
                str(out / "electrodes.h5"),
            ],
            env=env,
            cwd=out,
            capture_output=True,
            text=True,
            check=False,
        )
        if made.returncode:
            raise RuntimeError(made.stdout[-2000:] + made.stderr[-2000:])
        electrodes = json.loads(made.stdout.strip().splitlines()[-1])
    cmd = [
        "mpirun",
        "--allow-run-as-root",
        "--oversubscribe",
        "--bind-to",
        "none",
        "-np",
        str(spec["ranks"]),
        str(lib / "special"),
        "-mpi",
        "-python",
        f"{env['NEURODAMUS_PYTHON']}/init.py",
        f"--configFile={out}/simulation_config.json",
    ]
    baseline, swapped_before = cgroup_unreclaimable(), vmstat("pswpout")
    hwm, samples = {}, []
    t0 = time.time()
    with open(out / "run.log", "w") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=out)
        while proc.poll() is None:
            rss, pss = ranks_memory(hwm)
            samples.append([round(time.time() - t0, 2), cgroup_unreclaimable(), sum(rss), sum(pss)])
            time.sleep(0.1)
    text = re.sub(r"\x1b\[[0-9;]*m", "", (out / "run.log").read_text(errors="ignore"))

    def count(pattern):
        return sum(int(x) for x in re.findall(pattern, text))

    def mb(value):
        return round(value / 2**20, 1)

    result = {
        "spec": spec,
        "exit": proc.returncode,
        "wall_s": round(time.time() - t0, 1),
        "cells": n_cells,
        "replay": replay,
        "electrodes": electrodes,
        "synapses_created": count(r"Created (\d+) synapses"),
        "connections_created": count(r"Created (\d+) connections"),
        "replayed_connections": count(r"Replaying on (\d+) connections"),
        "baseline_MB": mb(baseline),
        "peak_MB": mb(max((s[1] for s in samples), default=baseline)),
        "peak_sum_rss_MB": round(max((s[2] for s in samples), default=0) / 1024, 1),
        "peak_sum_pss_MB": round(max((s[3] for s in samples), default=0) / 1024, 1),
        "max_rank_hwm_MB": round(max(hwm.values(), default=0) / 1024, 1),
        # Swap means the VM was short of memory and the peak is too low: the run is discarded
        "pswpout": vmstat("pswpout") - swapped_before,
    }
    if proc.returncode:
        result["log_tail"] = text[-3000:]
    (out / "samples.json").write_text(json.dumps(samples))
    (out / "result.json").write_text(json.dumps(result, indent=1))
    print("RESULT " + json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
