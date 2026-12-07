from pathlib import Path

import matplotlib as mpl
import numpy as np
import pytest
from pydantic import ValidationError

from obi_one.core.path import NamedPath
from obi_one.core.run_tasks import run_tasks_for_generated_scan
from obi_one.core.scan_generation import GridScanGenerationTask
from obi_one.scientific.tasks.basic_connectivity_plots import task as basic_connectivity_plots
from obi_one.scientific.tasks.basic_connectivity_plots.config import (
    BasicConnectivityPlotsScanConfig,
)
from obi_one.scientific.tasks.basic_connectivity_plots.task import BasicConnectivityPlotsTask

mpl.use("Agg")
import matplotlib.pyplot as plt
from conntility import ConnectivityMatrix

from tests.utils import DATA_DIR, MATRIX_DIR

_DUMMY_MATRIX = NamedPath(name="dummy", path="dummy.h5")


def test_property_table_requires_rendering_colors():
    with pytest.raises(ValidationError, match=r"discrete colormap|color map file"):
        BasicConnectivityPlotsScanConfig.Initialize(
            matrix_path=_DUMMY_MATRIX,
            plot_types=("property_table",),
        )


def test_property_table_custom_cmap_requires_existing_color_file():
    with pytest.raises(ValidationError, match="rendering_color_file is not an existing file"):
        BasicConnectivityPlotsScanConfig.Initialize(
            matrix_path=_DUMMY_MATRIX,
            plot_types=("property_table",),
            rendering_cmap="custom",
            rendering_color_file="does_not_exist.csv",
        )


def test_property_table_rejects_non_discrete_colormap():
    with pytest.raises(ValidationError, match="discrete color map"):
        BasicConnectivityPlotsScanConfig.Initialize(
            matrix_path=_DUMMY_MATRIX,
            plot_types=("property_table",),
            rendering_cmap="jet",
        )


def test_property_table_accepts_discrete_colormap():
    init = BasicConnectivityPlotsScanConfig.Initialize(
        matrix_path=_DUMMY_MATRIX,
        plot_types=("property_table",),
        rendering_cmap="tab10",
    )
    assert init.rendering_cmap == "tab10"


def test_non_property_table_skips_rendering_color_checks():
    init = BasicConnectivityPlotsScanConfig.Initialize(
        matrix_path=_DUMMY_MATRIX,
        plot_types=("nodes",),
    )
    assert init.rendering_cmap is None


# Production FULL_WIDTH is 16; 4 is the smallest that keeps full_width // 3 > 0 in helpers.
_TEST_FIGSIZE_SCALE = 4 / 16


def _patch_small_plot_figsizes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink module figure-size constants so tests export smaller canvases."""
    monkeypatch.setattr(basic_connectivity_plots, "FULL_WIDTH", 4)
    monkeypatch.setattr(
        basic_connectivity_plots,
        "CIRCULAR_FIGSIZE",
        (
            basic_connectivity_plots.CIRCULAR_FIGSIZE[0] * _TEST_FIGSIZE_SCALE,
            basic_connectivity_plots.CIRCULAR_FIGSIZE[1] * _TEST_FIGSIZE_SCALE,
        ),
    )
    monkeypatch.setattr(
        basic_connectivity_plots,
        "PROPERTY_TABLE_FIGSIZE",
        (
            max(basic_connectivity_plots.PROPERTY_TABLE_FIGSIZE[0] * _TEST_FIGSIZE_SCALE, 1.0),
            max(basic_connectivity_plots.PROPERTY_TABLE_FIGSIZE[1] * _TEST_FIGSIZE_SCALE, 1.0),
        ),
    )


def test_basic_connectivity_plots(tmp_path, monkeypatch):
    """E2E over both matrices and all plot types; png only (pdf/svg covered in smoke)."""
    _patch_small_plot_figsizes(monkeypatch)

    matrix_list = [
        NamedPath(
            name="N_10__top_nodes_dim6",
            path=str(MATRIX_DIR / "N_10__top_nodes_dim6" / "connectivity_matrix.h5"),
        ),
        NamedPath(
            name="N_10__top_rc_nodes_dim2_rc",
            path=str(MATRIX_DIR / "N_10__top_rc_nodes_dim2_rc" / "connectivity_matrix.h5"),
        ),
    ]

    plot_init = BasicConnectivityPlotsScanConfig.Initialize(
        matrix_path=matrix_list,
        plot_formats=("png",),
        rendering_cmap="custom",
        rendering_color_file=str(DATA_DIR / "colors_tab10.csv"),
        dpi=72,
    )
    basic_connectivity_plots_form = BasicConnectivityPlotsScanConfig(initialize=plot_init)

    grid_scan = GridScanGenerationTask(
        form=basic_connectivity_plots_form,
        output_root=tmp_path / "grid_scan",
        coordinate_directory_option="VALUE",
    )
    grid_scan.execute()
    run_tasks_for_generated_scan(grid_scan)

    instances = grid_scan.single_configs
    assert len(instances) == 2
    for instance in instances:
        out_path = tmp_path / grid_scan.output_root / instance.initialize.matrix_path.name
        assert (out_path / "size.npy").exists()
        assert (out_path / "network_global_stats.png").exists()
        assert (out_path / "network_pathway_stats.png").exists()
        assert (out_path / "node_stats.png").exists()
        assert (out_path / "property_table.png").exists()
        assert (out_path / "small_adj_and_stats.png").exists()
        assert (out_path / "small_network_in_2D.png").exists()


def test_basic_connectivity_plots_pdf_svg_smoke(tmp_path, monkeypatch):
    """One matrix, one small plot type, real pdf+svg export (e2e stays png-only)."""
    _patch_small_plot_figsizes(monkeypatch)

    plot_init = BasicConnectivityPlotsScanConfig.Initialize(
        matrix_path=NamedPath(
            name="N_10__top_nodes_dim6",
            path=str(MATRIX_DIR / "N_10__top_nodes_dim6" / "connectivity_matrix.h5"),
        ),
        plot_formats=("pdf", "svg"),
        plot_types=("property_table",),
        rendering_cmap="custom",
        rendering_color_file=str(DATA_DIR / "colors_tab10.csv"),
        dpi=72,
    )
    form = BasicConnectivityPlotsScanConfig(initialize=plot_init)
    grid_scan = GridScanGenerationTask(
        form=form,
        output_root=tmp_path / "grid_scan",
        coordinate_directory_option="VALUE",
    )
    grid_scan.execute()
    run_tasks_for_generated_scan(grid_scan)

    assert len(grid_scan.single_configs) == 1
    out_path = Path(grid_scan.single_configs[0].coordinate_output_root)
    assert (out_path / "property_table.pdf").exists()
    assert (out_path / "property_table.svg").exists()


def _circular_overview_axes(conn, tmp_path, monkeypatch):
    """Run network_in_2D_circular_plot and capture the figure's axes before it is closed.

    Returns a list of (axison, has_content, legend_label_texts) per axis. The task saves
    and closes the figure internally, so plt.close is patched to snapshot it first.
    """
    captured = {}
    original_close = plt.close

    def spy_close(*args, **kwargs):
        fig = plt.gcf()
        captured["axes"] = [
            (
                ax.axison,
                bool(ax.texts or ax.images or ax.patches or ax.lines or ax.collections),
                [t.get_text() for t in ax.texts if t.get_text() in {"EXC", "INH"}],
            )
            for ax in fig.axes
        ]
        return original_close(*args, **kwargs)

    monkeypatch.setattr(plt, "close", spy_close)
    BasicConnectivityPlotsTask.network_in_2D_circular_plot(
        plot_formats=("png",),
        dpi=50,
        size=conn.matrix.shape,
        n_max_2d_plot=10_000,
        conn=conn,
        dir_path=tmp_path,
    )
    return captured.get("axes", [])


def _circular_overview_labels_and_empty(conn, tmp_path, monkeypatch):
    """Return (sorted legend labels, indices of visible-but-empty axes)."""
    axes = _circular_overview_axes(conn, tmp_path, monkeypatch)
    legend_labels = sorted(label for _, _, texts in axes for label in texts)
    visible_empty = [
        i for i, (axison, has_content, _) in enumerate(axes) if axison and not has_content
    ]
    return legend_labels, visible_empty


@pytest.mark.parametrize(
    ("matrix_name", "expected_labels"),
    [
        ("N_10__top_rc_nodes_dim2_rc", ["EXC"]),
        ("N_10__top_nodes_dim6", ["EXC", "INH"]),
    ],
)
def test_circular_overview_single_class_legend(matrix_name, expected_labels, tmp_path, monkeypatch):
    # Regression guard: the circular overview image shares the plot_smallMC legend
    # construction. With a single synapse class it used to leave an empty, still-visible
    # legend axis where the second class marker would go.
    conn = ConnectivityMatrix.from_h5(str(MATRIX_DIR / matrix_name / "connectivity_matrix.h5"))
    assert sorted(conn.vertices["synapse_class"].unique()) == expected_labels

    legend_labels, visible_empty = _circular_overview_labels_and_empty(conn, tmp_path, monkeypatch)

    assert legend_labels == expected_labels
    # The single-class bug surfaced as a framed-but-empty legend axis.
    assert visible_empty == []


def _matrix_without(columns, tmp_path):
    """Copy of the N_10__top_nodes_dim6 matrix whose node table lacks `columns`."""
    conn = ConnectivityMatrix.from_h5(
        str(MATRIX_DIR / "N_10__top_nodes_dim6" / "connectivity_matrix.h5")
    )
    conn._vertex_properties = conn._vertex_properties.drop(columns=list(columns))
    path = tmp_path / "connectivity_matrix.h5"
    conn.to_h5(str(path))
    return NamedPath(name="N_10__top_nodes_dim6", path=str(path))


def test_basic_connectivity_plots_without_synapse_class_or_positions(tmp_path, monkeypatch):
    """Point-neuron circuits may lack synapse_class and x/y/z: plot what can be plotted."""
    _patch_small_plot_figsizes(monkeypatch)
    matrix_path = _matrix_without(("synapse_class", "x", "y", "z"), tmp_path)

    plot_init = BasicConnectivityPlotsScanConfig.Initialize(
        matrix_path=matrix_path,
        plot_formats=("png",),
        rendering_cmap="custom",
        rendering_color_file=str(DATA_DIR / "colors_tab10.csv"),
        dpi=72,
    )
    grid_scan = GridScanGenerationTask(
        form=BasicConnectivityPlotsScanConfig(initialize=plot_init),
        output_root=tmp_path / "grid_scan",
        coordinate_directory_option="NONE",
    )
    grid_scan.execute()
    run_tasks_for_generated_scan(grid_scan)

    out_path = Path(grid_scan.single_configs[0].coordinate_output_root)
    for name in (
        "network_global_stats.png",
        "network_pathway_stats.png",
        "node_stats.png",
        "property_table.png",
        "small_adj_and_stats.png",
        "small_network_in_2D_circular.png",
    ):
        assert (out_path / name).exists(), name
    # The x-y projection needs positions.
    assert not (out_path / "small_network_in_2D.png").exists()


def test_connection_probability_stats_without_within_panel():
    """Without positions the within-distance panel is left out, not left as a gap."""
    densities = np.array([0.1, 0.05, 0.02, 0.01])
    without = basic_connectivity_plots.plot_connection_probability_stats(
        4, {"full": densities, "within": None}
    )
    with_within = basic_connectivity_plots.plot_connection_probability_stats(
        4, {"full": densities, "within": densities}
    )

    titles = [ax.get_title() for ax in without.axes]
    assert "Connection probabilities overall" in titles
    assert not any("within" in title for title in titles)
    assert all(ax.get_visible() for ax in without.axes)
    # The panels keep their size: the figure loses the within panel's width and its spacer.
    assert without.get_figwidth() == pytest.approx(with_within.get_figwidth() * 1.8 / 3)
    plt.close(without)
    plt.close(with_within)
