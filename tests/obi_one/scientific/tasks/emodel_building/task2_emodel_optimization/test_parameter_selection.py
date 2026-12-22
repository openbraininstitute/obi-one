import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import morphio
import pytest
from bluepyemodel.model.mechanism_configuration import MechanismConfiguration
from bluepyemodel.model.model import define_morphology
from bluepyemodel.model.neuron_model_configuration import NeuronModelConfiguration
from bluepyemodel.preprocessing import (
    MorphologyCapabilities,
    build_optimization_recipe,
    build_params_definition,
    morphology_preflight,
    normalize_ion_channel_model,
    update_pipeline_settings,
)
from bluepyemodel.preprocessing.schemas import (
    DEFAULT_SECTION_LIST_CATALOG,
    AxonModifier,
    SectionListAvailability,
    SectionListCatalog,
    SectionListChoice,
    SectionListDefinition,
)
from entitysdk.types import FetchFileStrategy
from pydantic import ValidationError

from obi_one.core.deserialize import deserialize_obi_object_from_json_data
from obi_one.core.schema import UIElement
from obi_one.core.single import SingleCoordinateScanParams
from obi_one.scientific.from_id.ion_channel_model_from_id import IonChannelModelFromID
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization import (
    registration,
    staging,
    task as task_module,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.blocks import (
    CustomDistanceDependentDistribution,
    EModelOptimisationParameters,
    ExponentialDistanceDependentDistribution,
    GlobalParameterSelection,
    MechanismRegionSelection,
    MechanismsBySectionList,
    MorphologySettings,
    OptimizationParams,
    OptimizationSettings,
    OptimizationValue,
    ParameterSelection,
    ParametersSelection,
    PhasePlotSettings,
    StepDistanceDependentDistribution,
    UniformDistanceDependentDistribution,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.config import (
    EModelOptimizationScanConfig,
    EModelOptimizationSingleConfig,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.task import (
    EModelOptimizationTask,
    fresh_morph_modifiers,
    tag_local_mechanisms,
)
from obi_one.scientific.tasks.emodel_building.task2_emodel_optimization.utils import (
    params_definition_input_from_config,
)
from obi_one.utils.filesystem import create_dir
from obi_one.utils.io import write_json

ETYPE_ID_STR = "00000000-0000-0000-0000-000000000001"
TARGET_ID_STR = "00000000-0000-0000-0000-000000000002"
MORPHOLOGY_ID_STR = "00000000-0000-0000-0000-000000000003"
ICM_ID_STR = "00000000-0000-0000-0000-000000000004"
ICM2_ID_STR = "00000000-0000-0000-0000-000000000005"


def _somatic_assignment():
    """A region assignment for icm-1: mechanisms need at least one."""
    return {"somatic": [{"ion_channel_model": {"id_str": ICM_ID_STR}}]}


def _scan_config_data(**overrides):
    config_data = {
        "info": {"campaign_name": "test", "campaign_description": "test"},
        "initialize": {
            "emodel": "test",
            "etype": {"id_str": ETYPE_ID_STR},
        },
        "target_efeatures": {"task_result": {"id_str": TARGET_ID_STR}},
        "morphology": {"cell_morphology": {"id_str": MORPHOLOGY_ID_STR}},
        "emodel_optimisation_parameters": {
            "mechanisms": {
                "ion_channel_models": [{"id_str": ICM_ID_STR}],
                "mechanism_regions": _somatic_assignment(),
            }
        },
    }
    config_data.update(overrides)
    return config_data


def _model_entity(ion_names=("na",)):
    return SimpleNamespace(
        id=ICM_ID_STR,
        name="Sodium channel",
        nmodl_suffix="NaTg",
        is_stochastic=False,
        is_ljp_corrected=False,
        temperature_celsius=34,
        neuron_block=SimpleNamespace(
            range=[{"gNa": "S/cm2"}, {"variable": "vshift", "units": "mV"}],
            global_=[{"variable": "ena", "units": "mV"}],
            useion=[SimpleNamespace(ion_name=ion_name) for ion_name in ion_names],
        ),
    )


def _compiler_fixture():
    reference = IonChannelModelFromID(id_str=ICM_ID_STR)
    selection = ParametersSelection(
        ion_channel_models=(reference,),
        mechanism_regions={
            "apical": (
                MechanismRegionSelection(
                    ion_channel_model=reference,
                    parameters={
                        "gNa": ParameterSelection(
                            value=OptimizationValue(mode="bounds", bounds=(0.0, 1.0)),
                            distribution="decay",
                        ),
                        "vshift": ParameterSelection(
                            value=OptimizationValue(value=10.0),
                        ),
                    },
                ),
            ),
            "somatic": (
                MechanismRegionSelection(
                    ion_channel_model=reference,
                    parameters={
                        "gNa": ParameterSelection(
                            value=OptimizationValue(mode="bounds", bounds=(0.0, 1.0)),
                            distribution="decay",
                        ),
                    },
                ),
            ),
        },
        global_parameters={
            "v_init": GlobalParameterSelection(value=OptimizationValue(value=-80.0)),
            "ena": GlobalParameterSelection(
                value=OptimizationValue(value=50.0),
                ion_channel_model=reference,
            ),
        },
        base_parameters={
            "all": {
                "Ra": ParameterSelection(value=OptimizationValue(value=100.0)),
                "g_pas": ParameterSelection(
                    value=OptimizationValue(mode="bounds", bounds=(1e-5, 6e-5)),
                ),
                "e_pas": ParameterSelection(
                    value=OptimizationValue(mode="bounds", bounds=(-95.0, -60.0)),
                ),
            }
        },
        distribution_parameters={
            "decay": {
                "constant": OptimizationValue(mode="bounds", bounds=(-0.1, 0.0)),
            }
        },
    )
    config = SimpleNamespace(
        morphology_settings=MorphologySettings(),
        parameters_selection=selection,
        distance_dependent_distributions={
            "uniform": UniformDistanceDependentDistribution(),
            "decay": CustomDistanceDependentDistribution(
                function="math.exp({distance}*{constant})*{value}",
                parameters=[
                    {"name": "constant", "value": {"mode": "bounds", "bounds": (-0.1, 0.0)}}
                ],
            ),
        },
    )
    normalized = {ICM_ID_STR: normalize_ion_channel_model(_model_entity())}
    return config, reference, normalized


def _parameter_rows(params):
    return [
        {**parameter, "location": location, "value": parameter["val"]}
        for location, parameters in params["parameters"].items()
        for parameter in parameters
    ]


def test_parameter_selection_round_trips_and_serializes_axon_settings():
    config = EModelOptimizationScanConfig.model_validate(
        _scan_config_data(
            morphology_settings={"axon_modifier": "none"},
            emodel_optimisation_parameters=EModelOptimisationParameters.from_parameters_selection(
                ParametersSelection(
                    ion_channel_models=(IonChannelModelFromID(id_str=ICM_ID_STR),),
                    mechanism_regions=_somatic_assignment(),
                    base_parameters={},
                )
            ),
        )
    )
    restored = EModelOptimizationScanConfig.model_validate(config.model_dump(mode="json"))

    assert restored.morphology_settings == MorphologySettings(axon_modifier="none")
    assert restored.morphology_settings.to_pipeline_settings() == {"morph_modifiers": []}
    assert restored.parameters_selection.global_parameters["v_init"].value.value == pytest.approx(
        -80.0
    )


def test_section_list_catalog_expands_aliases_and_emits_recipe_map():
    catalog = DEFAULT_SECTION_LIST_CATALOG

    assert catalog.expand("all") == ("apical", "basal", "somatic", "axonal")
    assert catalog.expand("alldend") == ("apical", "basal")
    assert catalog.expand("somadend") == ("apical", "basal", "somatic")
    assert catalog.expand("allnoaxon") == ("apical", "basal", "somatic")
    assert catalog.expand("somaxon") == ("axonal", "somatic")
    assert catalog.expand("allact") == ("apical", "basal", "somatic", "axonal")
    assert all(
        "myelinated" not in sections for sections in catalog.to_recipe_multiloc_map().values()
    )
    assert catalog.to_recipe_multiloc_map() == {
        "allact": ["apical", "basal", "somatic", "axonal"],
        "alldend": ["apical", "basal"],
        "allnoaxon": ["apical", "basal", "somatic"],
        "somadend": ["apical", "basal", "somatic"],
        "somaxon": ["axonal", "somatic"],
    }
    assert "all" not in catalog.to_recipe_multiloc_map()
    assert isinstance(catalog.definitions, tuple)
    assert isinstance(catalog.expand("all"), tuple)


def test_section_list_choices_follow_modifier_capabilities():
    expected = {
        "replace_axon_with_taper": (True, SectionListAvailability.available),
        "replace_axon_olfactory_bulb": (True, SectionListAvailability.available),
        "replace_axon_legacy": (False, SectionListAvailability.unavailable),
        "bluepyopt_replace_axon": (False, SectionListAvailability.unavailable),
        "none": (False, SectionListAvailability.unavailable),
    }

    for modifier, (available, availability) in expected.items():
        choices = {
            choice.name: choice
            for choice in MorphologySettings(axon_modifier=modifier).section_list_choices()
        }
        assert choices["myelinated"].available is available
        assert choices["myelinated"].availability == availability


def test_schema_groups_match_figma_navigation():
    schema = EModelOptimizationScanConfig.model_json_schema()
    properties = schema["properties"]
    initialize_schema = schema["$defs"]["OptimizationInitialize"]["properties"]

    assert properties["info"]["group"] == "Setup"
    assert properties["initialize"]["group"] == "Setup"
    assert set(initialize_schema) == {"type", "emodel", "etype"}
    inputs = {
        name: prop["group_order"]
        for name, prop in properties.items()
        if prop.get("group") == "Inputs"
    }
    assert inputs == {
        "target_efeatures": 0,
        "morphology": 1,
        "emodel_optimisation_parameters": 2,
        "distance_dependent_distributions": 3,
    }
    target_schema = schema["$defs"]["TargetEFeaturesInput"]["properties"]["task_result"]
    morphology_schema = schema["$defs"]["CellMorphologyInput"]["properties"]["cell_morphology"]
    assert properties["target_efeatures"]["title"] == "Target e-features"
    assert properties["morphology"]["title"] == "Cell morphology"
    assert target_schema["ui_element"] == UIElement.TASK_RESULT_SELECTOR
    assert target_schema["task_result_type"] == "efeature_extraction__result"
    assert "entity_query" not in target_schema
    assert morphology_schema["entity_query"] == {"type": "cell_morphology"}
    assert properties["emodel_optimisation_parameters"]["group"] == "Inputs"
    assert properties["emodel_optimisation_parameters"]["title"] == "Mechanisms"
    assert properties["emodel_optimisation_parameters"]["ui_element"] == (
        UIElement.EMODEL_OPTIMISATION_PARAMETERS
    )
    mechanisms_schema = schema["$defs"]["MechanismsBySectionList"]["properties"]
    assert "entity_query" not in mechanisms_schema["ion_channel_models"]
    mechanism_region_schema = schema["$defs"]["MechanismRegionSelection"]["properties"]
    assert mechanism_region_schema["ion_channel_model"]["entity_query"] == {
        "type": "ion_channel_model"
    }
    global_parameter_schema = schema["$defs"]["GlobalParameterSelection"]["properties"]
    assert global_parameter_schema["ion_channel_model"]["entity_query"] == {
        "type": "ion_channel_model"
    }
    distributions = properties["distance_dependent_distributions"]
    assert distributions["title"] == "Distance-dependent distributions"
    assert distributions["singular_name"] == "Distance-dependent distribution"
    assert len(distributions["additionalProperties"]["oneOf"]) == 10
    assert properties["morphology_settings"]["group"] == "Settings"
    assert properties["morphology_settings"]["title"] == "Morphology settings"
    assert properties["optimization_settings"]["group"] == "Settings"
    assert properties["optimization_params"]["group"] == "Settings"
    assert schema["group_order"] == ["Setup", "Inputs", "Settings"]


def test_section_list_schema_exposes_typed_choices_and_aliases():
    schema = EModelOptimizationScanConfig.model_json_schema()
    parameter_schema = schema["$defs"]["EModelOptimisationParameters"]
    mechanisms_schema = schema["$defs"]["MechanismsBySectionList"]
    base_schema = parameter_schema["properties"]["base_parameters"]
    mechanism_schema = mechanisms_schema["properties"]["mechanism_regions"]

    assert base_schema["propertyNames"] == {"$ref": "#/$defs/SectionListName"}
    assert schema["$defs"]["SectionListName"]["enum"] == [
        "all",
        "alldend",
        "somadend",
        "allnoaxon",
        "somaxon",
        "allact",
        "somatic",
        "basal",
        "apical",
        "axonal",
        "myelinated",
    ]
    assert base_schema["alias_expansions"]["all"] == [
        "apical",
        "basal",
        "somatic",
        "axonal",
    ]
    assert any(choice["name"] == "myelinated" for choice in base_schema["choices"])
    legacy_choices = {
        choice["name"]: choice
        for choice in base_schema["availability_by_axon_modifier"]["replace_axon_legacy"]
    }
    no_replacement_choices = {
        choice["name"]: choice for choice in base_schema["availability_by_axon_modifier"]["none"]
    }
    assert legacy_choices["myelinated"]["available"] is False
    assert no_replacement_choices["myelinated"]["available"] is False
    assert no_replacement_choices["myelinated"]["availability"] == "unavailable"
    assert mechanism_schema["alias_expansions"] == base_schema["alias_expansions"]
    assert set(schema["$defs"]["AxonModifier"]["enum"]) == {
        "replace_axon_with_taper",
        "replace_axon_legacy",
        "replace_axon_olfactory_bulb",
        "bluepyopt_replace_axon",
        "none",
    }


def test_modifier_validation_rejects_stale_myelinated_rows_with_path():
    reference = IonChannelModelFromID(id_str=ICM_ID_STR)
    stale_selection = ParametersSelection(
        ion_channel_models=(reference,),
        mechanism_regions=_somatic_assignment(),
        base_parameters={
            "myelinated": {
                "cm": ParameterSelection(value=OptimizationValue(value=0.02)),
            }
        },
    )

    with pytest.raises(
        ValueError,
        match=r"emodel_optimisation_parameters\.base_parameters\.myelinated.*unavailable",
    ):
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(
                morphology_settings={"axon_modifier": "replace_axon_legacy"},
                emodel_optimisation_parameters=(
                    EModelOptimisationParameters.from_parameters_selection(stale_selection)
                ),
            )
        )


def test_recipe_contains_multiloc_map_without_all_alias():
    recipes = build_optimization_recipe("test", "L5", "morphology.swc", "params.json")

    assert recipes["test"]["multiloc_map"] == DEFAULT_SECTION_LIST_CATALOG.to_recipe_multiloc_map()
    assert "all" not in recipes["test"]["multiloc_map"]
    assert recipes["test"]["params"] == "config/params/params.json"


def test_optimization_settings_serialize_bluepyemodel_recipe_fields():
    settings = OptimizationSettings(
        optimiser="MO-CMA",
        offspring_size=20,
        optimisation_checkpoint_period=30.0,
        use_stagnation_criterion=False,
        threshold_efeature_std=0.2,
        minimum_protocol_delay=0.5,
        stochasticity=("idrest",),
        validation_function="mean_score",
        validation_protocols=("APWaveform_300",),
        neuron_dt=0.025,
        cvode_minstep=0.001,
        use_params_for_seed=False,
        current_precision=0.001,
        max_threshold_voltage=-20.0,
        strict_holding_bounds=False,
        max_depth_holding_search=8,
        max_depth_threshold_search=11,
        spikecount_timeout=25.0,
        plot_currentscape=False,
        plot_traces=False,
        phase_plot_settings=PhasePlotSettings(
            prot_names=("idrest",),
            amplitude=150.0,
            amp_window=2.0,
            relative_amp=False,
        ),
    )
    params = OptimizationParams(sigma=0.3, weight_hv=0.7)

    recipe_settings = settings.to_dict(params)

    assert recipe_settings["optimiser"] == "MO-CMA"
    assert recipe_settings["optimisation_params"] == {
        "offspring_size": 20,
        "sigma": 0.3,
        "weight_hv": 0.7,
    }
    assert recipe_settings["optimisation_checkpoint_period"] == pytest.approx(30.0)
    assert recipe_settings["use_stagnation_criterion"] is False
    assert recipe_settings["threshold_efeature_std"] == pytest.approx(0.2)
    assert recipe_settings["stochasticity"] == ["idrest"]
    assert recipe_settings["validation_function"] == "mean_score"
    assert recipe_settings["validation_protocols"] == ["APWaveform_300"]
    assert recipe_settings["plot_currentscape"] is False
    assert recipe_settings["plot_traces"] is False
    assert recipe_settings["phase_plot_settings"]["prot_names"] == ["idrest"]
    assert "seed" not in recipe_settings


def test_optimization_params_reject_incompatible_algorithm_fields():
    with pytest.raises(ValueError, match="only valid for SO-CMA or MO-CMA"):
        OptimizationParams(sigma=0.4).to_dict("IBEA")
    with pytest.raises(ValueError, match="only valid for IBEA"):
        OptimizationParams(eta=10.0).to_dict("MO-CMA")
    with pytest.raises(ValueError, match="only valid for MO-CMA"):
        OptimizationParams(weight_hv=0.5).to_dict("SO-CMA")


def test_optimization_settings_reject_single_member_cma_population():
    with pytest.raises(ValueError, match="at least 2"):
        OptimizationSettings(optimiser="SO-CMA", offspring_size=1)
    with pytest.raises(ValueError, match="at least 2"):
        OptimizationSettings(optimiser="MO-CMA", offspring_size=[1, 20])
    assert OptimizationSettings(optimiser="IBEA", offspring_size=1).offspring_size == 1


def test_offspring_size_field_follows_max_ngen():
    fields = list(OptimizationSettings.model_fields)
    assert fields.index("offspring_size") == fields.index("max_ngen") + 1
    assert "offspring_size" not in OptimizationParams.model_fields


def test_offspring_size_under_optimization_params_is_rejected():
    with pytest.raises(ValidationError) as exc_info:
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(optimization_params={"offspring_size": 7})
        )
    assert any(
        error["loc"][:2] == ("optimization_params", "offspring_size")
        for error in exc_info.value.errors()
    )
    with pytest.raises(ValueError, match="at least 2"):
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(optimization_settings={"offspring_size": 1})
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target_efeatures", None),
        ("target_efeatures", {}),
        ("target_efeatures", {"task_result": "not-an-object"}),
        ("morphology", None),
        ("morphology", {}),
        ("morphology", {"cell_morphology": "not-an-object"}),
    ],
)
def test_inputs_reject_missing_or_wrong_values_at_new_field_path(field, value):
    data = _scan_config_data()
    if value is None:
        data.pop(field)
    else:
        data[field] = value
    with pytest.raises(ValidationError) as exc_info:
        EModelOptimizationScanConfig.model_validate(data)
    assert any(error["loc"][0] == field for error in exc_info.value.errors())


def test_inputs_reject_values_at_legacy_initialize_path():
    data = _scan_config_data()
    data["initialize"] = {
        **data["initialize"],
        "target_efeatures": data.pop("target_efeatures"),
        "morphology": data.pop("morphology"),
    }
    with pytest.raises(ValidationError) as exc_info:
        EModelOptimizationScanConfig.model_validate(data)
    locs = {error["loc"] for error in exc_info.value.errors()}
    assert ("target_efeatures",) in locs
    assert ("morphology",) in locs
    assert ("initialize", "target_efeatures") in locs


@pytest.mark.parametrize(
    ("optimiser", "optimization_params", "message"),
    [
        ("IBEA", {"sigma": 0.4}, "only valid for SO-CMA or MO-CMA"),
        ("MO-CMA", {"eta": 10.0}, "only valid for IBEA"),
        ("SO-CMA", {"weight_hv": 0.5}, "only valid for MO-CMA"),
    ],
)
def test_config_rejects_incompatible_optimizer_fields(optimiser, optimization_params, message):
    with pytest.raises(ValueError, match=message):
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(
                optimization_settings={"optimiser": optimiser},
                optimization_params=optimization_params,
            )
        )


def test_recipe_file_contains_artifact_paths_and_pipeline_settings(tmp_path):
    settings = OptimizationSettings(plot_currentscape=False)
    recipes = build_optimization_recipe("test", "L5", "morphology.swc", "params.json")
    recipes = update_pipeline_settings(
        recipes,
        emodel="test",
        overrides=settings.to_dict(OptimizationParams()),
    )
    recipe_path = tmp_path / "config" / "recipes.json"
    create_dir(recipe_path.parent)
    write_json(recipes, recipe_path, indent=4)

    written = json.loads(recipe_path.read_text(encoding="utf-8"))["test"]
    assert written["features"] == "config/features/test.json"
    assert written["params"] == "config/params/params.json"
    assert written["morph_path"] == "./morphologies/"
    assert written["pipeline_settings"]["plot_currentscape"] is False
    assert written["pipeline_settings"]["optimisation_params"] == {"offspring_size": 5}


def test_feature_and_morphology_staging_write_expected_paths(tmp_path):
    class FakeExtractionTaskResult:
        def download_asset_by_label(self, asset_label, *, dest_dir, db_client, strategy=None):
            del asset_label, db_client, strategy
            path = dest_dir / "downloaded-features.json"
            path.write_text('{"features": []}', encoding="utf-8")
            return path

    class FakeMorphology:
        id = "morphology-1"

        def entity(self, db_client=None):
            del db_client
            return self

    def fetch_assets(entity, selection, output_path, strategy):
        del entity, selection
        # BluePyEModel rejects a linked morphology when the e-model has an iteration tag.
        assert strategy == FetchFileStrategy.copy_or_download
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("1  soma  0 0 0 1 -1\\n", encoding="utf-8")
        result = Mock()
        result.one.return_value = SimpleNamespace(path=path)
        return result

    config = SimpleNamespace(
        initialize=SimpleNamespace(emodel="test"),
        morphology=SimpleNamespace(cell_morphology=FakeMorphology()),
    )
    db_client = Mock()
    db_client.fetch_assets.side_effect = fetch_assets

    features_path = staging.download_extraction_features(
        config,
        FakeExtractionTaskResult(),
        tmp_path,
        object(),
    )
    morphology_filename = staging.stage_morphology(config, tmp_path, db_client)

    assert features_path == tmp_path / "config" / "features" / "test.json"
    assert features_path.read_text(encoding="utf-8") == '{"features": []}'
    assert morphology_filename == "morphology-1.swc"
    assert (tmp_path / "morphologies" / morphology_filename).read_text(encoding="utf-8") == (
        "1  soma  0 0 0 1 -1\\n"
    )


def test_overlapping_rows_warn_and_preserve_broad_to_narrow_order(caplog):
    selection = ParametersSelection(
        base_parameters={
            "all": {"cm": ParameterSelection(value=OptimizationValue(value=1.0))},
            "apical": {"cm": ParameterSelection(value=OptimizationValue(value=2.0))},
        }
    )
    config = SimpleNamespace(
        parameters_selection=selection,
        distance_dependent_distributions={"uniform": UniformDistanceDependentDistribution()},
    )

    params = build_params_definition(params_definition_input_from_config(config), {})

    cm_rows = [parameter for parameter in _parameter_rows(params) if parameter["name"] == "cm"]
    assert [parameter["location"] for parameter in cm_rows] == ["all", "apical"]
    assert len(cm_rows) == 2
    assert "Overlapping parameter rows" in caplog.text


def test_optimization_value_validates_fixed_and_bounds_modes():
    assert OptimizationValue(value=3.0).model_dump()["value"] == pytest.approx(3.0)
    assert OptimizationValue(mode="bounds", bounds=(1.0, 2.0)).model_dump()["bounds"] == (
        1.0,
        2.0,
    )

    with pytest.raises(ValueError, match="fixed optimization value"):
        OptimizationValue()
    with pytest.raises(ValueError, match="Bounds cannot be provided"):
        OptimizationValue(value=1.0, bounds=(0.0, 2.0))
    with pytest.raises(ValueError, match="Bounds are required"):
        OptimizationValue(mode="bounds")
    with pytest.raises(ValueError, match="must be greater"):
        OptimizationValue(mode="bounds", bounds=(2.0, 1.0))
    with pytest.raises(ValueError, match="must be greater"):
        OptimizationValue(mode="bounds", bounds=(1.0, 1.0))
    with pytest.raises(ValueError, match="at least 2 items"):
        OptimizationValue(mode="bounds", bounds=(1.0,))
    with pytest.raises(ValueError, match="at most 2 items"):
        OptimizationValue(mode="bounds", bounds=(1.0, 2.0, 3.0))
    with pytest.raises(ValueError, match="valid number"):
        OptimizationValue(mode="bounds", bounds=(None, 1.0))
    with pytest.raises(ValueError, match="cannot be provided"):
        OptimizationValue(mode="bounds", value=1.0, bounds=(0.0, 2.0))


def test_optimization_value_json_schema_mirrors_mode_rules():
    schema = OptimizationValue.model_json_schema()

    assert schema["if"] == {"properties": {"mode": {"const": "bounds"}}, "required": ["mode"]}
    assert schema["then"]["required"] == ["bounds"]
    assert schema["else"]["required"] == ["value"]
    bounds_array = schema["properties"]["bounds"]["anyOf"][0]
    assert bounds_array == {
        "type": "array",
        "items": {"type": "number"},
        "minItems": 2,
        "maxItems": 2,
        "strictly_increasing": True,
    }


def test_global_parameters_default_is_validated_into_blocks():
    parameters = EModelOptimisationParameters(
        mechanisms=MechanismsBySectionList(
            ion_channel_models=(IonChannelModelFromID(id_str=ICM_ID_STR),),
            mechanism_regions=_somatic_assignment(),
        )
    )
    v_init = parameters.global_parameters["v_init"]

    assert isinstance(v_init, GlobalParameterSelection)
    assert v_init.value.value == pytest.approx(-80.0)


def test_distance_dependent_distribution_rejects_undeclared_placeholders():
    with pytest.raises(ValueError, match="undeclared placeholders"):
        CustomDistanceDependentDistribution(
            function="{value}+{distance}+{typo}",
        )


def test_legacy_base_defaults_are_prepopulated_but_editable():
    selection = ParametersSelection()

    assert selection.global_parameters["v_init"].value.value == pytest.approx(-80.0)
    assert selection.global_parameters["celsius"].value.value == pytest.approx(34.0)
    assert selection.base_parameters["all"]["Ra"].value.value == pytest.approx(100.0)
    assert selection.base_parameters["all"]["g_pas"].value.bounds == (1e-5, 6e-5)
    assert selection.base_parameters["all"]["e_pas"].value.bounds == (-95.0, -60.0)
    assert set(selection.base_parameters) == {"all", "axonal", "somatic", "apical", "basal"}
    assert "myelinated" not in selection.base_parameters
    assert all(
        parameter not in region
        for region in selection.base_parameters.values()
        for parameter in ("ena", "ek")
    )

    edited = selection.model_copy(
        update={
            "global_parameters": {
                **selection.global_parameters,
                "v_init": GlobalParameterSelection(value=OptimizationValue(value=-75.0)),
            }
        }
    )
    assert edited.global_parameters["v_init"].value.value == pytest.approx(-75.0)


def test_ion_channel_metadata_normalizes_mapping_entries_and_units():
    normalized = normalize_ion_channel_model(_model_entity())

    assert normalized.nmodl_suffix == "NaTg"
    assert normalized.find_variable("gNa").name == "gNa_NaTg"
    assert normalized.find_variable("gNa").units == "S/cm2"
    assert normalized.find_variable("ena").variable_type == "GLOBAL"
    assert normalized.ion_names == frozenset({"na"})
    assert [variable.name for variable in normalized.variables] == [
        "gNa_NaTg",
        "vshift_NaTg",
        "ena_NaTg",
    ]


def test_params_builder_emits_complete_deterministic_definition():
    config, _, normalized = _compiler_fixture()
    params = build_params_definition(params_definition_input_from_config(config), normalized)

    assert "morphology" not in params
    assert params["mechanisms"] == {
        "apical": {"mech": ["NaTg"]},
        "somatic": {"mech": ["NaTg"]},
        "all": {"mech": ["pas"]},
    }
    assert params["distributions"] == {
        "decay": {
            "fun": "math.exp({distance}*{constant})*{value}",
            "parameters": ["constant"],
        }
    }
    parameter_rows = _parameter_rows(params)
    assert [(parameter["name"], parameter["location"]) for parameter in parameter_rows] == [
        ("ena_NaTg", "global"),
        ("v_init", "global"),
        ("constant", "distribution_decay"),
        ("Ra", "all"),
        ("e_pas", "all"),
        ("g_pas", "all"),
        ("gNa_NaTg", "apical"),
        ("vshift_NaTg", "apical"),
        ("gNa_NaTg", "somatic"),
    ]
    assert parameter_rows[2]["value"] == [-0.1, 0.0]
    assert parameter_rows[4]["value"] == [-95.0, -60.0]
    assert parameter_rows[5]["value"] == [1e-5, 6e-5]
    assert parameter_rows[8]["dist"] == "decay"
    assert "distribution" not in parameter_rows[8]
    assert "distribution" not in parameter_rows[7]


def test_params_builder_omits_reversal_potential_without_assigned_ion():
    reference = IonChannelModelFromID(id_str=ICM_ID_STR)
    selection = ParametersSelection(
        ion_channel_models=(reference,),
        mechanism_regions={
            "apical": (
                MechanismRegionSelection(
                    ion_channel_model=reference,
                    parameters={
                        "gNa": ParameterSelection(
                            value=OptimizationValue(mode="bounds", bounds=(0.0, 1.0)),
                        ),
                    },
                ),
            ),
        },
    )
    config = SimpleNamespace(
        parameters_selection=selection,
        distance_dependent_distributions={"uniform": UniformDistanceDependentDistribution()},
    )
    normalized = {ICM_ID_STR: normalize_ion_channel_model(_model_entity())}

    params = build_params_definition(params_definition_input_from_config(config), normalized)

    parameter_rows = _parameter_rows(params)
    regional_names = {
        parameter["name"]
        for parameter in parameter_rows
        if parameter["location"] in {"apical", "axonal", "basal", "somatic"}
    }
    ena_locations = {
        parameter["location"] for parameter in parameter_rows if parameter["name"] == "ena"
    }
    assert "ena" not in regional_names
    assert ena_locations == set()
    assert "ek" not in regional_names


def test_params_definition_is_accepted_by_bluepyemodel_parser():
    config, _, normalized = _compiler_fixture()
    params = build_params_definition(params_definition_input_from_config(config), normalized)

    neuron_configuration = NeuronModelConfiguration()
    neuron_configuration.init_from_legacy_dict(params, {"name": "test-morphology"})

    assert neuron_configuration.morphology.name == "test-morphology"
    assert neuron_configuration.mechanism_names == {"NaTg", "pas"}
    assert neuron_configuration.distribution_names == {"decay", "uniform"}
    assert any(
        parameter.name == "gNa_NaTg" and parameter.distribution == "decay"
        for parameter in neuron_configuration.parameters
    )


def test_params_builder_rejects_missing_distribution_and_myelin():
    config, reference, normalized = _compiler_fixture()
    config.parameters_selection.base_parameters["all"]["Ra"].distribution = "missing"
    with pytest.raises(ValueError, match="undeclared distribution"):
        build_params_definition(params_definition_input_from_config(config), normalized)

    myelinated_selection = ParametersSelection(
        ion_channel_models=(reference,),
        base_parameters={
            "myelinated": {"cm": ParameterSelection(value=OptimizationValue(value=0.02))}
        },
    )
    myelinated_config = SimpleNamespace(
        parameters_selection=myelinated_selection,
        distance_dependent_distributions={"uniform": UniformDistanceDependentDistribution()},
    )
    with pytest.raises(ValueError, match="no myelinated section list"):
        build_params_definition(
            params_definition_input_from_config(myelinated_config),
            normalized,
            morphology_capabilities=MorphologyCapabilities(has_myelinated=False),
        )
    with pytest.raises(ValueError, match="did not establish a myelinated section list"):
        build_params_definition(
            params_definition_input_from_config(myelinated_config),
            normalized,
            morphology_capabilities=MorphologyCapabilities(has_myelinated=None),
        )


def test_morph_modifiers_survive_repeated_evaluator_builds():
    model_configuration = SimpleNamespace(morphology=SimpleNamespace(path="cell.swc"))

    # Sharing one list across builds is what broke the HOC export: BluePyEModel rewrites
    # the list in place, so the second build never resolves the HOC snippet again.
    shared = MorphologySettings().to_pipeline_settings()["morph_modifiers"]
    first = define_morphology(model_configuration, morph_modifiers=shared)
    second = define_morphology(model_configuration, morph_modifiers=shared)
    assert isinstance(first.morph_modifiers_hoc[0], str)
    assert second.morph_modifiers_hoc[0] is None

    # Copying per build keeps every HOC snippet that export_emodels_hoc concatenates, and
    # leaves the access point's own pipeline settings free of resolved callables.
    pipeline_settings = SimpleNamespace(**MorphologySettings().to_pipeline_settings())
    builds = [
        define_morphology(
            model_configuration,
            morph_modifiers=fresh_morph_modifiers(pipeline_settings),
        )
        for _ in range(3)
    ]
    assert all(isinstance(build.morph_modifiers_hoc[0], str) for build in builds)
    assert pipeline_settings.morph_modifiers == ["replace_axon_with_taper"]


def test_fresh_morph_modifiers_preserves_empty_and_default_selections():
    without_replacement = MorphologySettings(axon_modifier="none").to_pipeline_settings()

    assert fresh_morph_modifiers(SimpleNamespace(**without_replacement)) == []
    # None must stay None so BluePyEModel keeps applying its own default modifier.
    assert fresh_morph_modifiers(SimpleNamespace(morph_modifiers=None)) is None


def test_local_mechanism_metadata_is_tagged_from_entitycore():
    normalized = {ICM_ID_STR: normalize_ion_channel_model(_model_entity())}
    mechanism = MechanismConfiguration(name="NaTg", location=None)

    tagged = tag_local_mechanisms([mechanism], normalized)
    configuration = NeuronModelConfiguration(available_mechanisms=tagged)
    configuration.add_mechanism(
        "NaTg",
        "somatic",
        version=None,
        temperature=34,
        ljp_corrected=False,
    )

    assert tagged is not None
    assert tagged[0].temperature == 34
    assert tagged[0].ljp_corrected is False
    assert tagged[0].id == ICM_ID_STR
    assert configuration.mechanism_names == {"NaTg"}


def test_stage_mechanisms_deduplicates_nested_models(tmp_path, monkeypatch):
    config, _, _ = _compiler_fixture()
    downloaded = []

    def download_asset(self, *, dest_dir, db_client):
        del dest_dir, db_client
        downloaded.append(self.id_str)

    monkeypatch.setattr(IonChannelModelFromID, "download_asset", download_asset)

    staging.stage_mechanisms(config, tmp_path, object())

    assert downloaded == [ICM_ID_STR]


def test_hand_authored_root_parameter_configuration_builds_and_stages_artifacts(tmp_path):
    root_payload = {
        "mechanisms": {
            "ion_channel_models": [{"id_str": ICM_ID_STR}],
            "mechanism_regions": {
                "apical": [
                    {
                        "ion_channel_model": {"id_str": ICM_ID_STR},
                        "parameters": {
                            "gNa": {
                                "type": "ParameterSelection",
                                "value": {"mode": "bounds", "bounds": [0.0, 1.0]},
                                "distribution": "decay",
                            }
                        },
                    }
                ]
            },
        },
        "global_parameters": {
            "v_init": {
                "type": "GlobalParameterSelection",
                "value": {"mode": "fixed", "value": -80.0},
            },
            "ena": {
                "type": "GlobalParameterSelection",
                "value": {"mode": "fixed", "value": 50.0},
                "ion_channel_model": {"id_str": ICM_ID_STR},
            },
        },
        "base_parameters": {
            "all": {
                "Ra": {"type": "ParameterSelection", "value": {"mode": "fixed", "value": 100.0}},
                "g_pas": {
                    "type": "ParameterSelection",
                    "value": {"mode": "bounds", "bounds": [1e-5, 6e-5]},
                },
                "e_pas": {
                    "type": "ParameterSelection",
                    "value": {"mode": "bounds", "bounds": [-95.0, -60.0]},
                },
            }
        },
    }
    data = _scan_config_data()
    data.pop("emodel_optimisation_parameters")
    data["emodel_optimisation_parameters"] = root_payload
    data["distance_dependent_distributions"] = {
        "decay": {
            "type": "CustomDistanceDependentDistribution",
            "function": "math.exp({distance}*{constant})*{value}",
            "parameters": [
                {
                    "type": "DistributionParameter",
                    "name": "constant",
                    "value": {"type": "OptimizationValue", "mode": "bounds", "bounds": [-0.1, 0.0]},
                }
            ],
        }
    }
    config = EModelOptimizationScanConfig.model_validate(data)
    normalized = {ICM_ID_STR: normalize_ion_channel_model(_model_entity())}
    capabilities = MorphologyCapabilities(
        has_myelinated=True,
        available_physical_sections=("somatic", "basal", "apical", "axonal"),
    )
    artifacts = staging.build_artifacts(
        config,
        db_client=object(),
        mtype="L5",
        morph_filename="morphology.swc",
        morphology_capabilities=capabilities,
        normalized_models=normalized,
    )
    params_path = tmp_path / "config" / "params" / "params.json"
    params_path.parent.mkdir(parents=True)
    params_path.write_text(json.dumps({"parameters": ["stale"]}), encoding="utf-8")

    artifacts.write(tmp_path)

    assert json.loads(params_path.read_text(encoding="utf-8")) == build_params_definition(
        params_definition_input_from_config(config),
        normalized,
        morphology_capabilities=capabilities,
    )
    assert json.loads((tmp_path / "config" / "recipes.json").read_text(encoding="utf-8"))["test"][
        "morphology"
    ] == [["L5", "morphology.swc"]]


def test_parameter_group_view_matches_figma_card_order():
    config, _, _ = _compiler_fixture()

    groups = config.parameters_selection.parameter_group_view

    # Global, Distribution parameters, then configured regions in display order:
    # "all" (base_parameters) and "apical"/"somatic" (mechanism_regions).
    assert [group.key for group in groups] == ["global", "distribution", "all", "somatic", "apical"]
    assert [group.kind for group in groups] == [
        "global",
        "distribution",
        "region",
        "region",
        "region",
    ]
    global_group, distribution_group, all_group, somatic_group, apical_group = groups
    assert global_group.count_label == "2 parameters"
    assert distribution_group.count_label == "1 parameters"
    assert all_group.count_label == "0 channels assigned"
    assert apical_group.count_label == "1 channels assigned"
    assert somatic_group.count_label == "1 channels assigned"
    assert "parameter_group_view" not in config.parameters_selection.model_dump(mode="json")


def test_distribution_group_rows_are_editable_not_read_only():
    config, _, _ = _compiler_fixture()

    rows = config.parameters_selection.parameter_rows("distribution")

    assert [(row.key, row.location, row.editable) for row in rows] == [
        ("distribution_decay.constant", "distribution_decay", True)
    ]
    assert rows[0].name == "constant"
    assert rows[0].distribution == "decay"
    assert rows[0].value.bounds == (-0.1, 0.0)


def test_global_group_rows_list_ordinary_globals_only():
    config, _, _ = _compiler_fixture()

    rows = config.parameters_selection.parameter_rows("global")

    assert [row.key for row in rows] == ["ena", "v_init"]
    assert all(row.kind == "global" for row in rows)


def test_region_group_rows_include_base_and_mechanism_parameters():
    config, _, _ = _compiler_fixture()

    apical_rows = config.parameters_selection.parameter_rows("apical")

    assert {row.name for row in apical_rows} == {"gNa", "vshift"}
    assert all(row.kind == "region" for row in apical_rows)
    assert all(row.mechanism == ICM_ID_STR for row in apical_rows)


def test_parameter_group_view_omits_unconfigured_regions():
    selection = ParametersSelection()

    groups = selection.parameter_group_view

    # Defaults configure base parameters under all, somatic, axonal, apical, and basal;
    # region order follows the catalog's display order.
    assert [group.key for group in groups] == [
        "global",
        "distribution",
        "all",
        "somatic",
        "axonal",
        "apical",
        "basal",
    ]


def test_build_params_definition_unchanged_by_parameter_group_view():
    """The Figma-shaped projection must never influence the compiled params."""
    config, _, normalized = _compiler_fixture()

    before = build_params_definition(params_definition_input_from_config(config), normalized)
    # Touch the projection to ensure it has no side effects on the config.
    _ = config.parameters_selection.parameter_group_view
    _ = config.parameters_selection.parameter_rows("global")
    after = build_params_definition(params_definition_input_from_config(config), normalized)

    assert before == after


def _fake_section(section_type):
    section = SimpleNamespace()
    section.type = section_type
    return section


def test_morphology_preflight_applies_modifier_capabilities(tmp_path, monkeypatch):
    morphio_type = morphio.SectionType
    axon_sections = [_fake_section(morphio_type.axon) for _ in range(3)]

    class FakeMorphology:
        sections = (*axon_sections, _fake_section(morphio_type.soma))

    morphology_path = tmp_path / "morphology.swc"
    morphology_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight,
        "load_morphology_nrn_order",
        lambda _path: FakeMorphology(),
    )

    tapered = morphology_preflight.preflight_morphology(
        morphology_path,
        "replace_axon_with_taper",
    )
    no_replacement = morphology_preflight.preflight_morphology(
        morphology_path,
        "none",
    )

    assert tapered == MorphologyCapabilities(
        has_myelinated=True,
        axonal_section_count=3,
        available_physical_sections=("somatic", "axonal"),
    )
    assert no_replacement == MorphologyCapabilities(
        has_myelinated=None,
        axonal_section_count=3,
        available_physical_sections=("somatic", "axonal"),
    )


def test_morphology_preflight_detects_soma_points_without_soma_section(tmp_path, monkeypatch):
    morphio_type = morphio.SectionType
    axon_sections = [_fake_section(morphio_type.axon) for _ in range(3)]

    class FakeMorphology:
        sections = tuple(axon_sections)
        soma = SimpleNamespace(points=((0.0, 0.0, 0.0),))

    morphology_path = tmp_path / "morphology.swc"
    morphology_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight,
        "load_morphology_nrn_order",
        lambda _path: FakeMorphology(),
    )

    capabilities = morphology_preflight.preflight_morphology(
        morphology_path,
        "replace_axon_with_taper",
    )

    assert capabilities.available_physical_sections == ("somatic", "axonal")


def test_morphology_preflight_synthesizes_axon_availability_without_source_axon(
    tmp_path, monkeypatch
):
    morphio_type = morphio.SectionType

    class FakeMorphology:
        sections = (_fake_section(morphio_type.soma),)

    morphology_path = tmp_path / "morphology.swc"
    morphology_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight,
        "load_morphology_nrn_order",
        lambda _path: FakeMorphology(),
    )

    capabilities = morphology_preflight.preflight_morphology(
        morphology_path,
        "replace_axon_olfactory_bulb",
    )

    assert capabilities.axonal_section_count == 0
    assert capabilities.available_physical_sections == ("somatic", "axonal")


def test_morphology_preflight_reports_available_physical_sections_in_catalog_order(
    tmp_path, monkeypatch
):
    morphio_type = morphio.SectionType
    axon_sections = [_fake_section(morphio_type.axon) for _ in range(3)]

    class FakeMorphology:
        sections = (
            _fake_section(morphio_type.apical_dendrite),
            *axon_sections,
            _fake_section(morphio_type.soma),
            _fake_section(morphio_type.basal_dendrite),
        )

    morphology_path = tmp_path / "morphology.swc"
    morphology_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight,
        "load_morphology_nrn_order",
        lambda _path: FakeMorphology(),
    )

    capabilities = morphology_preflight.preflight_morphology(
        morphology_path,
        "replace_axon_with_taper",
    )

    assert capabilities.available_physical_sections == ("somatic", "basal", "apical", "axonal")


def test_params_builder_accepts_composite_region_with_partial_morphology():
    config, _, normalized = _compiler_fixture()
    config.parameters_selection = config.parameters_selection.model_copy(
        update={"mechanism_regions": {}, "base_parameters": {"all": {}}}
    )
    capabilities = MorphologyCapabilities(
        has_myelinated=True,
        axonal_section_count=3,
        available_physical_sections=("somatic", "axonal"),
    )

    params = build_params_definition(
        params_definition_input_from_config(config),
        normalized,
        morphology_capabilities=capabilities,
    )

    assert params["parameters"]


def test_params_builder_rejects_missing_primitive_region():
    config, _, normalized = _compiler_fixture()

    axon_only_capabilities = MorphologyCapabilities(
        has_myelinated=True,
        axonal_section_count=3,
        available_physical_sections=("somatic", "axonal"),
    )

    with pytest.raises(ValueError, match=r"no source sections for \['apical'\]"):
        build_params_definition(
            params_definition_input_from_config(config),
            normalized,
            morphology_capabilities=axon_only_capabilities,
        )


def test_morphology_capabilities_without_preflight_skips_region_check():
    """Direct construction (no preflight) must not spuriously reject configured regions."""
    config, _, normalized = _compiler_fixture()

    # available_physical_sections defaults to (): "not inspected".
    params = build_params_definition(
        params_definition_input_from_config(config),
        normalized,
        morphology_capabilities=MorphologyCapabilities(has_myelinated=True),
    )

    assert params["parameters"]


def test_morphology_preflight_rejects_insufficient_source_axon_sections(tmp_path, monkeypatch):
    class FakeSection:
        type = morphio.SectionType.axon

    class FakeMorphology:
        sections = (FakeSection(), FakeSection())

    morphology_path = tmp_path / "morphology.swc"
    morphology_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        morphology_preflight,
        "load_morphology_nrn_order",
        lambda _path: FakeMorphology(),
    )

    with pytest.raises(ValueError, match="requires at least 3"):
        morphology_preflight.preflight_morphology(
            morphology_path,
            "replace_axon_with_taper",
        )


def test_root_emodel_optimisation_parameters_normalizes_to_canonical_selection():
    reference = IonChannelModelFromID(id_str=ICM_ID_STR)
    root = EModelOptimisationParameters(
        mechanisms=MechanismsBySectionList(
            ion_channel_models=(reference,),
            mechanism_regions={
                "apical": (
                    MechanismRegionSelection(
                        ion_channel_model=reference,
                        parameters={
                            "gNa": ParameterSelection(
                                value=OptimizationValue(mode="bounds", bounds=(0.0, 1.0)),
                            )
                        },
                    ),
                )
            },
        ),
        base_parameters={},
    )
    data = _scan_config_data()
    data.pop("emodel_optimisation_parameters")
    data["emodel_optimisation_parameters"] = root

    config = EModelOptimizationScanConfig.model_validate(data)
    canonical = config.parameters_selection

    assert canonical.ion_channel_models == (reference,)
    assert canonical.mechanism_regions["apical"][0].parameters["gNa"].value.bounds == (
        0.0,
        1.0,
    )
    serialized = config.model_dump(mode="json")
    assert "emodel_optimisation_parameters" in serialized
    assert "parameters_selection" not in serialized


def test_single_config_asset_round_trips_plural_parameters_field(tmp_path):
    config = EModelOptimizationSingleConfig.model_validate(_scan_config_data())
    config.idx = 0
    config.single_coordinate_scan_params = SingleCoordinateScanParams()
    asset_path = tmp_path / "config.json"

    config.serialize(asset_path)
    payload = json.loads(asset_path.read_text(encoding="utf-8"))
    restored = deserialize_obi_object_from_json_data(payload)

    assert payload["emodel_optimisation_parameters"]["mechanisms"]["ion_channel_models"] == [
        {"id_str": ICM_ID_STR, "type": "IonChannelModelFromID"}
    ]
    assert "parameters_selection" not in payload
    assert isinstance(restored, EModelOptimizationSingleConfig)
    assert restored.emodel_optimisation_parameters.mechanisms.ion_channel_models == (
        IonChannelModelFromID(id_str=ICM_ID_STR),
    )


def test_root_parameters_selection_payload_is_rejected():
    data = _scan_config_data()
    data["parameters_selection"] = ParametersSelection(
        ion_channel_models=(IonChannelModelFromID(id_str=ICM_ID_STR),),
        mechanism_regions=_somatic_assignment(),
        base_parameters={},
    ).model_dump(mode="json")

    with pytest.raises(ValidationError) as exc_info:
        EModelOptimizationScanConfig.model_validate(data)
    assert any(error["loc"][0] == "parameters_selection" for error in exc_info.value.errors())


def test_root_parameter_configuration_preserves_compiler_output():
    legacy_config, _, normalized = _compiler_fixture()
    # Values now live on the custom distribution, so they are dropped from the selection here
    # and must be re-collected from distance_dependent_distributions to match the legacy output.
    root = EModelOptimisationParameters.from_parameters_selection(
        legacy_config.parameters_selection.model_copy(update={"distribution_parameters": {}})
    )
    data = _scan_config_data()
    data.pop("emodel_optimisation_parameters")
    data["emodel_optimisation_parameters"] = root
    data["distance_dependent_distributions"] = {
        "decay": legacy_config.distance_dependent_distributions["decay"]
    }

    new_config = EModelOptimizationScanConfig.model_validate(data)

    assert build_params_definition(
        params_definition_input_from_config(new_config), normalized
    ) == build_params_definition(
        params_definition_input_from_config(legacy_config),
        normalized,
    )


def test_mechanism_filing_validates_duplicates_and_unselected_models_directly():
    selected = IonChannelModelFromID(id_str=ICM_ID_STR)

    with pytest.raises(ValueError, match="must not contain duplicate entity IDs"):
        MechanismsBySectionList(
            ion_channel_models=(selected, selected), mechanism_regions=_somatic_assignment()
        )

    with pytest.raises(ValueError, match="must also be listed in ion_channel_models"):
        MechanismsBySectionList(
            ion_channel_models=(selected,),
            mechanism_regions={
                "somatic": (
                    MechanismRegionSelection(
                        ion_channel_model=IonChannelModelFromID(id_str=ICM2_ID_STR),
                    ),
                )
            },
        )


def test_root_parameter_block_validates_global_model_reference_directly():
    selected = IonChannelModelFromID(id_str=ICM_ID_STR)

    with pytest.raises(ValueError, match="Global parameter 'ena' source must also be listed"):
        EModelOptimisationParameters(
            mechanisms=MechanismsBySectionList(
                ion_channel_models=(selected,), mechanism_regions=_somatic_assignment()
            ),
            global_parameters={
                "ena": GlobalParameterSelection(
                    value=OptimizationValue(value=50.0),
                    ion_channel_model=IonChannelModelFromID(id_str=ICM2_ID_STR),
                )
            },
            base_parameters={},
        )


def test_no_replacement_keeps_myelinated_choice_unavailable():
    settings = MorphologySettings(axon_modifier=AxonModifier.none)
    myelinated_choice = {choice.name: choice for choice in settings.section_list_choices()}[
        "myelinated"
    ]

    assert settings.expected_myelinated is None
    assert "myelinated" not in settings.available_section_list_names()
    assert not myelinated_choice.available
    assert myelinated_choice.availability == SectionListAvailability.unavailable


@pytest.mark.parametrize("field_name", ["base_parameters", "mechanism_regions"])
def test_no_replacement_rejects_myelinated_configuration_rows(field_name):
    reference = IonChannelModelFromID(id_str=ICM_ID_STR)
    if field_name == "base_parameters":
        selection = ParametersSelection(
            ion_channel_models=(reference,),
            mechanism_regions=_somatic_assignment(),
            base_parameters={
                "myelinated": {
                    "cm": ParameterSelection(value=OptimizationValue(value=0.02)),
                }
            },
        )
    else:
        selection = ParametersSelection(
            ion_channel_models=(reference,),
            mechanism_regions={
                "myelinated": (MechanismRegionSelection(ion_channel_model=reference),)
            },
            base_parameters={},
        )
    data = _scan_config_data()
    data.pop("emodel_optimisation_parameters")
    data["morphology_settings"] = {"axon_modifier": AxonModifier.none.value}
    data["emodel_optimisation_parameters"] = EModelOptimisationParameters.from_parameters_selection(
        selection
    ).model_dump(mode="json")

    with pytest.raises(
        ValueError,
        match=rf"emodel_optimisation_parameters\.{field_name}\.myelinated.*unavailable",
    ):
        EModelOptimizationScanConfig.model_validate(data)


def test_morphology_settings_rejects_removed_source_myelinated_override():
    with pytest.raises(ValueError, match="source_has_myelinated"):
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(
                morphology_settings={
                    "axon_modifier": AxonModifier.none.value,
                    "source_has_myelinated": True,
                }
            )
        )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"expanded_sections": ()}, "must expand"),
        ({"expanded_sections": ("apical", "apical")}, "duplicate"),
        ({"expanded_sections": ("apical",), "is_composite": True}, "multiple"),
        (
            {"name": "myelinated", "expanded_sections": ("apical",)},
            "may only expand",
        ),
        (
            {
                "name": "somatic",
                "expanded_sections": ("somatic",),
                "requires_myelinated": True,
            },
            "marked as requiring",
        ),
        (
            {
                "expanded_sections": ("apical", "myelinated"),
                "is_composite": True,
            },
            "must not contain myelinated",
        ),
    ],
)
def test_section_list_definition_rejects_invalid_expansions(overrides, message):
    values = {
        "name": "all",
        "label": "All sections",
        "description": "All sections",
        "expanded_sections": ("apical", "basal"),
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=message):
        SectionListDefinition(**values)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {"available": True, "availability": SectionListAvailability.unavailable},
            "cannot have unavailable status",
        ),
        (
            {"available": False, "availability": SectionListAvailability.available},
            "must have unavailable status",
        ),
        ({"available": True, "disabled_reason": "not selectable"}, "cannot have a disabled reason"),
        (
            {"available": False, "availability": SectionListAvailability.unavailable},
            "needs a disabled reason",
        ),
    ],
)
def test_section_list_choice_rejects_inconsistent_availability(overrides, message):
    values = {
        "name": "somatic",
        "label": "Somatic",
        "description": "Somatic sections",
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=message):
        SectionListChoice(**values)


def test_section_list_catalog_validates_and_exposes_form_metadata():
    catalog = DEFAULT_SECTION_LIST_CATALOG
    definitions = catalog.definitions

    assert catalog.available("somatic")
    assert not catalog.available("myelinated", axon_modifier=AxonModifier.none)
    assert catalog.schema_choices()[0]["display_order"] == 0
    assert set(catalog.schema_availability_by_modifier()) == {
        modifier.value for modifier in AxonModifier
    }
    assert catalog.to_alias_expansions()["all"] == [
        "apical",
        "basal",
        "somatic",
        "axonal",
    ]

    no_replacement = catalog.choice("myelinated", axon_modifier=AxonModifier.none)
    assert "staged SWC path" in no_replacement.description
    assert "cannot establish" in no_replacement.disabled_reason

    with pytest.raises(ValueError, match="unique names"):
        SectionListCatalog(definitions=(*definitions, definitions[0]))
    with pytest.raises(ValueError, match="missing definitions"):
        SectionListCatalog(definitions=definitions[:-1])
    with pytest.raises(ValueError, match="Unsupported section-list name"):
        catalog.definition("not-a-section-list")


def test_input_entities_resolves_nested_root_mechanism_references(monkeypatch):
    config = EModelOptimizationScanConfig.model_validate(_scan_config_data())

    def fake_entity(self, db_client):
        del db_client
        return self.id_str

    monkeypatch.setattr("obi_one.core.entity_from_id.EntityFromID.entity", fake_entity)

    assert config.input_entities(object()) == [TARGET_ID_STR, MORPHOLOGY_ID_STR, ICM_ID_STR]


def test_section_list_choice_exposes_enabled_alias():
    assert DEFAULT_SECTION_LIST_CATALOG.choice("somatic").enabled


def test_stage_traces_returns_only_derivation_trace_ids():
    extraction = SimpleNamespace(
        entity=lambda **_: SimpleNamespace(id="extraction-1"),
    )
    derivations = [
        SimpleNamespace(used=SimpleNamespace(id="trace-1")),
        SimpleNamespace(used=None),
        SimpleNamespace(used=SimpleNamespace(id=None)),
        SimpleNamespace(used=SimpleNamespace(id="trace-2")),
    ]
    search_entity = Mock(return_value=derivations)
    db_client = SimpleNamespace(search_entity=search_entity)

    assert staging.stage_traces(extraction, db_client) == ["trace-1", "trace-2"]
    assert search_entity.call_args.kwargs["query"] == {"generated__id": "extraction-1"}


def test_derive_mtype_uses_first_label_and_handles_empty_mtypes():
    morphology_entity = SimpleNamespace(mtypes=[SimpleNamespace(pref_label="L5_TTPC")])
    morphology = SimpleNamespace(entity=lambda **_: morphology_entity)
    config = SimpleNamespace(morphology=SimpleNamespace(cell_morphology=morphology))

    assert staging.derive_mtype(config, object()) == "L5_TTPC"

    morphology.entity = lambda **_: SimpleNamespace(mtypes=[])
    assert staging.derive_mtype(config, object()) is None

    morphology.entity = lambda **_: SimpleNamespace()
    assert staging.derive_mtype(config, object()) is None


def test_execute_uses_morphology_metadata_for_local_access_point(tmp_path, monkeypatch):
    access_points = []

    class FakeLocalAccessPoint:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            access_points.append(self)

    monkeypatch.setattr(
        "bluepyemodel.access_point.local.LocalAccessPoint",
        FakeLocalAccessPoint,
    )
    monkeypatch.setattr(
        "bluepyemodel.optimisation.setup_and_run_optimisation",
        Mock(),
    )

    def store_best_model(**_kwargs):
        # store_best_model writes final.json, which registration then reads
        (tmp_path / "final.json").write_text(
            json.dumps({"test__7": {"emodel": "test", "seed": 7, "score": 1.0}}),
            encoding="utf-8",
        )

    monkeypatch.setattr("bluepyemodel.optimisation.store_best_model", store_best_model)
    monkeypatch.setattr(
        "bluepyemodel.export_emodel.export_emodel.export_emodels_sonata",
        Mock(),
    )
    monkeypatch.setattr(task_module.emodel_building_utils, "compile_mechanisms", Mock())
    monkeypatch.setattr(task_module.emodel_building_utils, "run_plot_models", Mock())
    monkeypatch.setattr(task_module, "run_inline_validation", Mock(return_value=None))
    monkeypatch.setattr(task_module, "preflight_morphology", Mock(return_value=object()))
    monkeypatch.setattr(task_module, "resolve_ion_channel_models", Mock(return_value={}))
    monkeypatch.setattr(staging, "derive_mtype", Mock(return_value="L5_TTPC"))
    monkeypatch.setattr(staging, "download_extraction_features", Mock())
    monkeypatch.setattr(staging, "stage_morphology", Mock(return_value="morphology.swc"))
    monkeypatch.setattr(staging, "stage_mechanisms", Mock())
    monkeypatch.setattr(staging, "stage_traces", Mock(return_value=["trace-1"]))
    artifacts = Mock()
    monkeypatch.setattr(staging, "build_artifacts", Mock(return_value=artifacts))
    monkeypatch.setattr(task_module, "align_validation_protocols", Mock(return_value=[]))

    species = SimpleNamespace(name="Mus musculus")
    brain_region = SimpleNamespace(name="Somatosensory cortex")
    metadata_entities = Mock(return_value=(species, brain_region))
    morphology = SimpleNamespace(metadata_entities=metadata_entities)
    etype = SimpleNamespace(entity=Mock(return_value=SimpleNamespace(pref_label="cADpyr")))
    config = SimpleNamespace(
        coordinate_output_root=tmp_path,
        initialize=SimpleNamespace(emodel="test", etype=etype),
        target_efeatures=SimpleNamespace(task_result=object()),
        morphology=SimpleNamespace(cell_morphology=morphology),
        morphology_settings=SimpleNamespace(axon_modifier="none"),
        parameters_selection=SimpleNamespace(ion_channel_model_references=()),
        optimization_settings=SimpleNamespace(seed=7, offspring_size=2, max_ngen=1),
    )
    task = EModelOptimizationTask.model_construct(config=config)

    result = task.execute(db_client=None)

    assert result == tmp_path.resolve()
    assert len(access_points) == 1
    assert access_points[0].kwargs["species"] == "Mus musculus"
    assert access_points[0].kwargs["brain_region"] == "Somatosensory cortex"
    metadata_entities.assert_called_once_with(db_client=None)
    artifacts.write.assert_called_once_with(tmp_path.resolve())


def test_parse_final_json_reads_the_bluepyemodel_entry_of_the_seed(tmp_path):
    final_path = tmp_path / "final.json"
    with pytest.raises(ValueError, match=r"final\.json not found"):
        registration.parse_final_json(final_path, "test", seed=1)

    final_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="no scored entry"):
        registration.parse_final_json(final_path, "test", seed=1)

    # BluePyEModel's LocalAccessPoint layout: keyed "<emodel>__<seed>", the total under
    # "score" and the per-objective scores under "fitness"; no currents.
    final_path.write_text(
        json.dumps(
            {
                "test__1": {
                    "emodel": "test",
                    "seed": 1,
                    "score": 3258.3,
                    "fitness": {"IDrest_0.162.soma.v.mean_frequency": 250.0},
                    "iteration": None,
                },
                "test__2": {"emodel": "test", "seed": 2, "score": 12.5, "iteration": "abc123"},
                "other__1": {"emodel": "other", "seed": 1, "score": 1.0},
            }
        ),
        encoding="utf-8",
    )
    assert registration.parse_final_json(final_path, "test", seed=1) == {
        "name": "test",
        "total_score": pytest.approx(3258.3),
        "holding_current": None,
        "threshold_current": None,
        "iteration": "0",
    }
    assert registration.parse_final_json(final_path, "test", seed=2)["iteration"] == "abc123"
    with pytest.raises(ValueError, match="seed=3"):
        registration.parse_final_json(final_path, "test", seed=3)


def _final_entry(seed: int, features: dict) -> dict:
    """A ``final.json`` entry as BluePyEModel's LocalAccessPoint stores it."""
    return {
        "emodel": "L5PC",
        "seed": seed,
        "iteration": None,
        "score": 6654.35,
        "fitness": {"IDrest_150.0.soma.v.mean_frequency": 1.5},
        "features": features,
    }


def test_parse_final_json_threshold_based_model(tmp_path):
    """The model is keyed ``<emodel>__<seed>``; its currents are among its features."""
    final_path = tmp_path / "final.json"
    features = {
        "SearchHoldingCurrent.soma.v.bpo_holding_current": -0.00625,
        "SearchThresholdCurrent.soma.v.bpo_threshold_current": 0.267,
        "IDrest_150.0.soma.v.mean_frequency": 12.0,
    }
    final_path.write_text(
        json.dumps({"L5PC__1": _final_entry(1, features), "L5PC__2": _final_entry(2, {})}),
        encoding="utf-8",
    )

    assert registration.parse_final_json(final_path, "L5PC", 1) == {
        "name": "L5PC",
        "total_score": 6654.35,
        "holding_current": -0.00625,
        "threshold_current": 0.267,
        "iteration": "0",
    }


def test_parse_final_json_absolute_model_has_no_currents(tmp_path):
    final_path = tmp_path / "final.json"
    entry = _final_entry(1, {"IDrest_0.3.soma.v.mean_frequency": 12.0}) | {"iteration": "abc12"}
    final_path.write_text(json.dumps({"L5PC__1": entry}), encoding="utf-8")

    metrics = registration.parse_final_json(final_path, "L5PC", 1)

    assert metrics["total_score"] == pytest.approx(6654.35)
    assert metrics["holding_current"] is None
    assert metrics["threshold_current"] is None
    assert metrics["iteration"] == "abc12"


def test_upload_optimization_assets_is_a_no_op_regardless_of_present_files(tmp_path, caplog):
    """entitycore has no allowed asset label for recipes/params/SONATA on TaskResult.

    See ``registration.upload_optimization_assets`` docstring: uploads used to happen
    here but always failed with a 422 ``ASSET_INVALID_SCHEMA``, so this is now a no-op
    that only logs a warning when there would have been something to upload.
    """
    recipes_path = tmp_path / "config" / "recipes.json"
    params_path = tmp_path / "config" / "params" / "params.json"
    recipes_path.parent.mkdir(parents=True)
    params_path.parent.mkdir(parents=True)
    recipes_path.write_text("{}", encoding="utf-8")
    params_path.write_text("{}", encoding="utf-8")
    sonata_dir = tmp_path / "export_emodels_sonata"
    sonata_dir.mkdir()
    sonata_file = sonata_dir / "emodel" / "morphology.hoc"
    sonata_file.parent.mkdir()
    sonata_file.write_text("hoc", encoding="utf-8")

    registration.upload_optimization_assets(tmp_path, "task-result-1")
    assert "Skipping upload" in caplog.text

    caplog.clear()
    empty_root = tmp_path / "empty"
    (empty_root / "export_emodels_sonata").mkdir(parents=True)
    registration.upload_optimization_assets(empty_root, "task-result-2")
    assert "Skipping upload" not in caplog.text


def test_tag_local_mechanisms_handles_missing_and_unknown_mechanisms():
    normalized = {ICM_ID_STR: normalize_ion_channel_model(_model_entity())}
    unknown = MechanismConfiguration(name="Unknown", location=None)

    assert tag_local_mechanisms(None, normalized) is None
    assert tag_local_mechanisms([unknown], normalized) == [unknown]


def test_download_extraction_features_keeps_already_named_target(tmp_path):
    class AlreadyNamedExtraction:
        def download_asset_by_label(self, asset_label, *, dest_dir, db_client, strategy=None):
            del asset_label, db_client, strategy
            path = dest_dir / "test.json"
            path.write_text("{}", encoding="utf-8")
            return path

    config = SimpleNamespace(initialize=SimpleNamespace(emodel="test"))

    result = staging.download_extraction_features(
        config, AlreadyNamedExtraction(), tmp_path, object()
    )

    assert result == tmp_path / "config" / "features" / "test.json"
    assert result.read_text(encoding="utf-8") == "{}"


def test_build_artifacts_resolves_models_when_not_supplied(monkeypatch):
    config, reference, normalized = _compiler_fixture()
    db_client = object()
    sentinel = object()
    resolved_calls = []
    build_calls = []

    def resolve(references, client):
        resolved_calls.append((references, client))
        return normalized

    def build(artifact_input, normalized_models):
        build_calls.append((artifact_input, normalized_models))
        return sentinel

    artifact_input_calls = []
    artifact_input = object()

    def to_artifact_input(config_arg, **kwargs):
        artifact_input_calls.append((config_arg, kwargs))
        return artifact_input

    monkeypatch.setattr(staging, "resolve_ion_channel_models", resolve)
    monkeypatch.setattr(staging, "build_optimization_artifacts", build)
    monkeypatch.setattr(staging, "optimization_artifact_input_from_config", to_artifact_input)

    result = staging.build_artifacts(
        config,
        db_client=db_client,
        mtype="L5",
        morph_filename="morphology.swc",
        morphology_capabilities=None,
    )

    assert result is sentinel
    assert resolved_calls == [((reference,), db_client)]
    assert artifact_input_calls == [
        (
            config,
            {
                "mtype": "L5",
                "morphology_filename": "morphology.swc",
                "morphology_capabilities": None,
            },
        )
    ]
    assert build_calls == [(artifact_input, normalized)]


def test_default_section_list_catalog_is_the_canonical_catalog():
    assert DEFAULT_SECTION_LIST_CATALOG.definitions
    assert DEFAULT_SECTION_LIST_CATALOG.expand("all") == (
        "apical",
        "basal",
        "somatic",
        "axonal",
    )


def test_distribution_dictionary_accepts_standard_entries_keyed_by_fixed_name():
    config = EModelOptimizationScanConfig.model_validate(
        _scan_config_data(
            distance_dependent_distributions={
                "Uniform 1": {"type": "UniformDistanceDependentDistribution"},
                "Step 1": {"type": "StepDistanceDependentDistribution"},
                "decay": {
                    "type": "CustomDistanceDependentDistribution",
                    "function": "math.exp({distance}*-0.01)*{value}",
                },
            }
        )
    )
    # Every entry keeps its dictionary key, except standards BluePyEModel references by their
    # fixed name: step (runtime placeholders) and uniform (the "no distribution" default).
    bpem = params_definition_input_from_config(config).distance_dependent_distributions
    assert set(bpem) == {"uniform", "step", "decay"}


def test_standard_distribution_settings_reach_bluepyemodel():
    config = EModelOptimizationScanConfig.model_validate(
        _scan_config_data(
            distance_dependent_distributions={
                "Exp 1": {
                    "type": "ExponentialDistanceDependentDistribution",
                    "soma_ref_location": 0.0,
                },
                "Step 1": {
                    "type": "StepDistanceDependentDistribution",
                    "soma_ref_location": 0.25,
                },
            }
        )
    )
    bpem = params_definition_input_from_config(config).distance_dependent_distributions
    # Exp keeps its dictionary key; step normalizes to its canonical runtime name.
    assert bpem["Exp 1"].soma_ref_location == pytest.approx(0.0)
    assert bpem["step"].soma_ref_location == pytest.approx(0.25)
    assert bpem["step"].to_emc_dict()["name"] == "step"


def test_distribution_dictionary_allows_same_type_under_distinct_keys():
    # Two exponentials under distinct keys are distinct distributions: each keeps its key.
    config = EModelOptimizationScanConfig.model_validate(
        _scan_config_data(
            distance_dependent_distributions={
                "a": {"type": "ExponentialDistanceDependentDistribution"},
                "b": {"type": "ExponentialDistanceDependentDistribution"},
            }
        )
    )
    bpem = params_definition_input_from_config(config).distance_dependent_distributions
    assert {"a", "b"} <= set(bpem)


def test_distribution_dictionary_rejects_duplicate_runtime_names():
    # Runtime-name standards (step) normalize to their canonical name, so two of them collide.
    with pytest.raises(ValueError, match=r"declared more than once: \['step'\]"):
        EModelOptimizationScanConfig.model_validate(
            _scan_config_data(
                distance_dependent_distributions={
                    "s1": {"type": "StepDistanceDependentDistribution"},
                    "s2": {"type": "StepDistanceDependentDistribution"},
                }
            )
        )


def test_params_compilation_resolves_keyed_and_runtime_name_distributions():
    """Compile params.json through BluePyEModel for the full range of distribution kinds.

    This is the launch run's params/recipe stage without entitycore or NEURON. It guards the
    distribution-naming contract end to end: a standard kept under the user's key (``Exp 0``),
    standards BluePyEModel references by canonical name (``uniform`` default, ``step`` runtime
    placeholders), and a custom referenced by key. Every emitted parameter reference must point
    at a distribution the recipe declares, which is exactly what used to crash the compiler.
    """
    selection = ParametersSelection(
        base_parameters={
            "all": {
                "cm": ParameterSelection(value=OptimizationValue(value=1.0), distribution="Exp 0"),
                "g_pas": ParameterSelection(
                    value=OptimizationValue(value=1.0), distribution="My Step"
                ),
                "e_pas": ParameterSelection(
                    value=OptimizationValue(value=-70.0), distribution="Decay"
                ),
                "Ra": ParameterSelection(value=OptimizationValue(value=100.0)),
            }
        },
        distribution_parameters={"Decay": {"constant": OptimizationValue(value=2.0)}},
    )
    config = SimpleNamespace(
        parameters_selection=selection,
        distance_dependent_distributions={
            "Exp 0": ExponentialDistanceDependentDistribution(),
            "Uniform 1": UniformDistanceDependentDistribution(),
            "My Step": StepDistanceDependentDistribution(),
            "Decay": CustomDistanceDependentDistribution(
                function="math.exp({distance}*{constant})*{value}",
                parameters=[{"name": "constant", "value": {"value": 2.0}}],
            ),
        },
    )

    params = build_params_definition(params_definition_input_from_config(config), {})

    # The keyed standard keeps its key; runtime-name standards use canonical names; uniform (the
    # "no distribution" default) is never emitted.
    assert set(params["distributions"]) == {"Exp 0", "step", "Decay"}
    assert params["distributions"]["Exp 0"]["fun"] == (
        "(-0.8696 + 2.087*math.exp(({distance})*0.0031))*{value}"
    )

    references = {
        parameter["name"]: parameter.get("dist")
        for parameter in _parameter_rows(params)
        if parameter["location"] == "all"
    }
    assert references == {
        "cm": "Exp 0",
        "g_pas": "step",
        "e_pas": "Decay",
        "Ra": None,  # uniform default: compiled without a dist key
    }
    # Every emitted reference resolves to a declared distribution (no dangling references).
    assert {ref for ref in references.values() if ref} <= set(params["distributions"])
