import contextlib
import json
import os
import shutil
import threading
from concurrent.futures.process import BrokenProcessPool
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import UUID

import morphio
import pytest
from bluepyemodel.preprocessing import (
    artifacts,
    morphology_preflight,
    parameters as bpem_parameters,
)
from bluepyemodel.preprocessing.schemas import (
    AxonModifier,
    MorphologyCapabilities,
    NormalizedIonChannelModel,
)
from entitysdk.types import EntityLifecycleStatus, ValidationStatus

from obi_one.scientific.from_id.ion_channel_model_from_id import IonChannelModelFromID
from obi_one.scientific.library import memodel_calibration_validation as calibration_validation
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    registration,
    staging,
    task as task_module,
    utils,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.blocks import (
    CustomDistanceDependentDistribution,
    DistanceDependentDistribution,
    DistributionParameter,
    EModelOptimisationParameters,
    GlobalParameterSelection,
    MechanismRegionSelection,
    OptimizationParams,
    OptimizationSettings,
    OptimizationValue,
    ParameterSelection,
    ParametersSelection,
    _validate_base_parameter_locations,
    _validate_mechanism_region_references,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationScanConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.registration import (
    RegisteredOptimizationOutputs,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task import (
    EModelOptimizationTask,
    create_entitycore_access_point,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.utils import (
    optimization_artifact_input_from_config,
    params_definition_input_from_config,
)

from .test_parameter_selection import (
    ICM2_ID_STR,
    ICM_ID_STR,
    _model_entity,
    _scan_config_data,
    _somatic_assignment,
)

PAS_MODEL_ID_STR = "00000000-0000-0000-0000-000000000006"


def _reference() -> IonChannelModelFromID:
    return IonChannelModelFromID(id_str=ICM_ID_STR)


def _selection(**overrides) -> ParametersSelection:
    values = {
        "ion_channel_models": (_reference(),),
        "mechanism_regions": {},
        "global_parameters": {},
        "base_parameters": {},
        "distribution_parameters": {},
    }
    values.update(overrides)
    return ParametersSelection(**values)


def _compiler_config(selection: ParametersSelection, custom=None) -> SimpleNamespace:
    return SimpleNamespace(
        parameters_selection=selection,
        distance_dependent_distributions=custom or {},
    )


def _normalized_models() -> dict[str, NormalizedIonChannelModel]:
    return {ICM_ID_STR: bpem_parameters.normalize_ion_channel_model(_model_entity())}


def test_normalize_model_rejects_missing_required_metadata():
    with pytest.raises(ValueError, match="nmodl_suffix"):
        bpem_parameters.normalize_ion_channel_model(SimpleNamespace())
    with pytest.raises(ValueError, match="no entity ID"):
        bpem_parameters.normalize_ion_channel_model(SimpleNamespace(nmodl_suffix="NaTg"))
    with pytest.raises(ValueError, match="no neuron_block"):
        bpem_parameters.normalize_ion_channel_model(
            SimpleNamespace(nmodl_suffix="NaTg", id=ICM_ID_STR)
        )


def test_normalize_model_accepts_mapping_global_metadata_and_ignores_empty_duplicates():
    entity = {
        "id": ICM_ID_STR,
        "nmodl_suffix": "NaTg",
        "neuron_block": {
            "range": [
                {"variable": "", "units": "mV"},
                {"variable": "gNa", "units": "S/cm2"},
                {"variable": "gNa", "units": "S/cm2"},
            ],
            "global": [{"variable": "ena", "units": "mV"}],
            "useion": [{"ion_name": " NA "}],
        },
    }

    normalized = bpem_parameters.normalize_ion_channel_model(entity)

    assert [variable.name for variable in normalized.range_variables] == ["gNa_NaTg"]
    assert [variable.name for variable in normalized.global_variables] == ["ena_NaTg"]
    assert normalized.ion_names == frozenset({"na"})


def test_resolve_and_fetch_ion_channel_models_preserve_reference_ids():
    entity = _model_entity()
    reference = SimpleNamespace(id_str=ICM_ID_STR, entity=Mock(return_value=entity))
    reference_entity = reference.entity
    resolved = utils.resolve_ion_channel_models((reference,), object())

    assert resolved[ICM_ID_STR].entity_id == ICM_ID_STR
    reference_entity.assert_called_once()

    client = SimpleNamespace(get_entity=Mock(return_value=entity))
    catalog = utils.fetch_variable_catalog([ICM2_ID_STR], client)

    assert catalog[ICM2_ID_STR].entity_id == ICM2_ID_STR
    client.get_entity.assert_called_once()
    assert client.get_entity.call_args.kwargs["entity_id"] == ICM2_ID_STR


@pytest.mark.parametrize(
    ("bounds", "message"),
    [
        ((float("nan"), 1.0), "finite"),
        ((1.0, float("inf")), "finite"),
        ((2.0, 1.0), "Lower bound exceeds"),
    ],
)
def test_parameter_builder_rejects_invalid_fallback_bounds(bounds, message):
    with pytest.raises(ValueError, match=message):
        bpem_parameters._validate_bounds("g_pas", bounds)


def test_parameter_builder_rejects_fixed_without_value_and_invalid_locations():
    value = OptimizationValue.model_construct(mode="fixed", value=None, bounds=None)
    with pytest.raises(ValueError, match="has no value"):
        bpem_parameters._resolve_value("x", value, {})
    with pytest.raises(ValueError, match="Unsupported regional"):
        bpem_parameters._validate_location("not-a-region")


def test_parameter_builder_rejects_invalid_fallback_before_compilation():
    selection = _selection(
        base_parameters={"all": {"cm": ParameterSelection(value=OptimizationValue(value=1.0))}}
    )
    with pytest.raises(ValueError, match="finite"):
        bpem_parameters.build_params_definition(
            params_definition_input_from_config(_compiler_config(selection)),
            _normalized_models(),
            bounds_fallbacks={"g_pas": (float("nan"), 1.0)},
        )


def test_parameter_builder_rejects_missing_and_duplicate_mechanism_metadata():
    reference = _reference()
    assignment = MechanismRegionSelection(ion_channel_model=reference)
    selection = _selection(mechanism_regions={"somatic": (assignment,)})

    with pytest.raises(ValueError, match="No normalized metadata"):
        bpem_parameters._build_mechanisms(selection, {})

    duplicate_selection = _selection(mechanism_regions={"somatic": (assignment, assignment)})
    with pytest.raises(ValueError, match="assigned more than once"):
        bpem_parameters._build_mechanisms(duplicate_selection, _normalized_models())


def test_parameter_builder_rejects_invalid_global_parameter_sources():
    reference = _reference()
    model = _normalized_models()
    for name in ("missing", "gNa"):
        selection = _selection(
            global_parameters={
                name: GlobalParameterSelection(
                    value=OptimizationValue(value=1.0),
                    ion_channel_model=reference,
                )
            }
        )
        with pytest.raises(ValueError, match="not a GLOBAL"):
            bpem_parameters._build_global_parameters(selection, model, {})

    unknown_reference = IonChannelModelFromID(id_str=ICM2_ID_STR)
    selection = _selection(
        ion_channel_models=(unknown_reference,),
        global_parameters={
            "ena": GlobalParameterSelection(
                value=OptimizationValue(value=1.0),
                ion_channel_model=unknown_reference,
            )
        },
    )
    with pytest.raises(ValueError, match="No normalized metadata"):
        bpem_parameters._build_global_parameters(selection, model, {})


def test_parameter_builder_rejects_invalid_mechanism_parameter_sources():
    reference = _reference()
    model = _normalized_models()
    for name, message in (("missing", "not declared"), ("ena", "must be configured")):
        assignment = MechanismRegionSelection(
            ion_channel_model=reference,
            parameters={name: ParameterSelection(value=OptimizationValue(value=1.0))},
        )
        selection = _selection(mechanism_regions={"somatic": (assignment,)})
        with pytest.raises(ValueError, match=message):
            bpem_parameters._build_mechanism_parameters(selection, model, {"uniform": object()}, {})


def test_parameter_builder_rejects_invalid_distribution_rows():
    selection = _selection(
        distribution_parameters={
            "missing": {"constant": OptimizationValue(value=1.0)},
        }
    )
    with pytest.raises(ValueError, match="not declared"):
        bpem_parameters._build_distribution_parameters(selection, {}, {})

    selection = _selection(
        distribution_parameters={
            "decay": {"unknown": OptimizationValue(value=1.0)},
        }
    )
    distribution = SimpleNamespace(parameters=("constant",))
    with pytest.raises(ValueError, match="undeclared parameters"):
        bpem_parameters._build_distribution_parameters(selection, {"decay": distribution}, {})


def test_parameter_builder_legacy_conversions_preserve_optional_fields():
    mechanisms = bpem_parameters._to_legacy_mechanisms(
        [
            {"name": "NaTg", "location": "somatic"},
            {"name": "NaTg", "location": "somatic"},
        ]
    )
    distributions = bpem_parameters._to_legacy_distributions(
        [
            {
                "name": "decay",
                "function": "{value}*{distance}",
                "parameters": ["constant"],
                "soma_ref_location": 0.75,
            },
            {"name": "uniform", "function": None, "soma_ref_location": 0.5},
        ]
    )
    parameters = bpem_parameters._to_legacy_parameters(
        [{"name": "gNa_NaTg", "location": "somatic", "value": [0.0, 1.0], "dist": "decay"}]
    )

    assert mechanisms == {"somatic": {"mech": ["NaTg"]}}
    assert distributions["decay"]["soma_ref_location"] == pytest.approx(0.75)
    assert "parameters" not in distributions["uniform"]
    assert parameters == {"somatic": [{"name": "gNa_NaTg", "val": [0.0, 1.0], "dist": "decay"}]}


def test_parameter_builder_rejects_wrong_capability_type():
    selection = _selection()
    with pytest.raises(TypeError, match="MorphologyCapabilities"):
        bpem_parameters.build_params_definition(
            params_definition_input_from_config(_compiler_config(selection)),
            _normalized_models(),
            morphology_capabilities=object(),
        )


_CONSTANT = {"name": "constant", "value": {"value": 1.0}}


@pytest.mark.parametrize(
    ("cls", "payload", "message"),
    [
        (DistanceDependentDistribution, {"function": "{distance}"}, "{value}"),
        (DistanceDependentDistribution, {"function": "{value}"}, "{distance}"),
        (
            CustomDistanceDependentDistribution,
            {"function": "{value} * {distance}", "parameters": [_CONSTANT]},
            "{constant}",
        ),
        (DistanceDependentDistribution, {"parameters": ("constant",)}, "Extra inputs"),
    ],
)
def test_distance_distribution_validates_function_placeholders(cls, payload, message):
    with pytest.raises(ValueError, match=message):
        cls(**payload)


def test_distance_distribution_serializes_legacy_fields():
    distribution = CustomDistanceDependentDistribution(
        function="{value} * {distance} * {constant}",
        soma_ref_location=0.75,
        parameters=[_CONSTANT],
    )

    assert distribution.to_emc_dict(name="custom") == {
        "name": "custom",
        "function": "{value} * {distance} * {constant}",
        "soma_ref_location": 0.75,
        "parameters": ["constant"],
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"value": float("nan")}, "finite"),
        ({"value": float("inf")}, "finite"),
        ({"mode": "bounds", "bounds": (float("nan"), 1.0)}, "finite"),
    ],
)
def test_optimization_value_rejects_nonfinite_values(kwargs, message):
    with pytest.raises(ValueError, match=message):
        OptimizationValue(**kwargs)


def test_optimization_params_validates_limits_and_serializes_all_algorithms():
    with pytest.raises(ValueError, match="centroids"):
        OptimizationParams(centroids=(float("nan"),))
    with pytest.raises(ValueError, match="less than or equal to 100"):
        OptimizationSettings(offspring_size=101)
    with pytest.raises(ValueError, match="less than or equal to 100"):
        OptimizationSettings(offspring_size=[10, 101])
    assert OptimizationSettings(optimiser="IBEA", offspring_size=100).offspring_size == 100
    with pytest.raises(ValueError, match="less than or equal to 100"):
        OptimizationSettings(max_ngen=101)
    with pytest.raises(ValueError, match="less than or equal to 100"):
        OptimizationSettings(max_ngen=[20, 101])
    assert OptimizationSettings(max_ngen=100).max_ngen == 100

    cma = OptimizationParams(sigma=[0.1, 0.2], centroids=(1.0, 2.0))
    assert OptimizationSettings(offspring_size=[2, 4]).to_dict(cma)["optimisation_params"] == {
        "offspring_size": [2, 4],
        "sigma": [0.1, 0.2],
        "centroids": [1.0, 2.0],
    }
    ibea = OptimizationParams(eta=2.0, mutpb=0.2, cxpb=[0.3, 0.4])
    ibea_settings = OptimizationSettings(optimiser="IBEA", offspring_size=10)
    assert ibea_settings.to_dict(ibea)["optimisation_params"] == {
        "offspring_size": 10,
        "eta": 2.0,
        "mutpb": 0.2,
        "cxpb": [0.3, 0.4],
    }


def test_optimization_settings_serializes_optional_recipe_paths():
    settings = OptimizationSettings(
        name_rin_protocol="rin",
        name_rmp_protocol="rmp",
        custom_bluepyefe_cells_pklpath="cells.pkl",
        custom_bluepyefe_protocols_pklpath="protocols.pkl",
        stochasticity=True,
    )

    recipe = settings.to_dict(OptimizationParams())

    assert recipe["name_Rin_protocol"] == "rin"
    assert recipe["name_rmp_protocol"] == "rmp"
    assert recipe["custom_bluepyefe_cells_pklpath"] == "cells.pkl"
    assert recipe["custom_bluepyefe_protocols_pklpath"] == "protocols.pkl"
    assert recipe["stochasticity"] is True


@pytest.mark.parametrize(
    ("morphology_filename", "params_filename", "message"),
    [
        ("/absolute/path/morphology.swc", "params.json", "morph_filename"),
        ("nested/morphology.swc", "params.json", "morph_filename"),
        ("../morphology.swc", "params.json", "morph_filename"),
        ("morphology.swc", "other.json", "params_filename"),
    ],
)
def test_recipe_rejects_nonportable_paths(morphology_filename, params_filename, message):
    with pytest.raises(ValueError, match=message):
        artifacts.build_optimization_recipe(
            "test",
            "L5",
            morphology_filename,
            params_filename,
        )


def test_artifact_builder_rejects_unknown_contract_before_compilation():
    config = EModelOptimizationScanConfig.model_validate(_scan_config_data())
    artifact_input = optimization_artifact_input_from_config(
        config,
        mtype=None,
        morphology_filename="morphology.swc",
    ).model_copy(update={"config_contract_version": "task2-config-v0"})

    with pytest.raises(ValueError, match="contract version"):
        artifacts.build_optimization_artifacts(artifact_input, {})


@pytest.mark.parametrize(
    ("modifier", "axon_count", "has_myelinated"),
    [
        ("replace_axon_legacy", 2, False),
        ("replace_axon_olfactory_bulb", 3, True),
        ("bluepyopt_replace_axon", 0, False),
    ],
)
def test_preflight_reports_modifier_capabilities(
    tmp_path, monkeypatch, modifier, axon_count, has_myelinated
):
    class FakeMorphology:
        sections = tuple(SimpleNamespace(type=morphio.SectionType.axon) for _ in range(axon_count))

    path = tmp_path / "morphology.swc"
    path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight, "load_morphology_nrn_order", lambda _: FakeMorphology()
    )

    capabilities = morphology_preflight.preflight_morphology(path, modifier)

    assert capabilities.has_myelinated is has_myelinated
    assert capabilities.axonal_section_count == axon_count


def test_preflight_rejects_missing_asset(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        morphology_preflight.preflight_morphology(tmp_path / "missing.swc", "none")


def _pipeline_results(**overrides):
    defaults = {
        "em_metrics": {
            "name": "test",
            "total_score": 2.5,
            "holding_current": 0.1,
            "threshold_current": 0.2,
            "iteration": "4",
        },
        "calibration": None,
        "memodel_validation": None,
        "validation_status": ValidationStatus.created,
    }
    defaults.update(overrides)
    return registration.OptimizationPipelineResults(**defaults)


def _install_registration_helpers(monkeypatch, calls):
    monkeypatch.setattr(
        registration, "write_emodel_optimization_output", lambda final_path, *_args: final_path
    )

    def register_emodel(**kwargs):
        calls["emodel"] = kwargs
        return SimpleNamespace(id="emodel-id")

    def register_memodel(**kwargs):
        calls["memodel"] = kwargs
        return SimpleNamespace(id="memodel-id")

    def register_validation_results(**kwargs):
        calls["emodel_validation"] = kwargs
        return ["efeature-vr"]

    monkeypatch.setattr(registration, "register_emodel", register_emodel)
    monkeypatch.setattr(registration, "register_memodel", register_memodel)
    monkeypatch.setattr(registration, "register_validation_results", register_validation_results)


def _registration_fixture(tmp_path, *, complete=True):
    species = SimpleNamespace(name="Mus musculus")
    brain_region = SimpleNamespace(name="Somatosensory cortex")
    morphology_entity = SimpleNamespace(id="morphology-id")
    morphology = SimpleNamespace(
        entity=Mock(return_value=morphology_entity),
        metadata_entities=Mock(return_value=(species, brain_region)),
    )
    reference = SimpleNamespace(
        id_str=ICM_ID_STR, entity=Mock(return_value=SimpleNamespace(id=ICM_ID_STR))
    )
    etype = SimpleNamespace(entity=Mock(return_value=SimpleNamespace(id="etype-id")))
    config = SimpleNamespace(
        initialize=SimpleNamespace(emodel="test", etype=etype),
        morphology=SimpleNamespace(cell_morphology=morphology),
        optimization_settings=SimpleNamespace(seed=7),
        parameters_selection=SimpleNamespace(ion_channel_model_references=(reference,)),
    )
    license_entity = SimpleNamespace(id="license-id")
    activity = SimpleNamespace(authorized_public=True)
    calls = {}

    def register_entity(entity):
        calls["result"] = entity
        return SimpleNamespace(id="task-result-id")

    db_client = SimpleNamespace(
        search_entity=Mock(
            return_value=SimpleNamespace(
                one=Mock(return_value=license_entity), first=Mock(return_value=None)
            )
        ),
        get_entity=Mock(return_value=activity),
        register_entity=Mock(side_effect=register_entity),
        upload_file=Mock(),
        upload_directory=Mock(),
        update_entity=Mock(),
    )

    if complete:
        (tmp_path / "config" / "params").mkdir(parents=True)
        (tmp_path / "config" / "recipes.json").write_text("{}", encoding="utf-8")
        (tmp_path / "config" / "params" / "params.json").write_text("{}", encoding="utf-8")
        (tmp_path / "checkpoints").mkdir()
        (tmp_path / "checkpoints" / "model.h5").write_text("checkpoint", encoding="utf-8")
        (tmp_path / "figures").mkdir()
        (tmp_path / "figures" / "validation.pdf").write_text("pdf", encoding="utf-8")
        (tmp_path / "figures" / "validation.png").write_text("png", encoding="utf-8")
        (tmp_path / "figures" / "ignored.txt").write_text("txt", encoding="utf-8")
        (tmp_path / "export_emodels_sonata" / "nodes").mkdir(parents=True)
        (tmp_path / "export_emodels_sonata" / "nodes" / "nodes.h5").write_text(
            "h5", encoding="utf-8"
        )
        (tmp_path / "final.json").write_text(
            json.dumps(
                {
                    "test": [
                        {
                            "fitness": 2.5,
                            "holding_current": 0.1,
                            "threshold_current": 0.2,
                            "iteration": 4,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

    return config, db_client, morphology, reference, etype, calls


def test_register_output_entities_registers_all_outputs_and_updates_activity(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, morphology, reference, etype, result_calls = _registration_fixture(tmp_path)

    outputs = registration.register_output_entities(
        config,
        tmp_path,
        db_client,
        pipeline_results=_pipeline_results(),
        trace_ids=["trace-1"],
        execution_activity_id="00000000-0000-0000-0000-0000000000aa",
    )

    assert result_calls["result"].authorized_public is True
    assert calls["emodel"]["species"].name == "Mus musculus"
    assert calls["emodel"]["brain_region"].name == "Somatosensory cortex"
    assert calls["emodel"]["score"] == pytest.approx(2.5)
    assert calls["emodel"]["iteration"] == "4"
    assert calls["emodel"]["electrical_cell_recording_ids"] == ["trace-1"]
    # analysis figures are not tests
    assert calls["emodel"]["validation_result_status"] is True
    assert calls["memodel"]["emodel"].id == "emodel-id"
    assert calls["memodel"]["validation_status"] == ValidationStatus.created
    assert calls["emodel"]["lifecycle_status"] == EntityLifecycleStatus.active
    assert calls["memodel"]["lifecycle_status"] == EntityLifecycleStatus.active
    assert calls["emodel"]["name"] == "test"
    assert calls["memodel"]["name"] == "test MEModel"
    assert morphology.metadata_entities.call_count == 1
    assert reference.entity.call_count == 1
    assert etype.entity.call_count == 1
    assert db_client.upload_file.call_count == 2
    checkpoint_upload = db_client.upload_file.call_args_list[0].kwargs
    assert checkpoint_upload["file_path"].name == "model.h5"
    summary_upload = db_client.upload_file.call_args_list[1].kwargs
    assert summary_upload["file_path"].name == "final.json"
    assert db_client.upload_directory.call_count == 1
    db_client.update_entity.assert_called_once_with(
        entity_id=UUID("00000000-0000-0000-0000-0000000000aa"),
        entity_type=pytest.importorskip("entitysdk.models").TaskActivity,
        attrs_or_entity={
            "generated_ids": ["task-result-id", "emodel-id", "memodel-id"],
        },
    )
    assert outputs.task_result_id == "task-result-id"
    assert outputs.emodel_id == "emodel-id"
    assert outputs.memodel_id == "memodel-id"


def test_register_output_entities_registers_calibration_and_validation(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path)
    cal = Mock(return_value=SimpleNamespace(id="cal-1"))
    reg_val = Mock(side_effect=lambda **kw: [SimpleNamespace(id=f"vr-{kw['memodel_id']}")])
    thumbnail = Mock(return_value=SimpleNamespace(id="em-thumbnail"))
    monkeypatch.setattr(registration, "register_memodel_calibration_result", cal)
    monkeypatch.setattr(registration, "register_memodel_validation_results", reg_val)
    monkeypatch.setattr(registration, "register_validation_result", thumbnail)

    outputs = registration.register_output_entities(
        config,
        tmp_path,
        db_client,
        pipeline_results=_pipeline_results(
            calibration={"holding_current": -0.1, "rheobase": 0.2, "rin": 50.0},
            memodel_validation={
                "spike_test": {"name": "SpikeTest", "passed": True},
                "ais_test": {
                    "name": "AisTest",
                    "passed": True,
                    "validation_details": "Validation skipped: Cell does not have an axon section.",
                },
                "thumbnail_test": {
                    "name": "thumbnail",
                    "passed": True,
                    "figures": ["t.png"],
                },
            },
            validation_status=ValidationStatus.done,
        ),
    )

    # the MEModel is registered once with the final status — no post-hoc update
    assert calls["memodel"]["validation_status"] == ValidationStatus.done
    cal.assert_called_once()
    assert cal.call_args.kwargs["calibrated_entity_id"] == "memodel-id"
    assert cal.call_args.kwargs["threshold_current"] == pytest.approx(0.2)
    # the bluecellulab validations (with their thumbnail) go on the MEModel only;
    # skipped checks are not registered
    reg_val.assert_called_once()
    assert reg_val.call_args.kwargs["memodel_id"] == "memodel-id"
    assert reg_val.call_args.kwargs["validation_dict"] == {
        "spike_test": {"name": "SpikeTest", "passed": True},
        "thumbnail_test": {"name": "thumbnail", "passed": True, "figures": ["t.png"]},
    }
    # BluePyEModel made no thumbnail here, so the EModel gets bluecellulab's
    thumbnail.assert_called_once()
    assert thumbnail.call_args.kwargs["name"] == "thumbnail"
    assert thumbnail.call_args.kwargs["validated_entity_id"] == "emodel-id"
    assert thumbnail.call_args.kwargs["figure_files"] == [Path("t.png")]
    assert outputs.generated_ids == [
        "task-result-id",
        "emodel-id",
        "memodel-id",
        "cal-1",
        "em-thumbnail",
        "vr-memodel-id",
    ]


def test_thumbnail_fallback_only_without_a_bluepyemodel_thumbnail():
    validation = {"thumbnail_test": {"name": "thumbnail", "passed": True, "figures": ["t.png"]}}
    client = object()
    register = Mock(return_value=SimpleNamespace(id="em-thumbnail"))
    with patch.object(registration, "register_validation_result", register):
        own = [Path("figures/emodel=test__seed=7__thumbnail.png")]
        assert (
            registration.register_thumbnail_fallback(
                client=client,
                validation=validation,
                emodel_figures=own,
                emodel_id="emodel-id",
                authorized_public=False,
            )
            == []
        )
        register.assert_not_called()

        assert (
            registration.register_thumbnail_fallback(
                client=client,
                validation={"spike_test": {"name": "SpikeTest", "passed": True}},
                emodel_figures=[],
                emodel_id="emodel-id",
                authorized_public=False,
            )
            == []
        )
        register.assert_not_called()

        assert registration.register_thumbnail_fallback(
            client=client,
            validation=validation,
            emodel_figures=[Path("figures/emodel=test__seed=7__traces.png")],
            emodel_id="emodel-id",
            authorized_public=True,
        ) == ["em-thumbnail"]
        assert register.call_args.kwargs["authorized_public"] is True


@pytest.mark.parametrize("emodel_passed", [True, False])
def test_register_output_entities_figure_results_are_not_verdicts(
    tmp_path, monkeypatch, emodel_passed
):
    """Figures pass whatever the verdict; the e-feature verdict gets its own results."""
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path)
    reg_results = Mock(return_value=[])
    monkeypatch.setattr(registration, "register_validation_results", reg_results)

    registration.register_output_entities(
        config,
        tmp_path,
        db_client,
        pipeline_results=_pipeline_results(
            emodel_validation={
                "passed": emodel_passed,
                "score": 1.0,
                "settings": {},
                "protocols": {},
            }
        ),
    )

    assert calls["emodel"]["validation_result_status"] is True
    reg_results.assert_called_once()
    assert reg_results.call_args.kwargs["validated_entity_id"] == "emodel-id"
    assert reg_results.call_args.kwargs["summary"]["passed"] is emodel_passed


def test_register_output_entities_without_e_feature_validation_registers_none(
    tmp_path, monkeypatch
):
    """No e-feature validation ran: nothing is registered, which means not validated."""
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path)

    outputs = registration.register_output_entities(
        config, tmp_path, db_client, pipeline_results=_pipeline_results()
    )

    assert "emodel_validation" not in calls
    assert "efeature-vr" not in outputs.generated_ids


def test_register_output_entities_raises_when_checkpoint_missing(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path, complete=False)

    with pytest.raises(RuntimeError, match=r"No \.h5 checkpoint found"):
        registration.register_output_entities(
            config, tmp_path, db_client, pipeline_results=_pipeline_results()
        )

    db_client.register_entity.assert_not_called()
    db_client.update_entity.assert_not_called()


def test_register_output_entities_registers_without_figures(tmp_path, monkeypatch, caplog):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path)
    shutil.rmtree(tmp_path / "figures")

    outputs = registration.register_output_entities(
        config, tmp_path, db_client, pipeline_results=_pipeline_results()
    )

    assert outputs.emodel_id == "emodel-id"
    assert outputs.memodel_id == "memodel-id"
    assert calls["emodel"]["validation_result_figure_files"] == []
    assert db_client.upload_file.call_count == 2
    db_client.upload_directory.assert_not_called()
    assert "No analysis figures found" in caplog.text


def test_register_output_entities_raises_when_summary_missing(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path, complete=False)
    (tmp_path / "checkpoints").mkdir()
    (tmp_path / "checkpoints" / "model.h5").write_text("checkpoint", encoding="utf-8")
    (tmp_path / "figures" / "nested").mkdir(parents=True)
    (tmp_path / "figures" / "nested" / "validation.pdf").write_text("pdf", encoding="utf-8")

    with pytest.raises(RuntimeError, match=r"final\.json not found"):
        registration.register_output_entities(
            config, tmp_path, db_client, pipeline_results=_pipeline_results()
        )

    db_client.register_entity.assert_not_called()


def test_register_output_entities_collects_nested_figure_paths(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, _, _, _, _ = _registration_fixture(tmp_path, complete=False)
    (tmp_path / "checkpoints").mkdir()
    (tmp_path / "checkpoints" / "model.h5").write_text("checkpoint", encoding="utf-8")
    (tmp_path / "figures" / "nested").mkdir(parents=True)
    (tmp_path / "figures" / "nested" / "validation.pdf").write_text("pdf", encoding="utf-8")
    traces = tmp_path / "figures" / "nested" / "emodel=test__seed=7__traces.pdf"
    traces.write_text("pdf", encoding="utf-8")
    thumbnail = tmp_path / "figures" / "nested" / "emodel=test__seed=7__thumbnail.png"
    thumbnail.write_text("png", encoding="utf-8")
    (tmp_path / "final.json").write_text(json.dumps({"test": [{"fitness": 1.0}]}), encoding="utf-8")

    registration.register_output_entities(
        config, tmp_path, db_client, pipeline_results=_pipeline_results()
    )

    figure_paths = db_client.upload_directory.call_args.kwargs["paths"]
    assert Path("nested/validation.pdf") in figure_paths
    # only recognised BluePyEModel figure kinds, its thumbnail included, go to
    # entitysdk's register_emodel
    assert calls["emodel"]["validation_result_figure_files"] == [thumbnail, traces]


def _config_data_for_selection(selection, distributions=None, **overrides):
    data = _scan_config_data(
        emodel_optimisation_parameters=EModelOptimisationParameters.from_parameters_selection(
            selection
        ).model_dump(mode="json")
    )
    data["distance_dependent_distributions"] = distributions or {}
    data.update(overrides)
    return data


def _decay_distribution():
    return CustomDistanceDependentDistribution(
        function="math.exp({distance}*{constant})*{value}",
        parameters=[DistributionParameter(name="constant", value=OptimizationValue(value=1.0))],
    )


def test_scan_config_collects_distribution_parameter_values_from_distributions():
    selection = _selection(
        mechanism_regions=_somatic_assignment(),
        base_parameters={
            "all": {
                "cm": ParameterSelection(
                    value=OptimizationValue(value=1.0),
                    distribution="decay",
                )
            }
        },
    )
    config = EModelOptimizationScanConfig.model_validate(
        _config_data_for_selection(selection, {"decay": _decay_distribution()})
    )
    assert config.parameters_selection.distribution_parameters == {
        "decay": {"constant": OptimizationValue(value=1.0)}
    }


def test_scan_config_rejects_distribution_usage_errors():
    undeclared_usage = _selection(
        mechanism_regions=_somatic_assignment(),
        base_parameters={
            "all": {
                "cm": ParameterSelection(
                    value=OptimizationValue(value=1.0),
                    distribution="missing",
                )
            }
        },
    )
    with pytest.raises(ValueError, match="Parameters reference undeclared distributions"):
        EModelOptimizationScanConfig.model_validate(_config_data_for_selection(undeclared_usage))


def test_scan_config_rejects_empty_ion_channel_model_selection():
    selection = _selection(ion_channel_models=())

    with pytest.raises(ValueError, match="at least 1 item"):
        EModelOptimizationScanConfig.model_validate(_config_data_for_selection(selection))


def test_remaining_block_validation_and_serialization_paths():
    distribution = DistanceDependentDistribution(function="{value} * {distance}")
    assert distribution.to_emc_dict(name="base") == {
        "name": "base",
        "function": "{value} * {distance}",
        "soma_ref_location": 0.5,
    }
    with pytest.raises(ValueError, match="has no name"):
        distribution.to_emc_dict()

    with pytest.raises(ValueError, match="Bounds cannot be provided"):
        OptimizationValue(mode="fixed", value=1.0, bounds=(0.0, 2.0))

    with pytest.raises(ValueError, match="Unsupported mechanism region"):
        _validate_mechanism_region_references((), {"unsupported": ()})
    with pytest.raises(ValueError, match="Unsupported base parameter region"):
        _validate_base_parameter_locations({"unsupported": {}})

    for modifier, expected in (
        ("replace_axon_with_taper", True),
        ("replace_axon_olfactory_bulb", True),
        ("replace_axon_legacy", False),
        ("bluepyopt_replace_axon", False),
    ):
        config = EModelOptimizationScanConfig.model_validate(
            _config_data_for_selection(
                _selection(
                    mechanism_regions=_somatic_assignment(),
                    base_parameters={},
                    global_parameters={},
                ),
                morphology_settings={"axon_modifier": modifier},
            )
        )
        assert config.morphology_settings.expected_myelinated is expected

    assert OptimizationParams().to_dict("IBEA") == {}


def test_remaining_parameter_builder_paths():
    model = _normalized_models()[ICM_ID_STR]
    assert model.find_variable("gNa_NaTg").name == "gNa_NaTg"

    variables = bpem_parameters._normalize_variables(
        (SimpleNamespace(name="h", units="mV"), SimpleNamespace(variable="q")),
        "NaTg",
        "RANGE",
    )
    assert [variable.name for variable in variables] == ["h_NaTg", "q_NaTg"]
    assert bpem_parameters._location_sort_key("not-a-region") == (0, "not-a-region")

    pas_reference = IonChannelModelFromID(id_str=PAS_MODEL_ID_STR)
    pas_selection = _selection(
        ion_channel_models=(pas_reference,),
        mechanism_regions={"somatic": (MechanismRegionSelection(ion_channel_model=pas_reference),)},
        base_parameters={
            "somatic": {"g_pas": ParameterSelection(value=OptimizationValue(value=0.001))}
        },
    )
    pas_model = NormalizedIonChannelModel(
        entity_id=PAS_MODEL_ID_STR,
        name="Passive",
        nmodl_suffix="pas",
        is_stochastic=False,
        is_ljp_corrected=False,
        temperature_celsius=None,
        range_variables=(),
        global_variables=(),
        ion_names=frozenset(),
    )
    mechanisms = bpem_parameters._build_mechanisms(pas_selection, {PAS_MODEL_ID_STR: pas_model})
    assert [mechanism["name"] for mechanism in mechanisms] == ["pas"]

    missing_metadata_selection = _selection(
        mechanism_regions={"somatic": (MechanismRegionSelection(ion_channel_model=_reference()),)}
    )
    assert bpem_parameters._assigned_ion_names_by_section(missing_metadata_selection, {}) == {}

    no_myelinated = _selection(
        base_parameters={"somatic": {"cm": ParameterSelection(value=OptimizationValue(value=1.0))}}
    )
    params = bpem_parameters.build_params_definition(
        params_definition_input_from_config(_compiler_config(no_myelinated)),
        _normalized_models(),
        morphology_capabilities=MorphologyCapabilities(has_myelinated=False),
    )
    assert params["parameters"]

    missing_distribution_values = _selection(
        base_parameters={
            "all": {
                "cm": ParameterSelection(
                    value=OptimizationValue(value=1.0),
                    distribution="decay",
                )
            }
        }
    )
    with pytest.raises(ValueError, match="Used distribution 'decay' is missing values"):
        bpem_parameters.build_params_definition(
            params_definition_input_from_config(
                _compiler_config(missing_distribution_values, {"decay": _decay_distribution()})
            ),
            _normalized_models(),
        )


def test_morphology_preflight_ignores_unknown_section_types():
    morphology = SimpleNamespace(sections=(SimpleNamespace(type="unknown"),), soma=None)

    assert morphology_preflight._available_physical_sections(morphology, AxonModifier.none) == ()


def test_access_point_stays_in_the_working_directory_with_an_iteration(tmp_path, monkeypatch):
    """Backfilled EModels carry an iteration; BluePyEModel must not move to ./run/<iteration>."""
    created = []
    monkeypatch.setattr(
        "bluepyemodel.access_point.local.LocalAccessPoint.__init__",
        lambda _self, **kwargs: created.append(kwargs),
    )
    monkeypatch.chdir(tmp_path)

    create_entitycore_access_point(
        normalized_models={},
        emodel="EM__thalamoreticular__dNAD_ltb__0",
        etype=None,
        mtype=None,
        species=None,
        brain_region=None,
        iteration_tag="thalamoreticular",
    )

    assert created[0]["emodel_dir"] == str(tmp_path)
    assert created[0]["iteration_tag"] == "thalamoreticular"


def _run_pipeline_with_fake_mapper(tmp_path, monkeypatch, *, offspring_size, cpus):
    """Run ``run_optimization_pipeline`` until just past the optimisation."""
    used = []

    @contextmanager
    def fake_candidate_mapper(n_processes):
        used.append(n_processes)
        yield map

    monkeypatch.setattr(task_module, "candidate_mapper", fake_candidate_mapper)
    align = Mock(return_value=[])
    monkeypatch.setattr(task_module, "align_validation_protocols", align)
    setup_and_run = Mock()
    monkeypatch.setattr("bluepyemodel.optimisation.setup_and_run_optimisation", setup_and_run)
    monkeypatch.setattr("bluepyemodel.optimisation.store_best_model", Mock())
    # The first step after the optimisation: stop there.
    monkeypatch.setattr(
        task_module, "run_inline_validation", Mock(side_effect=RuntimeError("stop"))
    )
    monkeypatch.setattr(task_module, "create_entitycore_access_point", Mock())
    monkeypatch.setattr(task_module, "available_cpu_count", Mock(return_value=cpus))

    with pytest.raises(RuntimeError, match="stop"):
        task_module.run_optimization_pipeline(
            config=SimpleNamespace(
                initialize=SimpleNamespace(emodel="test"),
                optimization_settings=SimpleNamespace(
                    seed=0, offspring_size=offspring_size, max_ngen=5
                ),
            ),
            coord_root=tmp_path,
            normalized_models={},
            mtype=None,
            etype="cADpyr",
            species="Mus musculus",
            brain_region="SSCx",
            morphology_path=tmp_path / "morphology.swc",
        )
    # Remote workers call the pipeline directly, so it must align the staged files itself.
    align.assert_called_once()
    return used, setup_and_run


@pytest.mark.parametrize(
    ("offspring_size", "cpus", "expected_processes"),
    [(20, 192, 20), (100, 192, 100), (20, 8, 8)],
)
def test_run_optimization_pipeline_evaluates_candidates_with_the_candidate_mapper(
    tmp_path, monkeypatch, offspring_size, cpus, expected_processes
):
    used, setup_and_run = _run_pipeline_with_fake_mapper(
        tmp_path, monkeypatch, offspring_size=offspring_size, cpus=cpus
    )

    assert used == [expected_processes]
    assert setup_and_run.call_args.kwargs["mapper"] is map


class _OptimisationFailedError(Exception):
    pass


class _FakeExecutor:
    def __init__(self, max_workers, mp_context):
        self.max_workers = max_workers
        self.start_method = mp_context.get_start_method()
        self.shutdown_calls = []

    def map(self, func, iterable):
        return map(func, iterable)

    def shutdown(self, **kwargs):
        self.shutdown_calls.append(kwargs)


@pytest.mark.parametrize(
    ("fails", "expected_shutdown"),
    [(False, {}), (True, {"wait": False, "cancel_futures": True})],
)
def test_candidate_mapper_shuts_the_executor_down(monkeypatch, fails, expected_shutdown):
    executors = []
    monkeypatch.setattr(
        task_module,
        "ProcessPoolExecutor",
        lambda **kwargs: executors.append(_FakeExecutor(**kwargs)) or executors[-1],
    )

    with contextlib.suppress(_OptimisationFailedError), task_module.candidate_mapper(3) as mapper:
        assert mapper(abs, [-1, 2]) == [1, 2]
        if fails:
            raise _OptimisationFailedError

    assert [(e.max_workers, e.start_method, e.shutdown_calls) for e in executors] == [
        (3, "fork", [expected_shutdown])
    ]


def _exit_worker(_):
    os._exit(1)


def test_candidate_mapper_raises_when_a_worker_dies():
    # Run in a thread with a bound: a regression to a pool that waits forever on a
    # dead worker must fail this test, not stall the CI job.
    raised = []

    def run():
        try:
            with task_module.candidate_mapper(2) as mapper:
                mapper(_exit_worker, range(4))
        except BrokenProcessPool as error:
            raised.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=30)

    assert not thread.is_alive(), "candidate_mapper hung after a worker died"
    assert len(raised) == 1


def test_available_cpu_count_uses_affinity_mask(monkeypatch):
    monkeypatch.setattr(task_module.os, "sched_getaffinity", lambda _pid: {0, 1, 2}, raising=False)
    assert task_module.available_cpu_count() == 3


def test_available_cpu_count_falls_back_to_cpu_count(monkeypatch):
    monkeypatch.delattr(task_module.os, "sched_getaffinity", raising=False)
    monkeypatch.setattr(task_module.os, "cpu_count", lambda: None)
    assert task_module.available_cpu_count() == 1


def test_execute_covers_local_access_point_hooks_and_registration_path(tmp_path, monkeypatch):
    access_points = []

    class FakeLocalAccessPoint:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.pipeline_settings = SimpleNamespace(morph_modifiers=["none"])
            access_points.append(self)

        def get_available_mechanisms(self):
            return [SimpleNamespace(name="NaTg")]

        def get_model_configuration(self, *args, **kwargs):
            del args, kwargs
            return SimpleNamespace()

    monkeypatch.setattr(
        "bluepyemodel.access_point.local.LocalAccessPoint",
        FakeLocalAccessPoint,
    )
    monkeypatch.setattr("bluepyemodel.optimisation.setup_and_run_optimisation", Mock())
    monkeypatch.setattr("bluepyemodel.optimisation.store_best_model", Mock())
    monkeypatch.setattr(
        "bluepyemodel.export_emodel.export_emodel.export_emodels_sonata",
        Mock(),
    )
    monkeypatch.setattr("obi_one.scientific.tasks.emodel_building.utils.compile_mechanisms", Mock())
    monkeypatch.setattr("obi_one.scientific.tasks.emodel_building.utils.run_plot_models", Mock())
    monkeypatch.setattr(
        "obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task."
        "run_inline_validation",
        Mock(return_value=None),
    )
    monkeypatch.setattr(
        "obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task.preflight_morphology",
        Mock(return_value=object()),
    )
    monkeypatch.setattr(
        "obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task.resolve_ion_channel_models",
        Mock(return_value=_normalized_models()),
    )
    monkeypatch.setattr(staging, "derive_mtype", Mock(return_value="L5_TTPC"))
    monkeypatch.setattr(staging, "download_extraction_features", Mock())
    monkeypatch.setattr(staging, "stage_morphology", Mock(return_value="morphology.swc"))
    monkeypatch.setattr(staging, "stage_mechanisms", Mock())
    monkeypatch.setattr(staging, "stage_traces", Mock(return_value=["trace-1"]))
    artifacts = Mock()
    monkeypatch.setattr(staging, "build_artifacts", Mock(return_value=artifacts))
    monkeypatch.setattr(
        "obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task."
        "align_validation_protocols",
        Mock(return_value=[]),
    )
    register_outputs = Mock(
        return_value=RegisteredOptimizationOutputs(
            task_result_id="task-result-id",
            emodel_id="emodel-id",
            memodel_id="memodel-id",
            authorized_public=False,
            generated_ids=["task-result-id", "emodel-id", "memodel-id"],
        )
    )
    monkeypatch.setattr(registration, "register_output_entities", register_outputs)
    monkeypatch.setattr(
        "obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task.locate_hoc",
        Mock(return_value=tmp_path / "hoc.hoc"),
    )
    compute_cv = Mock(
        return_value={
            "calibration": {"holding_current": -0.1, "rheobase": 0.2, "rin": 50.0},
            "validation": {"spike_test": {"name": "SpikeTest", "passed": True}},
        }
    )
    monkeypatch.setattr(calibration_validation, "compute_calibration_and_validation", compute_cv)
    (tmp_path / "final.json").write_text(
        json.dumps(
            {
                "test__7": {
                    "emodel": "test",
                    "seed": 7,
                    "score": 1.5,
                    "fitness": {"IDrest_150.soma.v.mean_frequency": 1.5},
                    "holding_current": -0.05,
                    "threshold_current": 0.15,
                    "iteration": 2,
                }
            }
        ),
        encoding="utf-8",
    )

    species = SimpleNamespace(name="Mus musculus")
    brain_region = SimpleNamespace(name="Somatosensory cortex")
    morphology = SimpleNamespace(
        metadata_entities=Mock(return_value=(species, brain_region)),
    )
    etype = SimpleNamespace(entity=Mock(return_value=SimpleNamespace(pref_label="cADpyr")))
    config = SimpleNamespace(
        coordinate_output_root=tmp_path,
        initialize=SimpleNamespace(emodel="test", etype=etype),
        target_efeatures=SimpleNamespace(task_result=object()),
        morphology=SimpleNamespace(cell_morphology=morphology),
        morphology_settings=SimpleNamespace(axon_modifier="none"),
        parameters_selection=SimpleNamespace(ion_channel_model_references=()),
        optimization_settings=SimpleNamespace(seed=7, offspring_size=20, max_ngen=2),
    )
    task = EModelOptimizationTask.model_construct(config=config)
    db_client = object()

    result = task.execute(db_client=db_client)

    assert result == tmp_path.resolve()
    assert register_outputs.call_args.args == (config, tmp_path.resolve(), db_client)
    assert register_outputs.call_args.kwargs["trace_ids"] == ["trace-1"]
    assert register_outputs.call_args.kwargs["execution_activity_id"] is None
    results = register_outputs.call_args.kwargs["pipeline_results"]
    assert results.em_metrics == {
        "name": "test",
        "total_score": pytest.approx(1.5),
        "holding_current": pytest.approx(-0.05),
        "threshold_current": pytest.approx(0.15),
        "iteration": "2",
    }
    assert results.calibration == {"holding_current": -0.1, "rheobase": 0.2, "rin": 50.0}
    assert results.memodel_validation == {"spike_test": {"name": "SpikeTest", "passed": True}}
    assert results.validation_status == ValidationStatus.done
    # the pipeline hands the staged SWC straight to the compute step — no re-location
    assert compute_cv.call_args.args[2] == tmp_path.resolve() / "morphologies" / "morphology.swc"
    assert task._registered_task_result_id == "task-result-id"
    assert task._registered_emodel_id == "emodel-id"
    assert task._registered_memodel_id == "memodel-id"
    mechanism = access_points[0].get_available_mechanisms()[0]
    assert mechanism.id == ICM_ID_STR
    configuration = access_points[0].get_model_configuration()
    assert configuration.morph_modifiers == ["none"]


def test_register_output_entities_registers_inline_emodel_validation(tmp_path, monkeypatch):
    calls = {}
    _install_registration_helpers(monkeypatch, calls)
    config, db_client, *_ = _registration_fixture(tmp_path)
    register = Mock(return_value=["vr-1", "vr-2"])
    monkeypatch.setattr(registration, "register_validation_results", register)
    summary = {"passed": False, "settings": {}, "protocols": {}}

    outputs = registration.register_output_entities(
        config,
        tmp_path,
        db_client,
        pipeline_results=_pipeline_results(emodel_validation=summary),
    )

    assert register.call_args.kwargs["summary"] is summary
    assert register.call_args.kwargs["validated_entity_id"] == "emodel-id"
    assert outputs.generated_ids[-2:] == ["vr-1", "vr-2"]


def test_root_parameters_reject_legacy_distribution_parameters():
    legacy = _selection(
        distribution_parameters={"decay": {"constant": OptimizationValue(value=1.0)}}
    )
    with pytest.raises(ValueError, match="no longer part of the parameter selection"):
        EModelOptimisationParameters.from_parameters_selection(legacy)

    data = _scan_config_data()
    data["emodel_optimisation_parameters"]["distribution_parameters"] = {}
    with pytest.raises(ValueError, match="Extra inputs"):
        EModelOptimizationScanConfig.model_validate(data)
