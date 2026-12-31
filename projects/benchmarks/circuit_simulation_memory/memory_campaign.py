"""Measure the memory of neurodamus simulations and fit obi-one's circuit simulation memory model.

Rerun it when neurodamus, NEURON or the simulation image change, or when simulations gain a
feature, to see whether ``MemoryModel`` in ``app/services/resource_estimation/circuit_simulation.py``
still covers them. See README.md.

    python memory_campaign.py all --profile quick
    python memory_campaign.py prepare | run | fit  [--image 4.3.0 ...] [--workdir DIR]
    python memory_campaign.py apply --image 4.4.4  # the fit into MemoryModel and its docs
"""

import argparse
import ast
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from scipy.optimize import nnls

from experiments import CIRCUITS, PROFILES

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
ESTIMATOR = REPO / "app/services/resource_estimation/circuit_simulation.py"
RESOURCES_DOC = REPO / "docs/circuit-simulation-resources.md"
PIN = REPO / "launch_scripts/launch_task_for_single_config_asset/dependencies/neurodamus_image.txt"
IMAGE = "ghcr.io/openbraininstitute/neurodamus:{}"
MB, GB = 2**20, 2**30

# Measured term -> MemoryModel field. The measured terms are in MiB per unit, the fields in GiB.
FIELDS = {
    "ranks": "per_rank_gb",
    "spikes_x_ranks": "per_replay_spike_per_rank_gb",
    "lfp_ranks": "per_rank_with_lfp_gb",
    "cells": "per_cell_gb",
    "synapses": "per_synapse_gb",
    "replayed_connections": "per_replayed_synapse_gb",
    "lfp_weights_MB": "lfp_weights_factor",
}
# How the report and the docs write each term: unit, what it is per, and the term (MiB) in that unit
UNITS = {
    "ranks": ("MB", "per rank", 1),
    "spikes_x_ranks": ("B", "per spike per rank", MB),
    "lfp_ranks": ("MB", "per rank with LFP", 1),
    "cells": ("MB", "per cell", 1),
    "synapses": ("KB", "per synapse", 1024),
    "replayed_connections": ("KB", "per replayed connection", 1024),
    "lfp_weights_MB": ("x", "the LFP weights", 1),
}
ESTIMATOR_UNITS = {"MB": "MIB", "KB": "KIB", "B": "BYTE"}  # their names in the estimator

# How the terms measured on their own are measured
SOURCES = {
    "ranks": "slope of the `ranks_r*` runs",
    "spikes_x_ranks": "one rank's peak, 50 against 1 spike per source (`spikes_k*_r16`)",
    "lfp_ranks": "LFP runs less the same run without LFP",
    "lfp_weights_MB": "LFP runs less the same run without LFP",
}

# Simulations of staging whose counts were recorded by obi-one (2026-11-30, cell_a large node)
REFERENCES = {
    "CA1 job 01a1cb34 (5.5% of CA3, LFP 714 MB)": (
        9587,
        219_103_973,
        27_260_950,
        14_699,
        0.714 * GB,
    ),
    "rCA1 slice L0.80, no replay": (8081, 180_869_885, 0, 0, 0),
    "rCA1 cylinder, all CA3 at 10 Hz for 1 s": (7934, 190_786_966, 174_288_596, 2_672_615, 0),
    "rCA1-SLICE-REF, no replay": (17647, 385_087_448, 0, 0, 0),
    "SSCX nbS1-HEX0": (30190, 79_997_081, 0, 0, 0),
}
NODE_GB, NODE_RANKS = 768, 192  # cell_a large, hpc7a.96xlarge


def per_gib(term):
    """Units of a measured term in one GiB of its field: MiB, or 1 for the LFP weights factor"""
    return 1 if term == "lfp_weights_MB" else 1024


def image_versions(workdir, image):
    """The neurodamus, NEURON and libsonata versions of an image, as ``prepare`` records them"""
    return json.loads((workdir / "images" / f"{image}.json").read_text())


def default_image():
    """The neurodamus version obi-one pins for the simulation image"""
    pinned = next(line for line in PIN.read_text().splitlines() if line.startswith("neurodamus=="))
    return pinned.split("==")[1].strip()


def current_model():
    """The fields of obi-one's MemoryModel, read from the estimator's source (no app settings)"""
    tree = ast.parse(ESTIMATOR.read_text())
    names = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            try:
                names[node.targets[0].id] = eval(
                    compile(ast.Expression(node.value), "", "eval"), {}, names
                )
            except Exception:  # noqa: BLE001, S110
                pass
        if isinstance(node, ast.ClassDef) and node.name == "MemoryModel":
            return {
                field.target.id: eval(compile(ast.Expression(field.value), "", "eval"), {}, names)
                for field in node.body
                if isinstance(field, ast.AnnAssign) and field.value is not None
            }
    raise RuntimeError(f"No MemoryModel in {ESTIMATOR}")


def docker(workdir, image, command):
    # The circuits may be links to copies elsewhere: mount where they point to as well
    mounts = {workdir, HERE, *((workdir / "circuits" / key).resolve() for key in CIRCUITS)}
    volumes = [arg for path in sorted(mounts) for arg in ("-v", f"{path}:{path}")]
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-u",
            f"{os.getuid()}:{os.getgid()}",
            *volumes,
            IMAGE.format(image),
            "bash",
            "-c",
            f"source /opt/obi/env-neocortex.sh && {command}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )


# ----------------------------------------------------------------------------------------------
# prepare
# ----------------------------------------------------------------------------------------------


def prepare(args):
    for key, circuit in CIRCUITS.items():
        dest = args.workdir / "circuits" / key
        if (dest / "circuit_config.json").exists():
            continue
        print(
            f"Downloading {circuit['name']} ({circuit['id']}) from {args.env} into {dest}",
            flush=True,
        )
        from entitysdk import Client
        from obi_auth import get_token

        from obi_one.scientific.from_id.circuit_from_id import CircuitFromID

        client = Client(environment=args.env, token_manager=get_token(environment=args.env))
        CircuitFromID(id_str=circuit["id"]).stage_circuit(db_client=client, dest_dir=dest)
    for image in args.image:
        versions = args.workdir / "images" / f"{image}.json"
        if not versions.exists():
            done = docker(
                args.workdir,
                image,
                "python -c 'import json; from importlib.metadata import "
                "version; print(json.dumps({p: version(p) for p in "
                '("neurodamus", "neuron", "libsonata")}))\'',
            )
            if done.returncode:
                raise RuntimeError(
                    f"Reading the versions of {image} failed:\n{done.stderr[-2000:]}"
                )
            versions.parent.mkdir(parents=True, exist_ok=True)
            versions.write_text(done.stdout.strip().splitlines()[-1])
        for key in CIRCUITS:
            mods = args.workdir / "mods" / image / key
            if (mods / "x86_64" / "special").exists():
                continue
            print(f"Compiling the mechanisms of {key} in neurodamus {image}", flush=True)
            config = args.workdir / "circuits" / key / "circuit_config.json"
            shutil.rmtree(mods, ignore_errors=True)
            # The image's wrapper of nrnivmodl adds the headers and library of libsonatareport
            wrapper = "/opt/obi/neurodamus-nrnivmodl"
            done = docker(
                args.workdir,
                image,
                f"neurodamus-compile-mods --circuit-config {config} --output-dir {mods} "
                "--simulator coreneuron --with-internal-mods --output-type json "
                f"$([ -x {wrapper} ] && echo --nrnivmodl {wrapper})",
            )
            if not (mods / "x86_64" / "special").exists():
                raise RuntimeError(
                    f"Compiling the mechanisms failed:\n{(done.stdout + done.stderr)[-3000:]}"
                )
        print(f"neurodamus {image}: {versions.read_text()}", flush=True)


# ----------------------------------------------------------------------------------------------
# run
# ----------------------------------------------------------------------------------------------


def expected_gb(spec):
    """A rough peak, to run side by side within the memory of the Docker VM"""
    per_cell = 0.075 if spec["circuit"] == "slice" else 0.015
    replay = max((r["fraction"] for r in spec["replay"]), default=0) * (
        0.6 if spec["circuit"] == "slice" else 0.07
    )
    lfp = spec["n_cells"] * 650 * (spec["lfp"] or {}).get("electrodes", 0) * 8 * 5 / GB
    return (
        0.3
        + 0.05 * spec["ranks"]
        + spec["n_cells"] * per_cell * (1 + replay)
        + lfp
        + 0.5 * bool(spec["reports"])
    )


def results(workdir):
    path = workdir / "results.jsonl"
    return [json.loads(line) for line in path.open() if line.strip()] if path.exists() else []


def run(args):
    done = {
        (r["spec"]["name"], r["spec"]["image"]) for r in results(args.workdir) if r["exit"] == 0
    }
    todo = []
    for image in args.image:
        for spec in PROFILES[args.profile]():
            if (spec["name"], image) in done:
                continue
            circuit = CIRCUITS[spec["circuit"]]
            todo.append(
                spec
                | {
                    "image": image,
                    "run_dir": str(args.workdir / "runs" / image / spec["name"]),
                    "circuit_config": str(
                        args.workdir / "circuits" / spec["circuit"] / "circuit_config.json"
                    ),
                    "population": circuit["population"],
                    "mods": str(args.workdir / "mods" / image / spec["circuit"]),
                }
            )
    todo.sort(key=expected_gb, reverse=True)  # the largest first, the small ones fill the gaps
    print(f"{len(todo)} runs to do ({len(done)} done)", flush=True)
    lock, running = threading.Lock(), {}

    def worker(spec):
        spec_file = Path(spec["run_dir"] + ".json")  # names have dots: no with_suffix
        spec_file.parent.mkdir(parents=True, exist_ok=True)
        spec_file.write_text(json.dumps(spec))
        finished = docker(args.workdir, spec["image"], f"python {HERE / 'run_one.py'} {spec_file}")
        line = next((x for x in finished.stdout.splitlines() if x.startswith("RESULT ")), None)
        result = (
            json.loads(line[7:])
            if line
            else {
                "spec": spec,
                "exit": "harness_error",
                "log_tail": (finished.stdout + finished.stderr)[-3000:],
            }
        )
        with lock:
            with (args.workdir / "results.jsonl").open("a") as f:
                f.write(json.dumps(result) + "\n")
            running.pop(spec["name"] + spec["image"])
            print(
                f"{spec['image']} {spec['name']}: exit {result['exit']}, peak "
                f"{result.get('peak_MB', 0) - result.get('baseline_MB', 0):,.0f} MB, "
                f"{result.get('wall_s', 0):.0f} s",
                flush=True,
            )

    threads = []
    while todo or running:
        with lock:
            budget = args.max_gb - sum(running.values())
            pick = next(
                (
                    s
                    for s in todo
                    if len(running) < args.jobs and (expected_gb(s) <= budget or not running)
                ),
                None,
            )
            if pick:
                todo.remove(pick)
                running[pick["name"] + pick["image"]] = expected_gb(pick)
        if pick:
            threads.append(threading.Thread(target=worker, args=(pick,)))
            threads[-1].start()
        else:
            time.sleep(2)
    for thread in threads:
        thread.join()


# ----------------------------------------------------------------------------------------------
# fit
# ----------------------------------------------------------------------------------------------


def rows_of(workdir, image):
    # Whether a run is fitted comes from experiments.py as it is now, so that changing it
    # reclassifies the runs already done
    fitted = {spec["name"]: spec["fit"] for profile in PROFILES.values() for spec in profile()}
    rows = []
    for r in results(workdir):
        s = r["spec"]
        if s["image"] != image or r["exit"] != 0 or r.get("pswpout") or not r["synapses_created"]:
            continue
        lfp = r["electrodes"]
        spikes = sum(x["spikes"] for x in r["replay"])
        rows.append(
            {
                "name": s["name"],
                "fit": fitted.get(s["name"], s["fit"]),
                "sim": s["simulator"],
                "circuit": s["circuit"],
                "ranks": s["ranks"],
                "cells": r["cells"],
                "synapses": r["synapses_created"],
                "replayed_connections": r["replayed_connections"],
                "spikes": spikes,
                "spikes_x_ranks": spikes * s["ranks"],
                "lfp_weights_MB": lfp["segments"] * lfp["electrodes"] * 8 / MB if lfp else 0.0,
                "lfp_ranks": s["ranks"] if lfp else 0,
                "peak": r["peak_MB"] - r["baseline_MB"],
                "max_rank_hwm": r["max_rank_hwm_MB"],
            }
        )
    return {row["name"]: row for row in rows}  # the last run of a name, if it was repeated


def spike_term(rows):
    """MiB per spike per rank: every rank reads the spike files whole, a transient seen in the
    exact peak of one rank (VmHWM), at 16 ranks where it dominates the rank's share of the model"""
    many, one = rows.get("spikes_k50_r16"), rows.get("spikes_k1_r16")
    if not (many and one):
        return None
    return (many["max_rank_hwm"] - one["max_rank_hwm"]) / (many["spikes"] - one["spikes"])


def rank_term(rows):
    """MiB per rank, and its standard error: the slope of the peaks of the ``ranks_r*`` runs,
    the same simulation on 1 to 16 ranks"""
    series = [x for name, x in rows.items() if re.fullmatch(r"ranks_r\d+", name)]
    if len(series) < 3:
        return None
    (slope, _), cov = np.polyfit(
        [x["ranks"] for x in series], [x["peak"] for x in series], 1, cov=True
    )
    return slope, math.sqrt(cov[0, 0])


def lfp_terms(rows):
    """The LFP terms, from each LFP run less the same run without LFP (``lfp_*_none``): the
    difference is ``lfp_weights_factor`` x the weights + the per-rank cost x the ranks"""
    pairs = []
    for name, x in rows.items():
        base = re.match(r"(lfp_\w+?_n\d+)_", name)
        if x["lfp_weights_MB"] and base and f"{base[1]}_none" in rows:
            pairs.append((x, x["peak"] - rows[f"{base[1]}_none"]["peak"]))
    if len({round(x["lfp_weights_MB"]) for x, _ in pairs}) < 3:
        return None
    a = np.array([[x["lfp_weights_MB"], x["ranks"]] for x, _ in pairs])
    y = np.array([delta for _, delta in pairs])
    (factor, per_rank), _ = nnls(a, y)
    residual = y - a @ [factor, per_rank]
    errors = (
        np.sqrt(np.diag(np.linalg.pinv(a.T @ a)) * residual.var(ddof=2))
        if len(pairs) > 2
        else [0, 0]
    )
    return {"lfp_weights_MB": (factor, errors[0]), "lfp_ranks": (per_rank, errors[1])}


def staged_terms(rows):
    """Each term from the runs made for it, then the cell, synapse and replay terms together.

    Returns the terms and the standard error of those measured on their own. Without the runs
    of a stage, its terms are fitted together with the others.
    """
    measured = {}
    spike = spike_term(rows)
    if spike is not None:
        measured["spikes_x_ranks"] = (spike, 0.0)
    if (ranks := rank_term(rows)) is not None:
        measured["ranks"] = ranks
    measured |= lfp_terms(rows) or {}
    terms = fit_terms(rows, {t: value for t, (value, _) in measured.items()})
    return terms, {t: error for t, (_, error) in measured.items()}


def fit_terms(rows, fixed):
    free = [t for t in FIELDS if t not in fixed]
    fitted = [x for x in rows.values() if x["fit"]]
    a = np.array([[x[t] for t in free] for x in fitted], dtype=float)
    y = np.array([x["peak"] - sum(c * x[t] for t, c in fixed.items()) for x in fitted])
    weights = 1 / np.array([x["peak"] for x in fitted])  # relative errors
    values, _ = nnls(a * weights[:, None], y * weights)
    return dict(zip(free, values, strict=True)) | fixed


def predict(terms, row):
    return sum(terms[t] * row[t] for t in FIELDS)


def nodes(model, cells, synapses, replayed, spikes, lfp_bytes):
    per_node = (
        model["peak_memory_safety_factor"]
        * NODE_RANKS
        * (
            model["per_rank_gb"]
            + model["per_replay_spike_per_rank_gb"] * spikes
            + (model["per_rank_with_lfp_gb"] if lfp_bytes else 0)
        )
    )
    shared = model["peak_memory_safety_factor"] * (
        model["per_cell_gb"] * cells
        + model["per_synapse_gb"] * synapses
        + model["per_replayed_synapse_gb"] * replayed
        + model["lfp_weights_factor"] * lfp_bytes / GB
    )
    room = (1 - model["reserved_node_memory_fraction"]) * NODE_GB - per_node
    if room <= 0:
        return "refused"
    return max(math.ceil(shared / room), math.ceil(model["per_cell_floor_gb"] * cells / NODE_GB))


def fit(args):
    for image in args.image:
        rows = rows_of(args.workdir, image)
        if spike_term(rows) is None or sum(x["fit"] for x in rows.values()) < len(FIELDS):
            print(
                f"neurodamus {image}: not enough runs to fit the model (run --profile quick or full)"
            )
            continue
        terms, errors = staged_terms(rows)
        model = current_model()
        current = {t: model[f] * per_gib(t) for t, f in FIELDS.items()}
        fitted_model = model | {f: terms[t] / per_gib(t) for t, f in FIELDS.items()}
        fitted_model["neurodamus_version"] = image_versions(args.workdir, image)["neurodamus"]
        report(args, image, rows, terms, errors, current, model, fitted_model)


def report(args, image, rows, terms, errors, current, model, fitted_model):
    versions = image_versions(args.workdir, image)
    safety = model["peak_memory_safety_factor"]
    for x in rows.values():
        x["vs_fit"] = x["peak"] / predict(terms, x)
        x["vs_current"] = x["peak"] / predict(current, x)
    fitted, checks = (
        [x for x in rows.values() if x["fit"]],
        [x for x in rows.values() if not x["fit"]],
    )
    worst = max(rows.values(), key=lambda x: x["vs_current"])
    covered = worst["vs_current"] <= safety
    out = [
        f"# Memory model of circuit simulations, neurodamus {image}",
        "",
        f"{datetime.now(UTC):%Y-%m-%d}. neurodamus {versions['neurodamus']}, NEURON {versions['neuron']}, "
        f"libsonata {versions['libsonata']}. {len(fitted)} runs fitted, {len(checks)} checks. "
        "Peak: anonymous and shared memory of the job's cgroup, minus its baseline.",
        "",
        "## Verdict",
        "",
        f"- The current `MemoryModel` {'covers' if covered else 'does NOT cover'} every run within its "
        f"`peak_memory_safety_factor` ({safety}): the worst run peaks at {worst['vs_current']:.3f} times "
        f"the current model ({worst['name']}).",
        f"- The fitted model: runs are within {min(x['vs_fit'] for x in fitted):.3f}-"
        f"{max(x['vs_fit'] for x in fitted):.3f} times it"
        + (
            f", checks within {min(x['vs_fit'] for x in checks):.3f}-{max(x['vs_fit'] for x in checks):.3f}."
            if checks
            else "."
        ),
        "",
        "## Terms",
        "",
        "| Term | `MemoryModel` field | Current | Fitted | Change | From |",
        "|---|---|---|---|---|---|",
    ]
    for t, field in FIELDS.items():
        unit, per, scale = UNITS[t]
        change = terms[t] / current[t] - 1 if current[t] else float("nan")
        error = f" ± {errors[t] * scale:.2g}" if errors.get(t) else ""
        source = SOURCES[t] if t in errors else "fitted with the cell, synapse and replay terms"
        out.append(
            f"| {unit} {per} | `{field}` | {current[t] * scale:.3g} "
            f"| {terms[t] * scale:.3g}{error} | {change:+.0%} | {source} |"
        )
    out += [
        "",
        f"## Nodes of reference simulations (cell_a large: {NODE_GB} GB, {NODE_RANKS} ranks)",
        "",
        "| Simulation | Current model | Fitted model |",
        "|---|---|---|",
    ]
    for name, counts in REFERENCES.items():
        out.append(f"| {name} | {nodes(model, *counts)} | {nodes(fitted_model, *counts)} |")
    out += [
        "",
        "## Runs",
        "",
        "| Run | Fit | Sim | Ranks | Cells | Synapses | Replayed conn. | Spikes | LFP weights MB | Peak MB "
        "| / fitted | / current |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for x in sorted(rows.values(), key=lambda x: (not x["fit"], x["name"])):
        out.append(
            f"| {x['name']} | {'yes' if x['fit'] else 'check'} | {x['sim']} | {x['ranks']} | {x['cells']} "
            f"| {x['synapses']:,} | {x['replayed_connections']:,} | {x['spikes']:,} "
            f"| {x['lfp_weights_MB']:.0f} | {x['peak']:,.0f} | {x['vs_fit']:.3f} | {x['vs_current']:.3f} |"
        )
    failed = [
        r["spec"]["name"]
        for r in results(args.workdir)
        if r["spec"]["image"] == image and r["exit"] != 0
    ]
    if failed:
        out += ["", f"Failed runs, not used: {', '.join(sorted(set(failed)))}."]
    text = "\n".join(out) + "\n"
    (args.workdir / f"report_{image}.md").write_text(text)
    (args.workdir / f"model_{image}.json").write_text(
        json.dumps({f: fitted_model[f] for f in ["neurodamus_version", *FIELDS.values()]}, indent=1)
    )
    print(text)
    print(
        f"Written {args.workdir / f'report_{image}.md'} and {args.workdir / f'model_{image}.json'}"
    )


def substitute(pattern, replacement, text, where):
    text, found = re.subn(pattern, replacement, text)
    if found != 1:
        raise RuntimeError(f"{pattern!r} found {found} times in {where}, not once")
    return text


def apply(args):
    """Write the fitted model of one image into the MemoryModel defaults and the docs table"""
    if len(args.image) != 1:
        raise SystemExit("apply takes one --image")
    fitted = json.loads((args.workdir / f"model_{args.image[0]}.json").read_text())
    code, doc = ESTIMATOR.read_text(), RESOURCES_DOC.read_text()
    version = fitted["neurodamus_version"]
    # field -> (its value in the code, in the docs)
    values = {"neurodamus_version": (f'"{version}"', version)}
    for t, field in FIELDS.items():
        unit, _, scale = UNITS[t]
        value = f"{fitted[field] * per_gib(t) * scale:.3g}"
        if unit in ESTIMATOR_UNITS:
            values[field] = (f"{value} * {ESTIMATOR_UNITS[unit]}", f"{value} {unit}")
        else:
            values[field] = (value, value)
    for field, (in_code, in_doc) in values.items():
        code = substitute(rf"(\n    {field}: \w+ = ).*", rf"\g<1>{in_code}", code, ESTIMATOR)
        doc = substitute(rf"(\n\| `{field}` \| )[^|]*", rf"\g<1>{in_doc} ", doc, RESOURCES_DOC)
    ESTIMATOR.write_text(code)
    RESOURCES_DOC.write_text(doc)
    print(f"Written the fit of {args.image[0]} into {ESTIMATOR} and {RESOURCES_DOC}")


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("command", choices=["prepare", "run", "fit", "all", "apply"])
    parser.add_argument(
        "--workdir", type=Path, default=Path.home() / ".cache/obi-one/circuit-simulation-memory"
    )
    parser.add_argument(
        "--image",
        nargs="+",
        default=[default_image()],
        help="neurodamus image tags (default: the version obi-one pins)",
    )
    parser.add_argument("--profile", choices=sorted(PROFILES), default="full")
    parser.add_argument("--env", default="production", help="entitycore of the circuits")
    parser.add_argument("--jobs", type=int, default=4, help="runs at once")
    parser.add_argument("--max-gb", type=float, default=24.0, help="their expected peaks, at most")
    args = parser.parse_args()
    args.workdir = args.workdir.resolve()
    args.workdir.mkdir(parents=True, exist_ok=True)
    if args.command in ("prepare", "all"):
        prepare(args)
    if args.command in ("run", "all"):
        run(args)
    if args.command in ("fit", "all"):
        fit(args)
    if args.command == "apply":
        apply(args)


if __name__ == "__main__":
    main()
