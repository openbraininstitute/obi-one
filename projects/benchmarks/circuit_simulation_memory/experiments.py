"""The circuits and the runs of the campaign.

Each run is a dict for ``run_one.py``. ``fit`` marks the runs the model is fitted on; the others
check it: reports, run length and larger simulations, whose memory the model must still cover.
"""

# Entity ids are the same in staging and production. The population is the biophysical one.
CIRCUITS = {
    # rCA1: 19k synapses per cell, 92% from the CA3 projection (a virtual population)
    "slice": {
        "id": "a3cd36ac-9c77-4910-b2bd-4116ae315480",
        "name": "rCA1-SLICE-L0.90-THICK300",
        "population": "hippocampus_neurons",
        "replayed": ["CA3_projections"],
    },
    # SSCX: 2.4k synapses per cell; its cells have mini frequencies
    "sscx": {
        "id": "d985da09-8e6a-4789-83f0-f71d9c0622ae",
        "name": "nbS1-HEX0-L4",
        "population": "S1nonbarrel_neurons",
        "replayed": ["VPM", "POm"],
    },
}

# Run lengths, ms. The peak is reached while neurodamus sets up the simulation, not in the solve:
# a 1,000 ms run peaks within 0.7% of a 100 ms one (4.3.0 and 4.4.0). Runs with no or 5% replay
# last 20 ms: on 4.4.0 they peak within 2.3% of 100 ms (repeated runs differ by 2-4%) in half the
# time or less. The others keep 100 ms: the replay setup takes their time, so a shorter run saves
# nothing, and their spikes are denser in a shorter run (spikes_k50_r16 peaks 6.6% higher at 20 ms).
# LFP, reports and the larger checks were not tested at 20 ms.
SHORT_TSTOP, TSTOP = 20, 100


def short_tstop(replay):
    """The run length of a run that replays a fraction ``replay`` of the virtual sources"""
    return SHORT_TSTOP if replay <= 0.05 else TSTOP


def run(
    name,
    circuit,
    cells,
    *,
    sim="CORENEURON",
    ranks=8,
    tstop=TSTOP,
    replay=0.0,
    spikes=1,
    pattern="sync",
    reports=(),
    lfp=None,
    overrides=None,
    fit=True,
):
    """A run of ``cells`` random cells, replaying a fraction ``replay`` of the virtual sources.

    Args:
        spikes: Spikes per replayed source, synchronous (``sync``) or uniform over the run.
        lfp: ``{"electrodes": E, "method": "sum" | None}`` for an LFP report of all the cells.
        overrides: ``connection_overrides`` blocks, on the node sets ``Sel`` (the simulated cells),
            ``Half`` (half of them) and ``Population`` (their whole population).
    """
    return {
        "name": name,
        "circuit": circuit,
        "n_cells": cells,
        "seed": 42,
        "simulator": sim,
        "ranks": ranks,
        "tstop": tstop,
        "replay": [
            {"population": p, "fraction": replay, "spikes_per_source": spikes, "pattern": pattern}
            for p in CIRCUITS[circuit]["replayed"]
        ]
        if replay
        else [],
        "reports": list(reports),
        "lfp": lfp,
        "overrides": overrides or [],
        "fit": fit,
    }


def full():
    runs = []
    # Ranks: the memory of an MPI rank
    runs += [
        run(f"ranks_r{r}", "slice", 48, ranks=r, replay=0.05, tstop=SHORT_TSTOP)
        for r in (1, 2, 4, 8, 16)
    ]
    # Cells and synapses, rCA1 (many synapses per cell) against SSCX (few)
    runs += [run(f"slice_n{n}", "slice", n, tstop=SHORT_TSTOP) for n in (16, 48, 128)]
    runs += [run(f"sscx_n{n}", "sscx", n, tstop=SHORT_TSTOP) for n in (100, 400, 1200)]
    # Replay: the memory of a replayed connection
    runs += [
        run(f"slice_n{n}_replay{f}", "slice", n, replay=f, tstop=short_tstop(f))
        for n in (16, 48, 128)
        for f in (0.05, 0.25, 0.5, 1.0)
    ]
    runs += [run(f"sscx_n{n}_replay1.0", "sscx", n, replay=1.0) for n in (100, 400, 1200)]
    # NEURON against CoreNEURON
    runs += [
        run(f"nrn_slice_n48_replay{f}", "slice", 48, sim="NEURON", replay=f, tstop=short_tstop(f))
        for f in (0.0, 0.05, 1.0)
    ]
    runs += [
        run(f"nrn_sscx_n400_replay{f}", "sscx", 400, sim="NEURON", replay=f, tstop=short_tstop(f))
        for f in (0.0, 1.0)
    ]
    # Spike files: every rank reads them whole. The per-rank cost is the difference of the peaks
    # of one rank (VmHWM) between 50 spikes and 1 spike per source, at 16 ranks.
    runs += [
        run(f"spikes_k{k}_r{r}", "slice", 48, ranks=r, replay=1.0, spikes=k, pattern="uniform")
        for k in (1, 50)
        for r in (2, 16)
    ]
    # LFP, CoreNEURON only: the weights of the simulated cells, and a cost per rank
    # TSTOP, not 1,000 ms: they peak while they set up too (see SHORT_TSTOP)
    runs += [run("lfp_slice_n48_none", "slice", 48, replay=0.05)]
    runs += [
        run(
            f"lfp_slice_n48_sum_e{e}",
            "slice",
            48,
            replay=0.05,
            lfp={"electrodes": e, "method": "sum"},
        )
        for e in (16, 1024)
    ]
    runs += [
        run(
            f"lfp_slice_n48_bycell_e{e}",
            "slice",
            48,
            replay=0.05,
            lfp={"electrodes": e, "method": None},
        )
        for e in (384,)
    ]
    runs += [
        run("lfp_slice_n128_none", "slice", 128, replay=0.05),
        run(
            "lfp_slice_n128_sum_e384",
            "slice",
            128,
            replay=0.05,
            lfp={"electrodes": 384, "method": "sum"},
        ),
        run("lfp_sscx_n400_none", "sscx", 400),
        run(
            "lfp_sscx_n400_sum_e384",
            "sscx",
            400,
            lfp={"electrodes": 384, "method": "sum"},
        ),
    ]
    # Checks, not fitted: reports, run length and larger runs must stay within the model
    runs += [
        run(
            f"check_reports_{sim.lower()}_{rep or 'none'}",
            "slice",
            48,
            sim=sim,
            replay=0.05,
            reports=[rep] if rep else [],
            fit=False,
        )
        for sim in ("CORENEURON", "NEURON")
        for rep in ("", "soma", "all_compartments")
    ]
    runs += [
        run(f"check_tstop{t}", "slice", 48, tstop=t, replay=0.05, fit=False) for t in (1000, 3000)
    ]
    runs += [
        run("check_large_n256_replay0.05", "slice", 256, ranks=16, replay=0.05, fit=False),
        run("check_large_n192_replay1.0", "slice", 192, ranks=16, replay=1.0, fit=False),
    ]
    runs += override_checks()
    return runs


# What obi-one's synaptic manipulations write: a disconnect of part of a pathway, and every
# intrinsic edge off then half of them on again. Which edges neurodamus creates for these changed
# in 4.4.0 (neurodamus PRs 607 and 609); the model, which counts every edge, must still cover them.
OVERRIDE_CHECKS = {
    "check_override_subset_disconnect": [
        {"name": "off", "source": "Half", "target": "Sel", "weight": 0.0},
    ],
    "check_override_disconnect_reconnect": [
        {"name": "off", "source": "Population", "target": "Sel", "weight": 0.0},
        {"name": "on", "source": "Half", "target": "Sel", "weight": 1.0},
    ],
}


def override_checks():
    return [
        run(name, "slice", 48, replay=0.05, tstop=SHORT_TSTOP, overrides=blocks, fit=False)
        for name, blocks in OVERRIDE_CHECKS.items()
    ]


def quick():
    """A subset that still fits every term, for a first look (about a third of the runs).

    The per-rank and LFP terms need several rank and electrode counts: with fewer, they trade
    off against each other.
    """
    names = {
        "ranks_r1",
        "ranks_r2",
        "ranks_r8",
        "ranks_r16",
        "slice_n48",
        "slice_n128",
        "sscx_n400",
        "sscx_n1200",
        "slice_n48_replay0.05",
        "slice_n48_replay1.0",
        "slice_n128_replay1.0",
        "sscx_n400_replay1.0",
        "nrn_slice_n48_replay0.05",
        "spikes_k1_r16",
        "spikes_k50_r16",
        "lfp_slice_n48_none",
        "lfp_slice_n48_sum_e16",
        "lfp_slice_n48_sum_e1024",
        "lfp_slice_n128_none",
        "lfp_slice_n128_sum_e384",
        "check_reports_coreneuron_soma",
        "check_large_n192_replay1.0",
    }
    return [r for r in full() if r["name"] in names] + override_checks()


def smoke():
    """Two tiny runs to check the setup (minutes): checks, not fitted."""
    return [
        run("smoke_slice_n4", "slice", 4, ranks=2, tstop=20, replay=0.05, fit=False),
        run(
            "smoke_lfp_n4",
            "slice",
            4,
            ranks=2,
            tstop=20,
            replay=0.05,
            lfp={"electrodes": 16, "method": "sum"},
            fit=False,
        ),
    ]


PROFILES = {"full": full, "quick": quick, "smoke": smoke}
