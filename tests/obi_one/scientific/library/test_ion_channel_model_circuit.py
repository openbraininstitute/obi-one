from unittest.mock import MagicMock

import pytest

from obi_one.core.exception import OBIONEError
from obi_one.scientific.blocks.ion_channel_model.ion_channel_model import (
    IonChannelModelWithConductance,
    IonChannelModelWithMaxPermeability,
    IonChannelModelWithoutConductance,
)
from obi_one.scientific.from_id.ion_channel_model_from_id import IonChannelModelFromID
from obi_one.scientific.library import ion_channel_model_circuit as test_module
from obi_one.scientific.library.simulation.neuron.staging import (
    stage_ion_channel_models_as_circuit,
)

_ID = "00000000-0000-0000-0000-000000000001"


def _client(*, conductance_name=None, max_permeability_name=None):
    client = MagicMock()
    client.get_entity.return_value = MagicMock(
        nmodl_suffix="Kv1_1",
        conductance_name=conductance_name,
        max_permeability_name=max_permeability_name,
    )
    return client


def _with_conductance():
    return IonChannelModelWithConductance(
        ion_channel_model=IonChannelModelFromID(id_str=_ID), conductance=0.001
    )


def _with_max_permeability():
    return IonChannelModelWithMaxPermeability(
        ion_channel_model=IonChannelModelFromID(id_str=_ID), max_permeability=0.002
    )


def _without_conductance():
    return IonChannelModelWithoutConductance(ion_channel_model=IonChannelModelFromID(id_str=_ID))


@pytest.mark.parametrize(
    ("make_block", "names", "expected"),
    [
        (_with_conductance, {"conductance_name": "gbar"}, {"id": _ID, "conductance": 0.001}),
        (
            _with_max_permeability,
            {"max_permeability_name": "pbar"},
            {"id": _ID, "conductance": 0.002},
        ),
        (_without_conductance, {}, {"id": _ID}),
    ],
)
def test_ion_channel_model_staging_data(make_block, names, expected):
    result = test_module.ion_channel_model_staging_data(_client(**names), {"ic": make_block()})
    assert result == {"ic": expected}


@pytest.mark.parametrize(
    ("make_block", "names", "match"),
    [
        (_with_conductance, {}, "no conductance to set"),
        (_with_conductance, {"max_permeability_name": "pbar"}, "no conductance to set"),
        (_with_max_permeability, {}, "no max permeability to set"),
        (_with_max_permeability, {"conductance_name": "gbar"}, "no max permeability to set"),
    ],
)
def test_ion_channel_model_staging_data_raises_if_model_lacks_the_parameter(
    make_block, names, match
):
    with pytest.raises(OBIONEError, match=match):
        test_module.ion_channel_model_staging_data(_client(**names), {"ic": make_block()})


def test_generation_and_execution_stage_the_same_cell(tmp_path):
    client = _client(conductance_name="gbar")
    models = {"ic": _with_conductance()}

    test_module.CircuitFromIonChannelModels(models).stage_circuit(
        db_client=client, dest_dir=tmp_path / "generation"
    )
    stage_ion_channel_models_as_circuit(
        client=client, ion_channel_models=models, output_dir=tmp_path / "execution"
    )

    for path in ("hocs/cell.hoc", "morphologies/soma.asc"):
        generation = (tmp_path / "generation" / path).read_text()
        assert generation == (tmp_path / "execution" / path).read_text()
