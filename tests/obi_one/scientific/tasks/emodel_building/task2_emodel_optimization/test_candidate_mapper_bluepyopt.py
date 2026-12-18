"""A real BluePyOpt optimisation through ``candidate_mapper`` gives the serial result.

Covers what the unit tests fake: the evaluator is pickled to the workers, each worker
runs BluePyOpt's protocols in child processes, and a seed gives the same hall of fame.
One-compartment hh cell, a few seconds.
"""

import bluepyopt
from bluepyopt import ephys

from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task import (
    candidate_mapper,
)


def _evaluator(tmp_path):
    swc = tmp_path / "soma.swc"
    swc.write_text("1 1 0 0 0 10 -1\n2 1 0 10 0 10 1\n3 1 0 -10 0 10 1\n")
    soma = ephys.locations.NrnSeclistLocation("somatic", seclist_name="somatic")
    params = [
        ephys.parameters.NrnSectionParameter(
            name=name, param_name=name, locations=[soma], bounds=bounds, frozen=False
        )
        for name, bounds in (("gnabar_hh", [0.05, 0.2]), ("gkbar_hh", [0.01, 0.07]))
    ]
    cell = ephys.models.CellModel(
        "cell",
        morph=ephys.morphologies.NrnFileMorphology(str(swc)),
        mechs=[ephys.mechanisms.NrnMODMechanism("hh", suffix="hh", locations=[soma])],
        params=params,
    )
    location = ephys.locations.NrnSeclistCompLocation(
        "soma", seclist_name="somatic", sec_index=0, comp_x=0.5
    )
    protocols, objectives = {}, []
    for amplitude, target in ((0.1, 5), (0.3, 12)):
        name = f"step_{amplitude}"
        protocols[name] = ephys.protocols.SweepProtocol(
            name,
            [
                ephys.stimuli.NrnSquarePulse(
                    step_amplitude=amplitude,
                    step_delay=20,
                    step_duration=200,
                    location=location,
                    total_duration=250,
                )
            ],
            [ephys.recordings.CompRecording(name=f"{name}.v", location=location, variable="v")],
        )
        feature = ephys.efeatures.eFELFeature(
            name,
            efel_feature_name="Spikecount",
            recording_names={"": f"{name}.v"},
            stim_start=20,
            stim_end=220,
            exp_mean=target,
            exp_std=1,
        )
        objectives.append(ephys.objectives.SingletonObjective(name, feature))
    return ephys.evaluators.CellEvaluator(
        cell_model=cell,
        param_names=[param.name for param in params],
        fitness_protocols=protocols,
        fitness_calculator=ephys.objectivescalculators.ObjectivesCalculator(objectives),
        sim=ephys.simulators.NrnSimulator(),
    )


def _hall_of_fame(tmp_path, mapper):
    optimisation = bluepyopt.deapext.optimisations.DEAPOptimisation(
        evaluator=_evaluator(tmp_path), offspring_size=6, seed=1, map_function=mapper
    )
    _, hall_of_fame, _, _ = optimisation.run(max_ngen=2)
    return [[float(value) for value in individual] for individual in hall_of_fame]


def test_candidate_mapper_gives_the_serial_result(tmp_path):
    serial = _hall_of_fame(tmp_path, map)
    with candidate_mapper(3) as mapper:
        parallel = _hall_of_fame(tmp_path, mapper)

    assert parallel == serial
