"""Tests for circuit utility functions (asset generation)."""

import json
import shutil
from unittest.mock import MagicMock, patch

import h5py
import libsonata
import pytest
from conntility import ConnectivityMatrix
from entitysdk import types
from PIL import Image

from obi_one.core.exception import OBIONEError
from obi_one.db_sdk.registration.circuit import register_circuit, register_circuit_from_metadata
from obi_one.db_sdk.registration.circuit.assets import COMPRESSED_CIRCUIT_FILENAME
from obi_one.scientific.library.circuit import Circuit
from obi_one.scientific.library.circuit_constants import TYPES_OF_CHEMICAL_SYNS
from obi_one.scientific.tasks.basic_connectivity_plots import task as basic_connectivity_plots
from obi_one.utils.circuit import (
    copy_mod_files,
    count_cells_in_simulation_node_set,
    generate_overview_figure,
    get_circuit_properties,
    get_circuit_size,
    has_electrical_cell_models,
    has_synapse_physiology,
    resolve_simulation_node_set_ids,
    run_basic_connectivity_plots,
    run_circuit_folder_compression,
    run_connectivity_matrix_extraction,
)

from tests.obi_one.scientific.library.simulation.neuron._fakes import make_fake_resolution
from tests.utils import CIRCUIT_DIR, DATA_DIR, MATRIX_DIR, SINGLE_NEURON_CIRCUIT_DIR

CIRCUIT_NAME = "N_10__top_nodes_dim6"
EDGE_POPULATION = "S1nonbarrel_neurons__S1nonbarrel_neurons__chemical"


def _copy_circuit(tmp_path, circuit_name=CIRCUIT_NAME):
    """Copy a test circuit into tmp_path for writable output.

    Returns the circuit_config.json path inside the copied structure.
    Layout: tmp_path / circuit_name / ...
    so that circuit_path.parents[1] == tmp_path (used as output_root).
    """
    dest = tmp_path / circuit_name
    shutil.copytree(CIRCUIT_DIR / circuit_name, dest)
    return dest / "circuit_config.json"


def test_run_circuit_folder_compression(tmp_path):
    """Helper compresses circuit_path.parent; use a tiny synthetic tree (not a real circuit)."""
    circuit_dir = tmp_path / "synthetic_circuit"
    circuit_dir.mkdir()
    circuit_path = circuit_dir / "circuit_config.json"
    circuit_path.write_text("{}")
    (circuit_dir / "payload.txt").write_text("compress me")

    result = run_circuit_folder_compression(
        circuit_path=circuit_path,
        circuit_name="test_compressed",
        output_root=tmp_path,
    )
    assert result.exists()
    assert result.suffix == ".gz"
    assert result.name == COMPRESSED_CIRCUIT_FILENAME
    assert result.stat().st_size > 0


def test_run_connectivity_matrix_extraction(tmp_path):
    """Test connectivity matrix extraction from a tiny circuit."""
    circuit_path = _copy_circuit(tmp_path)

    output_dir, config_file, edge_pop = run_connectivity_matrix_extraction(
        circuit_path=circuit_path,
        output_root=tmp_path,
    )
    assert output_dir.is_dir()
    assert config_file.exists()
    assert config_file.name == "matrix_config.json"
    assert len(edge_pop) > 0

    with config_file.open() as f:
        config = json.load(f)
    assert edge_pop in config


def test_run_basic_connectivity_plots(tmp_path, monkeypatch):
    """Test basic connectivity plot generation from a connectivity matrix."""
    # Same small-canvas patches as test_basic_connectivity_plots (4/16 of production).
    scale = 4 / 16
    monkeypatch.setattr(basic_connectivity_plots, "FULL_WIDTH", 4)
    monkeypatch.setattr(
        basic_connectivity_plots,
        "CIRCULAR_FIGSIZE",
        (
            basic_connectivity_plots.CIRCULAR_FIGSIZE[0] * scale,
            basic_connectivity_plots.CIRCULAR_FIGSIZE[1] * scale,
        ),
    )
    monkeypatch.setattr(
        basic_connectivity_plots,
        "PROPERTY_TABLE_FIGSIZE",
        (
            max(basic_connectivity_plots.PROPERTY_TABLE_FIGSIZE[0] * scale, 1.0),
            max(basic_connectivity_plots.PROPERTY_TABLE_FIGSIZE[1] * scale, 1.0),
        ),
    )

    # Set up a circuit_path (only used for naming, not for reading circuit data)
    circuit_dir = tmp_path / CIRCUIT_NAME
    circuit_dir.mkdir()

    # Set up matrix config pointing to existing test matrix
    matrix_dir = tmp_path / (CIRCUIT_NAME + "__CONN_MATRIX__")
    matrix_dir.mkdir()
    shutil.copy(MATRIX_DIR / CIRCUIT_NAME / "connectivity_matrix.h5", matrix_dir)
    matrix_config = matrix_dir / "matrix_config.json"
    matrix_config.write_text(
        json.dumps({EDGE_POPULATION: {"single": {"path": "connectivity_matrix.h5"}}})
    )

    plot_dir, plot_files = run_basic_connectivity_plots(
        matrix_config=matrix_config,
        edge_population=EDGE_POPULATION,
        output_root=tmp_path,
    )
    assert plot_dir.is_dir()
    assert len(plot_files) > 0
    for f in plot_files:
        assert (plot_dir / f).is_file()


def test_run_basic_connectivity_plots_missing_config(tmp_path):
    """Test error when matrix config file is missing."""
    with pytest.raises(OBIONEError, match=r"Connectivity matrix config file.*not found"):
        run_basic_connectivity_plots(
            matrix_config=tmp_path / "nonexistent" / "matrix_config.json",
            edge_population="default",
            output_root=tmp_path,
        )


def test_run_basic_connectivity_plots_missing_matrix(tmp_path):
    """Test error when matrix h5 file is missing."""
    config = tmp_path / "matrix_config.json"
    config.write_text('{"default": {"single": {"path": "missing.h5"}}}')

    with pytest.raises(OBIONEError, match=r"Connectivity matrix file.*not found"):
        run_basic_connectivity_plots(
            matrix_config=config,
            edge_population="default",
            output_root=tmp_path,
        )


def test_get_circuit_size_small_circuit():
    """Test scale and counts for a small (10-neuron) circuit."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_small", path=circuit_path)

    scale, num_nrn, num_syn, num_conn = get_circuit_size(c)

    assert scale == "small"
    assert num_nrn == 10
    assert num_syn > 0
    assert num_conn > 0
    assert num_conn <= num_syn  # connections <= synapses


def test_get_circuit_size_connection_count_matches_materialized_connections():
    """The streamed connection count equals the number of materialized connections."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_small", path=circuit_path)
    c_sonata = c.sonata_circuit
    npop_names = Circuit.get_node_population_names(c_sonata, incl_virtual=False, incl_point=False)
    edge_pops = [
        e
        for e in Circuit.get_edge_population_names(c_sonata, incl_virtual=False)
        if c_sonata.edges[e].source.name in npop_names
        and c_sonata.edges[e].target.name in npop_names
    ]
    expected = sum(
        len(
            list(
                c_sonata.edges[e].iter_connections(
                    target={"population": c_sonata.edges[e].target.name}
                )
            )
        )
        for e in edge_pops
    )

    _, _, _, num_conn = get_circuit_size(c)

    assert expected > 0
    assert num_conn == expected
    assert isinstance(num_conn, int)


def test_get_circuit_size_pair_circuit():
    """Test scale and counts for a pair (2-neuron) circuit."""
    circuit_path = str(CIRCUIT_DIR / "nbS1-O1-E2Sst-maxNsyn-HEX0-L5" / "circuit_config.json")
    c = Circuit(name="test_pair", path=circuit_path)

    scale, num_nrn, num_syn, num_conn = get_circuit_size(c)

    assert scale == "pair"
    assert num_nrn == 2
    assert num_syn > 0
    assert num_conn > 0


def test_get_circuit_size_single_neuron_circuit():
    """Test scale and counts for a single-neuron circuit."""
    circuit_path = str(
        SINGLE_NEURON_CIRCUIT_DIR
        / "SingleNeuronCircuit__top_nodes_dim6__IDX0"
        / "circuit_config.json"
    )
    c = Circuit(name="test_single", path=circuit_path)

    scale, num_nrn, _num_syn, _num_conn = get_circuit_size(c)

    assert scale == "single"
    assert num_nrn == 1


@pytest.mark.parametrize(
    ("circuit_dir", "circuit_name"),
    [
        (SINGLE_NEURON_CIRCUIT_DIR, "SingleNeuronCircuit__top_nodes_dim6__IDX0"),
        (CIRCUIT_DIR, "nbS1-O1-E2Sst-maxNsyn-HEX0-L5"),
        (CIRCUIT_DIR, "N_10__top_nodes_dim6"),
    ],
    ids=["single", "pair", "small"],
)
def test_get_circuit_size_scale_override_rejected_at_or_below_small(circuit_dir, circuit_name):
    """Test that scale_override is rejected for circuits computed as 'small' or smaller."""
    circuit_path = str(circuit_dir / circuit_name / "circuit_config.json")
    c = Circuit(name="test", path=circuit_path)

    # The override only applies above 'small' (microcircuit+); using it on a single/pair/small
    # circuit raises rather than silently ignoring the override.
    with pytest.raises(ValueError, match=r"scale_override should only be used for scales greater"):
        get_circuit_size(c, scale_override=types.CircuitScale.region)


def test_get_circuit_size_microcircuit_without_override():
    """Test that a microcircuit-scale circuit keeps the computed 'microcircuit' scale by default."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_micro", path=circuit_path)

    # Shrink the small-circuit threshold so the 10-neuron circuit is computed as "microcircuit".
    with patch("obi_one.utils.circuit.MAX_SMALL_MICROCIRCUIT_SIZE", 5):
        scale, num_nrn, _num_syn, _num_conn = get_circuit_size(c)

    assert scale == types.CircuitScale.microcircuit
    assert num_nrn == 10


def test_get_circuit_size_scale_override_applied_for_microcircuit():
    """Test that scale_override replaces the computed scale for a microcircuit-scale circuit."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_micro", path=circuit_path)

    # Shrink the small-circuit threshold so the 10-neuron circuit is computed as "microcircuit",
    # where the override does apply.
    with patch("obi_one.utils.circuit.MAX_SMALL_MICROCIRCUIT_SIZE", 5):
        scale, num_nrn, _num_syn, _num_conn = get_circuit_size(
            c, scale_override=types.CircuitScale.region
        )

    assert scale == types.CircuitScale.region
    assert num_nrn == 10


def test_generate_overview_figure_skipped_when_no_plots_dir(tmp_path):
    """Test that None is returned when no plots directory is provided (skip overview)."""
    output_file = tmp_path / "overview.png"

    result = generate_overview_figure(basic_plots_dir=None, output_file=output_file)

    assert result is None
    assert not output_file.exists()


def test_generate_overview_figure_skipped_when_no_circular_plot(tmp_path):
    """Test that None is returned when plots dir exists but has no circular plot."""
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir()
    output_file = tmp_path / "overview.png"

    result = generate_overview_figure(basic_plots_dir=plots_dir, output_file=output_file)

    assert result is None
    assert not output_file.exists()


def test_generate_overview_figure_with_circular_plot(tmp_path):
    """Test that circular plot is used when available."""
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir()
    # Create a dummy circular plot image
    img = Image.new("RGB", (123, 123), color="blue")
    img.save(plots_dir / "small_network_in_2D_circular.png")

    output_file = tmp_path / "overview.png"
    result = generate_overview_figure(basic_plots_dir=plots_dir, output_file=output_file)

    assert result == output_file
    assert output_file.exists()
    assert output_file.stat().st_size > 0
    img = Image.open(output_file)
    assert img.width == 123


def test_generate_overview_figure_with_circular_and_table(tmp_path):
    """Test that circular plot and table are merged when both available."""
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir()
    # Create dummy images
    img1 = Image.new("RGB", (123, 123), color="blue")
    img1.save(plots_dir / "small_network_in_2D_circular.png")
    img2 = Image.new("RGB", (321, 123), color="red")
    img2.save(plots_dir / "property_table_extra.png")

    output_file = tmp_path / "overview.png"
    result = generate_overview_figure(basic_plots_dir=plots_dir, output_file=output_file)

    assert result == output_file
    assert output_file.exists()
    # Merged image should be wider than either input
    merged = Image.open(output_file)
    assert merged.width == 444  # 123 + 321


def test_generate_overview_figure_raises_if_output_exists(tmp_path):
    """Test that error is raised when output file already exists and a figure is available."""
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir()
    # Create a circular plot so the function proceeds past the early return
    img = Image.new("RGB", (123, 123), color="blue")
    img.save(plots_dir / "small_network_in_2D_circular.png")

    # Create a dummy output image that already exists
    output_file = tmp_path / "overview.png"
    img.save(output_file)

    with pytest.raises(OBIONEError, match="already exists"):
        generate_overview_figure(basic_plots_dir=plots_dir, output_file=output_file)


def test_generate_overview_figure_raises_on_extension_mismatch(tmp_path):
    """Test that error is raised when output extension doesn't match figure extension."""
    plots_dir = tmp_path / "plots"
    plots_dir.mkdir()
    # Create a circular plot (png)
    img = Image.new("RGB", (123, 123), color="blue")
    img.save(plots_dir / "small_network_in_2D_circular.png")

    # Request a .jpg output — mismatch with .png source
    output_file = tmp_path / "overview.jpg"

    with pytest.raises(OBIONEError, match="does not match"):
        generate_overview_figure(basic_plots_dir=plots_dir, output_file=output_file)


def test_has_synapse_physiology_detects_listed_properties(monkeypatch):
    """True when an edge population has any listed property, False when none match."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_small", path=circuit_path)
    constants_module = "obi_one.utils.circuit.SYNAPSE_PHYSIOLOGY_PROPERTIES"

    monkeypatch.setattr(constants_module, ["conductance", "not_a_property"])
    assert has_synapse_physiology(c) is True

    monkeypatch.setattr(constants_module, ["not_a_property"])
    assert has_synapse_physiology(c) is False

    monkeypatch.setattr(constants_module, [])
    assert has_synapse_physiology(c) is False


def test_has_electrical_cell_models_detects_model_template():
    """True for a circuit with a non-empty model_template, matching get_circuit_properties."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_small", path=circuit_path)
    assert has_electrical_cell_models(c) is True


def test_has_electrical_cell_models_skips_types():
    """Populations of the skipped types don't count: here the NEST export's only templates."""
    export_dir = DATA_DIR / "simplified_circuits" / "N_10__top_nodes_dim6__lif_nest"
    c = Circuit(name="test_nest", path=str(export_dir / "circuit_config.json"))
    assert has_electrical_cell_models(c) is True
    assert has_electrical_cell_models(c, skip_types={"nest_point"}) is False


def test_get_circuit_properties_small_circuit():
    """Test properties for a small biophysical circuit with morphologies and e-models."""
    circuit_path = str(CIRCUIT_DIR / "N_10__top_nodes_dim6" / "circuit_config.json")
    c = Circuit(name="test_small", path=circuit_path)

    has_morphologies, has_point_neurons, has_electrical_cell_models, has_spines = (
        get_circuit_properties(c)
    )

    assert has_morphologies is True
    assert has_point_neurons is False
    assert has_electrical_cell_models is True
    assert has_spines is False


def test_get_circuit_properties_pair_circuit():
    """Test properties for a pair circuit with morphologies and e-models."""
    circuit_path = str(CIRCUIT_DIR / "nbS1-O1-E2Sst-maxNsyn-HEX0-L5" / "circuit_config.json")
    c = Circuit(name="test_pair", path=circuit_path)

    has_morphologies, has_point_neurons, has_electrical_cell_models, has_spines = (
        get_circuit_properties(c)
    )

    assert has_morphologies is True
    assert has_point_neurons is False
    assert has_electrical_cell_models is True
    assert has_spines is False


def test_get_circuit_properties_nest_point_circuit():
    """SONATA-extension NEST populations count as point neurons and chemical synapses."""
    node_pop = MagicMock(size=3, type="nest_point", property_names=[])
    edge_pop = MagicMock(size=5, type="nest_chemical", property_names=[])
    circuit = MagicMock()
    nodes, edges = circuit.sonata_circuit.nodes, circuit.sonata_circuit.edges
    nodes.population_names = ["nodes"]
    nodes.__getitem__.side_effect = lambda _: node_pop
    edges.population_names = ["edges"]
    edges.__getitem__.side_effect = lambda _: edge_pop

    has_morphologies, has_point_neurons, _, _ = get_circuit_properties(circuit)

    assert has_morphologies is False
    assert has_point_neurons is True
    assert "nest_chemical" in TYPES_OF_CHEMICAL_SYNS


def _circuit_with_morphology_names(tmp_path, population, components=None):
    """A circuit of two nodes that name a morphology, in a population configured as given."""
    with h5py.File(tmp_path / "nodes.h5", "w") as f:
        group = f.create_group("nodes/neurons")
        group.create_dataset("node_type_id", data=[0, 0], dtype="int64")
        group.create_dataset(
            "0/morphology", data=["dend-C1_axon-C2"] * 2, dtype=h5py.string_dtype()
        )
    nodes = {"nodes_file": str(tmp_path / "nodes.h5"), "populations": {"neurons": population}}
    path = tmp_path / "circuit_config.json"
    config = {"networks": {"nodes": [nodes], "edges": []}}
    if components is not None:
        config["components"] = components
    path.write_text(json.dumps(config))
    return Circuit(name="morphology_names", path=str(path))


BIOPHYSICAL = {"type": "biophysical", "biophysical_neuron_models_dir": "emodels_hoc"}


BRIAN2_POINT = {"type": "brian2_point", "point_neuron_models_dir": "models"}


@pytest.mark.parametrize(
    ("population", "components", "expected"),
    [
        # A Brian2 export may keep the morphology names of its source, but no morphology files
        (BRIAN2_POINT, None, False),
        # and its parent's `components`, where bluepysnap resolves "" to the config directory
        (BRIAN2_POINT, {"morphologies_dir": ""}, False),
        (BRIAN2_POINT, {"alternate_morphologies": {"h5v1": ""}}, False),
        ({"type": "nest_point", "point_neuron_models_dir": "models"}, None, False),
        ({"type": "virtual"}, None, False),
        ({**BIOPHYSICAL, "morphologies_dir": "morphologies"}, None, True),
        ({**BIOPHYSICAL, "alternate_morphologies": {"h5v1": "morphologies.h5"}}, None, True),
    ],
    ids=[
        "brian2_point",
        "brian2_point_empty_morphologies_dir",
        "brian2_point_empty_alternate_morphologies",
        "nest_point",
        "virtual",
        "morphologies_dir",
        "alternate_morphologies",
    ],
)
def test_get_circuit_properties_counts_no_morphology_names_of_point_populations(
    tmp_path, population, components, expected
):
    """Morphology names count only in populations that can have morphologies."""
    has_morphologies, *_ = get_circuit_properties(
        _circuit_with_morphology_names(tmp_path, population, components)
    )

    assert has_morphologies is expected


def test_get_circuit_properties_single_neuron_circuit():
    """Test properties for a single-neuron circuit (with empty virtual populations)."""
    circuit_path = str(
        SINGLE_NEURON_CIRCUIT_DIR
        / "SingleNeuronCircuit__top_nodes_dim6__IDX0"
        / "circuit_config.json"
    )
    c = Circuit(name="test_single", path=circuit_path)

    has_morphologies, has_point_neurons, has_electrical_cell_models, has_spines = (
        get_circuit_properties(c)
    )

    assert has_morphologies is True
    assert has_point_neurons is False
    assert has_electrical_cell_models is True
    assert has_spines is False


def test_run_connectivity_matrix_extraction_custom_edge_population(tmp_path):
    """Test that a custom edge_population name is used (and raises if invalid)."""
    circuit_path = _copy_circuit(tmp_path)

    with pytest.raises(Exception, match="nonexistent_population"):
        run_connectivity_matrix_extraction(
            circuit_path=circuit_path,
            output_root=tmp_path,
            edge_population="nonexistent_population",
        )


# --- scale_override (register_circuit) ---


class _FakeCircuitModel:
    """Stand-in for entitysdk ``models.Circuit`` that records kwargs as attributes."""

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


def _matching_brain_region_and_subject():
    """Brain region and subject mocks sharing a species (passes consistency check)."""
    species = MagicMock(id="species-id", name="Mus musculus")
    brain_region = MagicMock(species=species, name="SSp")
    subject = MagicMock(species=species, name="mouse-subject")
    return brain_region, subject


def _register_and_get_scale(scale_override):
    """Register the small test circuit and return the scale recorded on the circuit model."""
    circuit_path = CIRCUIT_DIR / CIRCUIT_NAME / "circuit_config.json"
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id="new-id")
    brain_region, subject = _matching_brain_region_and_subject()

    with (
        patch("obi_one.db_sdk.registration.circuit.register.models.Circuit", _FakeCircuitModel),
        patch("obi_one.db_sdk.registration.circuit.register.register_sonata_circuit_asset"),
        patch("obi_one.db_sdk.registration.circuit.register.generate_additional_circuit_assets"),
    ):
        register_circuit(
            client=client,
            circuit_path=str(circuit_path),
            name="test_circuit",
            description="A test circuit",
            build_category="computational_model",
            brain_region=brain_region,
            subject=subject,
            target_simulator="NEURON",
            scale_override=scale_override,
            dry_run=False,
            skip_validation=True,
        )

    return client.register_entity.call_args.args[0].scale


def test_register_circuit_scale_override_rejected_for_small_circuit():
    """Test that scale_override raises (via get_circuit_size) for a 'small' circuit."""
    # N_10 is auto-computed as "small"; the override is invalid at/below small scale, so
    # register_circuit propagates the ValueError raised by get_circuit_size.
    with pytest.raises(ValueError, match=r"scale_override should only be used for scales greater"):
        _register_and_get_scale(types.CircuitScale.region)


def test_register_circuit_scale_override_applied_for_microcircuit():
    """Test that register_circuit forwards scale_override and it wins for a microcircuit."""
    # Shrink the small-circuit threshold so N_10 is computed as "microcircuit", where the
    # override applies. This proves register_circuit forwards scale_override to get_circuit_size.
    with patch("obi_one.utils.circuit.MAX_SMALL_MICROCIRCUIT_SIZE", 5):
        scale = _register_and_get_scale(types.CircuitScale.region)
    assert scale == types.CircuitScale.region


def test_register_circuit_without_scale_override_uses_computed_scale():
    """Test that the auto-computed scale ("small") is used when no override is given."""
    assert _register_and_get_scale(None) == types.CircuitScale.small


def test_register_circuit_from_metadata_forwards_scale_override():
    """Test that a scale_override in the metadata dict is forwarded to register_circuit."""
    client = MagicMock()
    metadata = {
        "name": "test",
        "description": "test",
        "build_category": "computational_model",
        "species": "Mus musculus",
        "subject": "mouse-subject",
        "brain_region": "SSp",
        "brain_region_hierarchy": "test-hierarchy",
        "target_simulator": "NEURON",
        "scale_override": types.CircuitScale.whole_brain,
    }

    with (
        patch("obi_one.db_sdk.registration.circuit.register.check_if_circuit_exists"),
        patch("obi_one.db_sdk.registration.circuit.register.get_subject"),
        patch("obi_one.db_sdk.registration.circuit.register.get_brain_region_hierarchy"),
        patch("obi_one.db_sdk.registration.circuit.register.check_hierarchy_species"),
        patch("obi_one.db_sdk.registration.circuit.register.get_brain_region"),
        patch("obi_one.db_sdk.registration.circuit.register.get_license"),
        patch("obi_one.db_sdk.registration.circuit.register.get_root_circuit"),
        patch("obi_one.db_sdk.registration.circuit.register.get_parent_circuit"),
        patch("obi_one.db_sdk.registration.circuit.register.get_exp_date"),
        patch("obi_one.db_sdk.registration.circuit.register.register_circuit") as mock_register,
    ):
        register_circuit_from_metadata(
            client=client,
            circuit_metadata=metadata,
            circuit_path="/some/path",
        )

    assert mock_register.call_args.kwargs["scale_override"] == types.CircuitScale.whole_brain


# --- copy_mod_files ---


def _make_mock_circuit_with_mods(tmp_path, mod_files):
    """Create source mod files and return mocked snap objects for copy_mod_files."""
    source_dir = tmp_path / "source_mods"
    source_dir.mkdir()
    for name in mod_files:
        (source_dir / name).write_text(f"NEURON {{ SUFFIX {name} }}")

    dest_dir = tmp_path / "dest_mods"

    # Mock original circuit
    original_circuit = MagicMock()
    original_circuit.nodes.__getitem__.return_value.config.get.return_value = str(source_dir)

    # Mock target population
    pop = MagicMock()
    pop.config.get.return_value = str(dest_dir)
    pop.size = 5

    return pop, original_circuit, source_dir, dest_dir


def test_copy_mod_files_copies_all_mod_files(tmp_path):
    """Test that all .mod files are copied from source to destination."""
    mod_files = ["Ca_HVA2.mod", "Ih.mod", "NaTg.mod"]
    pop, original_circuit, _, dest_dir = _make_mock_circuit_with_mods(tmp_path, mod_files)

    copy_mod_files("pop_A", pop, original_circuit)

    assert dest_dir.exists()
    for name in mod_files:
        assert (dest_dir / name).exists()
        assert (dest_dir / name).read_text() == f"NEURON {{ SUFFIX {name} }}"


def test_copy_mod_files_skips_existing(tmp_path):
    """Test that existing files in destination are not overwritten."""
    mod_files = ["Ca_HVA2.mod"]
    pop, original_circuit, _, dest_dir = _make_mock_circuit_with_mods(tmp_path, mod_files)

    # Pre-create destination with different content
    dest_dir.mkdir(parents=True)
    (dest_dir / "Ca_HVA2.mod").write_text("ORIGINAL CONTENT")

    copy_mod_files("pop_A", pop, original_circuit)

    # Should NOT be overwritten
    assert (dest_dir / "Ca_HVA2.mod").read_text() == "ORIGINAL CONTENT"


def test_copy_mod_files_no_source_dir():
    """Test early return when mechanisms_dir is not configured."""
    original_circuit = MagicMock()
    original_circuit.nodes.__getitem__.return_value.config.get.return_value = None

    pop = MagicMock()

    # Should return without error
    copy_mod_files("pop_A", pop, original_circuit)

    # dest_dir should never be accessed
    pop.config.get.assert_not_called()


def test_copy_mod_files_source_dir_does_not_exist(tmp_path):
    """Test early return when mechanisms_dir path does not exist on disk."""
    original_circuit = MagicMock()
    original_circuit.nodes.__getitem__.return_value.config.get.return_value = str(
        tmp_path / "nonexistent"
    )

    pop = MagicMock()

    # Should return without error
    copy_mod_files("pop_A", pop, original_circuit)

    pop.config.get.assert_not_called()


def test_copy_mod_files_empty_source_dir(tmp_path):
    """Test early return when source directory exists but has no .mod files."""
    pop, original_circuit, _, dest_dir = _make_mock_circuit_with_mods(tmp_path, [])

    copy_mod_files("pop_A", pop, original_circuit)

    # Destination directory should not be created
    assert not dest_dir.exists()


class TestNodeSetResolution:
    """Resolve a simulation's node set to concrete IDs regardless of definition shape.

    Regression tests for the ``KeyError: 'node_id'`` that occurred when a simulation
    targeted a node set defined symbolically (by property) or as a compound reference
    rather than as an explicit ``node_id`` list. Also covers node sets defined only in
    the simulation's own ``node_sets_file`` (not present in the circuit).
    """

    @pytest.fixture
    def circuit_config(self):
        return (CIRCUIT_DIR / CIRCUIT_NAME / "circuit_config.json").resolve()

    def _make_simulation(self, tmp_path, circuit_config, *, node_set, extra_node_sets=None):
        """Build a minimal SONATA simulation config over the real tiny circuit.

        ``extra_node_sets`` are written to the simulation's own node_sets_file to
        exercise simulation-level node sets that are not defined in the circuit.
        Returns a ``libsonata.SimulationConfig``.
        """
        sim_node_sets = dict(extra_node_sets or {})
        node_sets_path = tmp_path / "node_sets.json"
        node_sets_path.write_text(json.dumps(sim_node_sets))

        sim_cfg = {
            "version": 1,
            "network": str(circuit_config),
            "node_sets_file": str(node_sets_path),
            "node_set": node_set,
            "run": {"tstop": 10.0, "dt": 0.025, "random_seed": 1},
            "conditions": {"v_init": -65.0},
        }
        sim_cfg_path = tmp_path / "simulation_config.json"
        sim_cfg_path.write_text(json.dumps(sim_cfg))
        return libsonata.SimulationConfig.from_file(str(sim_cfg_path))

    def test_count_resolved_id_node_set(self, tmp_path, circuit_config):
        # "All" is a compound node set (list of mtypes) in the circuit.
        sim = self._make_simulation(tmp_path, circuit_config, node_set="All")
        assert count_cells_in_simulation_node_set(sim, "All") == 10

    def test_count_compound_reference_node_set(self, tmp_path, circuit_config):
        # "Mosaic" -> ["All"]: a compound reference to another node set.
        sim = self._make_simulation(tmp_path, circuit_config, node_set="Mosaic")
        assert count_cells_in_simulation_node_set(sim, "Mosaic") == 10

    def test_count_symbolic_property_node_set(self, tmp_path, circuit_config):
        # "Excitatory" -> {"synapse_class": "EXC"}: symbolic, no explicit node_id list.
        # Previously raised KeyError: 'node_id'.
        sim = self._make_simulation(tmp_path, circuit_config, node_set="Excitatory")
        assert count_cells_in_simulation_node_set(sim, "Excitatory") == 9

    def test_count_simulation_only_symbolic_node_set(self, tmp_path, circuit_config):
        # A symbolic node set defined ONLY in the simulation's node_sets_file,
        # not present in the circuit. This is the case the circuit-only resolution
        # would have missed.
        sim = self._make_simulation(
            tmp_path,
            circuit_config,
            node_set="MySimOnlySet",
            extra_node_sets={"MySimOnlySet": {"synapse_class": "EXC"}},
        )
        circuit_ns = libsonata.NodeSets.from_file(
            libsonata.CircuitConfig.from_file(sim.network).node_sets_path
        )
        assert "MySimOnlySet" not in circuit_ns.names
        assert count_cells_in_simulation_node_set(sim, "MySimOnlySet") == 9

    def test_resolve_returns_ids_per_population(self, tmp_path, circuit_config):
        sim = self._make_simulation(tmp_path, circuit_config, node_set="All")
        resolved = resolve_simulation_node_set_ids(sim, "All")
        assert sum(len(ids) for ids in resolved.values()) == 10
        # Only populations in which the node set resolves are included.
        assert all(len(ids) > 0 for ids in resolved.values())

    def test_missing_node_set_raises_keyerror(self, tmp_path, circuit_config):
        sim = self._make_simulation(tmp_path, circuit_config, node_set="All")
        with pytest.raises(KeyError, match="Node set 'DoesNotExist' not found"):
            count_cells_in_simulation_node_set(sim, "DoesNotExist")

    def test_population_that_raises_is_skipped(self, monkeypatch):
        # If materialize raises SonataError for a population, that population is
        # skipped and resolution continues with the others.
        simulation_config, node_sets, circuit_config = make_fake_resolution(
            {"MySet": {"popA": [1, 2, 3]}},
            node_set="MySet",
            raising_populations=["popB"],
        )
        monkeypatch.setattr(
            "obi_one.utils.circuit._merged_simulation_node_sets",
            lambda _sim_cfg: (node_sets, circuit_config),
        )
        resolved = resolve_simulation_node_set_ids(simulation_config, "MySet")
        assert resolved == {"popA": [1, 2, 3]}
        assert count_cells_in_simulation_node_set(simulation_config, "MySet") == 3


def _strip_node_fields(circuit_path):
    """Keep only model_template and model_type, as in point-neuron (e.g. NEST) exports."""
    nodes_file = circuit_path.parent / "S1nonbarrel_neurons" / "nodes.h5"
    with h5py.File(nodes_file, "r+") as f:
        group = f["nodes/S1nonbarrel_neurons/0"]
        kept = {"model_template", "model_type", "dynamics_params", "@library"}
        for name in [name for name in group if name not in kept]:
            del group[name]
        library = group["@library"]
        for name in [name for name in library if name not in {"model_template", "model_type"}]:
            del library[name]


def test_run_connectivity_matrix_extraction_without_node_fields(tmp_path):
    """Without descriptive node fields the matrix still gets a node table: model_template."""
    circuit_path = _copy_circuit(tmp_path)
    _strip_node_fields(circuit_path)

    output_dir, _, edge_pop = run_connectivity_matrix_extraction(
        circuit_path=circuit_path,
        output_root=tmp_path,
        edge_population=EDGE_POPULATION,
    )

    matrix_file = output_dir / edge_pop / "single" / "connectivity_matrix.h5"
    cmat = ConnectivityMatrix.from_h5(str(matrix_file))
    assert "model_template" in cmat.vertex_properties
    assert len(cmat) == 10


def test_run_basic_connectivity_plots_without_node_fields(tmp_path, monkeypatch):
    """A matrix of nodes without positions or synapse class gets every plot but the x-y one."""
    monkeypatch.setattr(basic_connectivity_plots, "FULL_WIDTH", 4)
    circuit_path = _copy_circuit(tmp_path)
    _strip_node_fields(circuit_path)
    _, matrix_config, edge_pop = run_connectivity_matrix_extraction(
        circuit_path=circuit_path,
        output_root=tmp_path / "matrix",
        edge_population=EDGE_POPULATION,
    )

    plot_dir, plot_files = run_basic_connectivity_plots(
        matrix_config=matrix_config,
        edge_population=edge_pop,
        output_root=tmp_path / "plots",
    )

    assert "small_network_in_2D.png" not in plot_files
    assert "small_network_in_2D_circular.png" in plot_files
    assert "property_table_extra.png" in plot_files
    for f in plot_files:
        assert (plot_dir / f).is_file()
