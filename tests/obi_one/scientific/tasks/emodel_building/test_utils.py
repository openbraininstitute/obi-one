import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

plotting = pytest.importorskip("bluepyemodel.emodel_pipeline.plotting")

from obi_one.scientific.tasks.emodel_building import utils  # ruff: ignore[module-import-not-at-top-of-file]


class _Settings(SimpleNamespace):
    def __getattr__(self, name):
        return name in {"plot_scores", "plot_traces"}


def _run(monkeypatch, plot_models, **settings):
    monkeypatch.setattr(plotting, "plot_models", plot_models)
    access_point = SimpleNamespace(pipeline_settings=_Settings(**settings))
    utils.run_plot_models(access_point, map, [1], Path("figures"))


def _wanted(kwargs):
    return {k for k, v in kwargs.items() if k.startswith(("plot_", "run_plot_")) and v}


def test_run_plot_models_makes_extra_figures_separately(monkeypatch):
    calls = []
    _run(
        monkeypatch,
        lambda **kwargs: calls.append(_wanted(kwargs)),
        plot_IV_curves=True,
        plot_FI_curve_comparison=True,
        plot_phase_plot=True,
        plot_bAP_EPSP=True,
        run_plot_custom_sinspec=True,
    )
    assert calls == [
        {"plot_scores", "plot_traces", "plot_phase_plot"},
        {"plot_IV_curve"},
        {"plot_FI_curve_comparison"},
        {"plot_bAP_EPSP"},
        {"run_plot_custom_sinspec"},
    ]


def test_run_plot_models_runs_once_without_extra_figures(monkeypatch):
    calls = []
    _run(monkeypatch, lambda **kwargs: calls.append(_wanted(kwargs)))
    assert calls == [{"plot_scores", "plot_traces"}]


@pytest.mark.parametrize("failing", ["plot_scores", "plot_bAP_EPSP"])
def test_run_plot_models_continues_after_a_failed_figure(monkeypatch, caplog, failing):
    calls = []

    def plot_models(**kwargs):
        calls.append(_wanted(kwargs))
        if kwargs[failing]:
            msg = "no attribute 'ProbAMPANMDA_EMS'"
            raise AttributeError(msg)

    with caplog.at_level(logging.WARNING):
        _run(monkeypatch, plot_models, plot_bAP_EPSP=True, run_plot_custom_sinspec=True)

    assert len(calls) == 3
    (record,) = [r for r in caplog.records if "figures could not be made" in r.message]
    assert failing in record.message
    assert "ProbAMPANMDA_EMS" in caplog.text
