# Static copy of the sonata_simplify algorithm metadata, so the API and the form schema
# don't need the private sonata-simplify package installed (it is only in the launch env).
# test_metadata_matches_sonata_simplify and test_simplified_model_etypes_match_sonata_simplify
# check for drift when sonata-simplify is installed.

# Maps compound name -> (base_algorithm, exporter_name or None).
# Brian2 currently supports AdEx; other point-neuron algorithms use NEST.
# "nest:<model>" exporters write the SONATA-extension NEST format (see exporter_kwargs in task.py).
# LIF and GLIF use the conductance-based NEST models: the current-based ones (iaf_psc_alpha,
# glif_psc) need each conductance turned into a current at the resting potential, which
# overestimates excitation and underestimates inhibition near threshold.
ALGORITHM_EXPORT_MAP: dict[str, tuple[str, str | None]] = {
    "single_compartment": ("single_compartment", None),
    "lif_nest": ("lif", "nest:iaf_cond_alpha"),
    "adex_nest": ("adex", "nest:aeif_cond_alpha"),
    "adex_brian2": ("adex", "brian2:adex"),
    "izhikevich_nest": ("izhikevich", "nest:izhikevich"),
    "glif_nest": ("glif", "nest:glif_cond"),
    "gif_nest": ("gif", "nest:gif_cond_exp"),
    "neuron_reduce": ("neuron_reduce", None),
    "neat_reduction": ("neat_reduction", None),
    "rossert_detailed": ("rossert_detailed", None),
    "rossert_gif": ("rossert_gif", None),
}

_NMDA_LIMITATION = (
    " Limitation: excitatory synapses are modelled as AMPA-only — the NMDA component"
    " (~40 % of excitatory charge at rest) is not represented."
)

# Base-algorithm titles and descriptions (from sonata_simplify 0.4.1).
BASE_ALGORITHM_TITLES: dict[str, str] = {
    "single_compartment": "Single-Compartment with Synapse Relocation",
    "lif": "Leaky Integrate-and-Fire (LIF)",
    "adex": "Adaptive Exponential Integrate-and-Fire (AdEx)",
    "izhikevich": "Izhikevich",
    "glif": "Generalized Leaky Integrate-and-Fire (GLIF)",
    "gif": "Generalized Integrate-and-Fire (GIF)",
    "neuron_reduce": "Neuron_Reduce Impedance-Based Reduction",
    "neat_reduction": "NEAT Compartment Reduction (experimental)",
    "rossert_detailed": "Rössert soma-corrected (detailed morphology)",
    "rossert_gif": "Rössert GIF point neurons (fitted)",
}

BASE_ALGORITHM_DESCRIPTIONS: dict[str, str] = {
    "single_compartment": (
        "Reduces each biophysical morphology to a single-compartment sphere and relocates all"
        " synapses to the soma. Computes Rössert-style correction filters to preserve"
        " dendritic filtering effects. The output is a SONATA circuit with simplified"
        " point-neuron cell models that retain active and passive biophysical properties."
        " Best for: simulations where dendritic computation is captured by filters rather"
        " than explicit morphology."
    ),
    "lif": (
        "Converts to leaky integrate-and-fire (LIF) point neurons using literature-template"
        " capacitance and reset/refractory parameters — NOT fitted to the detailed cell."
        " Only input resistance, resting potential, rheobase-derived threshold and synaptic"
        " kinetics are derived from the circuit (C_m is measured-derived only when an etype"
        " supplies membrane_time_constant_ms). No morphology, no synapse relocation, no"
        " filter computation. Best for: large-scale rate-coded or spiking network"
        " simulations where biological detail is not needed." + _NMDA_LIMITATION
    ),
    "adex": (
        "Converts to adaptive exponential integrate-and-fire (AdEx) point neurons using"
        " literature-template capacitance and adaptation parameters (Delta_T, a, b, tau_w)"
        " — NOT fitted to the detailed cell. Only input resistance (g_L), resting potential"
        " (E_L), rheobase-derived threshold and synaptic kinetics are derived from the"
        " circuit. No morphology, no synapse relocation, no filter computation. Best for:"
        " simulations requiring spike-frequency adaptation without full morphological"
        " detail." + _NMDA_LIMITATION
    ),
    "izhikevich": (
        "Converts to Izhikevich point neurons (2 variables, 4 parameters) using"
        " literature-template presets selected by an explicit per-etype map — NOT fitted to"
        " the detailed cell (the dimensionless model ignores R_in and V_rest entirely; only"
        " synaptic kinetics are circuit-derived). Unknown etypes raise rather than being"
        " heuristically classified. No morphology, no synapse relocation, no filter"
        " computation. Best for: large-scale simulations requiring diverse firing patterns"
        " at minimal computational cost." + _NMDA_LIMITATION
    ),
    "glif": (
        "Converts to generalized leaky integrate-and-fire (GLIF) point neurons using"
        " literature-template capacitance and after-spike/ threshold-adaptation parameters"
        " — NOT fitted to the detailed cell. Only input resistance (g_L), resting potential"
        " (E_L), rheobase-derived threshold and synaptic kinetics are derived from the"
        " circuit. Supports GLIF levels 1\N{EN DASH}5; default is GLIF3. No morphology, no synapse"
        " relocation, no filter computation. Best for: simulations aligned with the Allen"
        " Brain Cell Atlas GLIF neuron models." + _NMDA_LIMITATION
    ),
    "gif": (
        "Converts to generalized integrate-and-fire (GIF) point neurons using"
        " literature-template capacitance, threshold and spike-triggered kernel parameters"
        " — NOT fitted to the detailed cell. Only input resistance (g_L), resting potential"
        " (E_L), rheobase-derived threshold and synaptic kinetics are derived from the"
        " circuit. No morphology, no synapse relocation, no filter computation. Best for:"
        " simulations requiring stochastic spiking with adaptation, compatible with the"
        " Gerstner lab framework. For trace-fitted GIF cells with soma relocation and"
        " synaptic correction filters use rossert_gif instead." + _NMDA_LIMITATION
    ),
    "neuron_reduce": (
        "Reduces each dendritic subtree of the biophysical ME-models to an equivalent"
        " cylinder with the neuron-reduce package (Amsalem et al. 2020), keeping soma, axon"
        " and the dendritic channel distribution. Afferent synapses are remapped onto the"
        " reduced cylinders by transfer-impedance matching. The output is a BBP SONATA"
        " circuit of reduced multi-compartment ME-models (generated HOC templates, reduced"
        " SWC, original MOD files). Holding, threshold, input resistance and resting"
        " potential are re-measured on the reduced cells (validate-then-shift, 5% tolerance)"
        " and recorded in a per-model manifest. Requires the optional 'reduction' extra"
        " (neuron-reduce + NEURON)."
    ),
    "neat_reduction": (
        "Analytically reduces the dendritic tree of each biophysical ME-model to a few"
        " compartments with the NEAT library, preserving transfer impedance at selected"
        " fit locations. Afferent synapses are remapped onto the reduced compartments"
        " with a DC transfer-impedance conductance rescale. The output is a BBP SONATA"
        " circuit of reduced multi-compartment ME-models (generated HOC template,"
        " reduced SWC, generated channel MOD files) for NEURON. Holding, threshold,"
        " input resistance and resting potential are re-measured on the reduced cells"
        " (validate-then-shift) and recorded in a per-model manifest. Requires the"
        " optional 'reduction' extra (nest-neat + NEURON)."
    ),
    "rossert_detailed": (
        "Stage 1 of Rössert et al. 2017 (soma-corrected network). Cells keep their detailed"
        " morphology, HOC templates, mechanisms and dynamics — only synapses are simplified:"
        " every afferent synapse moves to the soma and carries the Rössert low-pass correction"
        " filter (tau_corr/w_corr plus multi-pole fields) computed on the detailed cell at its"
        " own holding current. Per-edge filter_status/filter_rms metadata records fit quality."
        " At runtime the bundled ProbFilt*.mod mechanisms apply the filter; a template"
        " simulation config with modoverride is written. Filters run in NEURON via"
        " BlueCelluLab. Best for: validating the synaptic correction in isolation before"
        " committing to a point-neuron model (see rossert_gif)."
    ),
    "rossert_gif": (
        "Stage 2 of Rössert et al. 2017: each detailed cell is replaced by a GIF point neuron"
        " (Pozzorini et al. 2015) FITTED to somatic traces recorded at the rossert_detailed"
        " operating point (holding current + depolarised levels, optional TTX subthreshold"
        " traces and Poisson projection replay). Synapses get the same soma relocation +"
        " correction filters as rossert_detailed. The fitted 20-parameter GIF vector is baked"
        " into per-node GifPoint_<gid>.hoc templates (passive sphere + GifCurrent2) and stored"
        " in dynamics_params; gif_fit_report.json records metrics. Backends: 'in_package'"
        " (built-in scipy fitter) or 'external' (pre-fitted per-node HDF5/JSON vectors). Fit"
        " failures follow failure_policy: 'error' (default), 'etype_fallback' or"
        " 'report_only' — never silently templated. Best for: the paper's full simplification"
        " — large speedup while keeping stochastic spiking, adaptation and filtered synaptic"
        " input."
    ),
}

# Base algorithms that can simplify only a node set (sonata_simplify capability).
NODE_SELECTION_ALGORITHMS = frozenset({"single_compartment", "rossert_detailed", "rossert_gif"})

# Base algorithms that convert each neuron with the simplified model of its e-type
# (sonata_simplify capability needs_simplified_params).
SIMPLIFIED_MODEL_ALGORITHMS = frozenset(
    {"single_compartment", "lif", "adex", "izhikevich", "glif", "gif"}
)

# E-types with a simplified model in sonata_simplify's bundled data/simplified_parameters.json
# (sonata-simplify 0.4.1). OBI-One passes no parameters file of its own, so these are the only
# e-types the SIMPLIFIED_MODEL_ALGORITHMS can simplify.
SIMPLIFIED_MODEL_ETYPES = frozenset(
    {"bAC", "bIR", "bNAC", "bSTUT", "cACint", "cADpyr", "cIR", "cNAC", "cSTUT", "dNAC", "dSTUT"}
)

_SIMULATOR_SUFFIX = {None: "NEURON", "nest": "NEST", "brian2": "Brian2"}

# Display titles for compound names, with the simulator suffix used by OBI-One.
ALGORITHM_EXPORT_TITLES: dict[str, str] = {
    name: (
        f"{BASE_ALGORITHM_TITLES[base]}"
        f" ({_SIMULATOR_SUFFIX[exporter.split(':')[0] if exporter else None]})"
    )
    for name, (base, exporter) in ALGORITHM_EXPORT_MAP.items()
}

# Descriptions are shared by all simulator variants of the same base algorithm.
ALGORITHM_EXPORT_DESCRIPTIONS: dict[str, str] = {
    name: BASE_ALGORITHM_DESCRIPTIONS[base] for name, (base, _) in ALGORITHM_EXPORT_MAP.items()
}


def algorithm_supports_node_selection(algorithm_name: str) -> bool:
    """Whether sonata_simplify can simplify only a node set with this compound algorithm."""
    base_algorithm, _ = ALGORITHM_EXPORT_MAP[algorithm_name]
    return base_algorithm in NODE_SELECTION_ALGORITHMS


def algorithm_needs_simplified_models(algorithm_name: str) -> bool:
    """Whether this compound algorithm needs a simplified model for each neuron's e-type."""
    base_algorithm, _ = ALGORITHM_EXPORT_MAP[algorithm_name]
    return base_algorithm in SIMPLIFIED_MODEL_ALGORITHMS
