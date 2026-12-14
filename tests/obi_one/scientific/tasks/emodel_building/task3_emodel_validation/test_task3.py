import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from entitysdk.exception import IteratorResultError
from entitysdk.models import TaskConfig
from entitysdk.types import AssetLabel, TaskConfigType
from pydantic import ValidationError

pytest.importorskip("bluepyemodel")

from obi_one.scientific.tasks.emodel_building import validation_scoring
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation import (
    registration,
    staging,
)
from obi_one.scientific.tasks.emodel_building.task3_emodel_validation.config import (
    EModelValidationSingleConfig,
)

INFO = {"campaign_name": "c", "campaign_description": "d"}


OPTIMISATION_TARGETS = "opt-extraction-id"


def make_config(targets=OPTIMISATION_TARGETS, **kwargs) -> EModelValidationSingleConfig:
    return EModelValidationSingleConfig(
        info=INFO,
        emodel={"emodel": {"id_str": "emodel-id"}},
        target_efeatures={"task_result": {"id_str": targets}},
        **kwargs,
    )


def write_features(path, names, validation=()):
    protocols = [{"name": n, "stimuli": [], "validation": n in validation} for n in names]
    path.write_text(json.dumps({"efeatures": [], "protocols": protocols}), encoding="utf-8")


def optimisation_config(validation_protocols=("IDrest_250",)):
    return SimpleNamespace(
        target_efeatures=SimpleNamespace(task_result=SimpleNamespace(id_str=OPTIMISATION_TARGETS)),
        optimization_settings=SimpleNamespace(
            validation_protocols=validation_protocols,
            validation_function="max_score",
            validation_threshold=5.0,
        ),
    )


class TestResolveSettings:
    def test_defaults_come_from_optimisation(self, tmp_path):
        features = tmp_path / "f.json"
        write_features(features, ["IDrest_150", "IDrest_250"])
        settings = staging.resolve_settings(make_config(), optimisation_config(), features)
        assert settings.validation_protocols == ["IDrest_250"]
        assert settings.validation_function == "max_score"
        assert settings.validation_threshold == pytest.approx(5.0)
        assert settings.validation_protocols_only is False

    def test_falls_back_to_protocols_flagged_by_extraction(self, tmp_path):
        features = tmp_path / "f.json"
        write_features(features, ["IDrest_150", "IDrest_250"], validation=("IDrest_250",))
        settings = staging.resolve_settings(make_config(), optimisation_config(()), features)
        assert settings.validation_protocols == ["IDrest_250"]

    def test_fresh_extraction_defaults_to_all_protocols(self, tmp_path):
        features = tmp_path / "f.json"
        write_features(features, ["IDrest_150", "IV_-40"])
        config = make_config(targets="fresh-extraction-id")
        settings = staging.resolve_settings(config, optimisation_config(), features)
        assert settings.validation_protocols == ["IDrest_150", "IV_-40"]

    @pytest.mark.parametrize("validation_protocols_only", [False, True])
    def test_no_held_out_protocol_raises(self, tmp_path, validation_protocols_only):
        """Scoring the optimisation protocols alone would pass an unchecked model."""
        features = tmp_path / "f.json"
        write_features(features, ["IDrest_150"])
        config = make_config(settings={"validation_protocols_only": validation_protocols_only})
        with pytest.raises(ValueError, match="No validation protocol to score"):
            staging.resolve_settings(config, optimisation_config(()), features)


def test_mark_validation_protocols(tmp_path):
    features = tmp_path / "f.json"
    write_features(features, ["IDrest_150", "IDrest_250"], validation=("IDrest_150",))
    staging.mark_validation_protocols(features, ["IDrest_250.0"])
    flags = {p["name"]: p["validation"] for p in json.loads(features.read_text())["protocols"]}
    assert flags == {"IDrest_150": False, "IDrest_250": True}


def test_stage_final_entry_keeps_only_the_seed(tmp_path, monkeypatch):
    final = {
        "L5PC__1": {"emodel": "L5PC", "seed": 1, "validated": True, "validation_fitness": {"a": 1}},
        "L5PC__2": {"emodel": "L5PC", "seed": 2},
    }
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps(final), encoding="utf-8")
    monkeypatch.setattr(staging.db_sdk, "fetch_asset_by_label", lambda **_: summary)
    provenance = SimpleNamespace(
        emodel=SimpleNamespace(seed=1),
        config=SimpleNamespace(initialize=SimpleNamespace(emodel="L5PC")),
        task_result=SimpleNamespace(id="tr-id"),
    )
    entry = staging.stage_final_entry(provenance, tmp_path, MagicMock())
    written = json.loads((tmp_path / "final.json").read_text())
    assert list(written) == ["L5PC__1"]
    assert entry["validated"] is None
    assert entry["validation_fitness"] == {}


def test_stage_final_entry_missing_seed_raises(tmp_path, monkeypatch):
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps({"L5PC__2": {"emodel": "L5PC", "seed": 2}}), encoding="utf-8")
    monkeypatch.setattr(staging.db_sdk, "fetch_asset_by_label", lambda **_: summary)
    provenance = SimpleNamespace(
        emodel=SimpleNamespace(seed=1),
        config=SimpleNamespace(initialize=SimpleNamespace(emodel="L5PC")),
        task_result=SimpleNamespace(id="tr-id"),
    )
    with pytest.raises(ValueError, match="seed=1"):
        staging.stage_final_entry(provenance, tmp_path, MagicMock())


def synthesized_provenance(task_result=None):
    return SimpleNamespace(
        emodel=SimpleNamespace(
            id="emodel-id",
            seed=7,
            iteration="thalamoreticular",
            score=3.5,
            species=SimpleNamespace(name="Mus musculus"),
            brain_region=SimpleNamespace(name="TH"),
            etypes=[SimpleNamespace(pref_label="dNAD_ltb")],
            mtypes=[SimpleNamespace(pref_label="VPM_TC")],
        ),
        config=SimpleNamespace(initialize=SimpleNamespace(emodel="EM__test__0")),
        task_result=task_result,
    )


def test_stage_final_entry_synthesized_from_emodel_output(tmp_path, monkeypatch):
    output = {
        "parameter": [{"name": "g_pas.all", "value": 4e-5}],
        "fitness": 3.5,
        "score": [{"name": "Step_150.soma.v.AP_amplitude", "value": 0.2}],
        "features": [{"name": "Step_150.soma.v.AP_amplitude", "value": 45.0}],
        "seed": 7,
    }
    monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", lambda **_: output)
    entry = staging.stage_final_entry(synthesized_provenance(), tmp_path, MagicMock())
    written = json.loads((tmp_path / "final.json").read_text())
    # keyed as BluePyEModel stores the scored model, so it is not stored twice
    assert list(written) == ["EM__test__0__thalamoreticular__7"]
    assert entry["parameters"] == {"g_pas.all": 4e-5}
    assert entry["etype"] == "dNAD_ltb"
    assert entry["mtype"] == "VPM_TC"
    assert entry["species"] == "Mus musculus"
    assert entry["brain_region"] == "TH"
    assert entry["iteration"] == "thalamoreticular"
    assert entry["fitness"] == {"Step_150.soma.v.AP_amplitude": 0.2}
    assert entry["features"] == {"Step_150.soma.v.AP_amplitude": 45.0}
    assert entry["validated"] is None
    assert entry["validation_fitness"] == {}


def test_final_key_matches_bluepyemodel():
    assert staging.final_key({"emodel": "L5PC", "seed": 1, "iteration": None}) == "L5PC__1"
    assert staging.final_key({"emodel": "L5PC", "seed": 1, "iteration": "it"}) == "L5PC__it__1"


def test_stage_final_entry_synthesized_requires_a_seed(tmp_path, monkeypatch):
    output = {"parameter": [{"name": "g_pas.all", "value": 4e-5}]}
    monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", lambda **_: output)
    provenance = synthesized_provenance()
    provenance.emodel.seed = None
    with pytest.raises(ValueError, match="has no seed"):
        staging.stage_final_entry(provenance, tmp_path, MagicMock())


def test_stage_final_entry_synthesized_requires_parameters(tmp_path, monkeypatch):
    monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", lambda **_: {"parameter": []})
    with pytest.raises(ValueError, match="no parameters"):
        staging.stage_final_entry(synthesized_provenance(), tmp_path, MagicMock())


def test_stage_final_entry_synthesized_requires_optimisation_output(tmp_path, monkeypatch):
    def raise_empty(**_):
        raise IteratorResultError

    monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", raise_empty)
    provenance = synthesized_provenance()
    provenance.emodel.assets = []
    with pytest.raises(ValueError, match="has no emodel_optimization_output assets"):
        staging.stage_final_entry(provenance, tmp_path, MagicMock())

    output = SimpleNamespace(label=AssetLabel.emodel_optimization_output)
    provenance.emodel.assets = [output, output]
    with pytest.raises(ValueError, match="has 2 emodel_optimization_output assets"):
        staging.stage_final_entry(provenance, tmp_path, MagicMock())


def test_resolve_provenance_without_activity_raises():
    client = MagicMock()
    client.search_entity.return_value.first.return_value = None
    with pytest.raises(ValueError, match="only e-models optimised on the platform"):
        staging.resolve_optimisation_provenance(str(uuid4()), client)


class TestTaskConfigJson:
    @staticmethod
    def raise_empty(**_):
        raise IteratorResultError

    def test_missing_asset_returns_none(self, monkeypatch):
        monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", self.raise_empty)
        task_config = SimpleNamespace(id="config-id", assets=[])
        assert staging._task_config_json(task_config, MagicMock()) is None

    def test_duplicate_assets_raise(self, monkeypatch):
        monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", self.raise_empty)
        asset = SimpleNamespace(label=staging.AssetLabel.task_config)
        task_config = SimpleNamespace(id="config-id", assets=[asset, asset])
        with pytest.raises(IteratorResultError):
            staging._task_config_json(task_config, MagicMock())


# A scanned (list-valued) field cannot be deserialized as a single optimisation config.
UNBUILDABLE_CONFIG = {"type": "EModelOptimizationSingleConfig", "initialize": {"seed": [1, 2]}}


def single_task_config_client():
    """A client whose optimisation activity used exactly one TaskConfig."""
    task_config_id = uuid4()
    activity = SimpleNamespace(
        id="activity-id",
        used=[SimpleNamespace(id=task_config_id, type=staging.EntityType.task_config)],
        generated=[],
    )
    client = MagicMock()
    client.search_entity.return_value.first.return_value = activity
    client.get_entity.return_value = SimpleNamespace(id=task_config_id)
    return client


def test_resolve_provenance_unrebuildable_campaign_config_raises(monkeypatch):
    monkeypatch.setattr(staging, "_task_config_json", lambda *_: None)
    monkeypatch.setattr(staging, "_campaign_config_json", lambda *_: UNBUILDABLE_CONFIG)
    with pytest.raises(ValueError, match="cannot be rebuilt as a single optimisation config"):
        staging.resolve_optimisation_provenance(str(uuid4()), single_task_config_client())


def test_resolve_provenance_invalid_own_config_raises_validation_error(monkeypatch):
    """A TaskConfig's own invalid config is reported as is, not as a campaign problem."""
    campaign_config_json = Mock()
    monkeypatch.setattr(staging, "_task_config_json", lambda *_: UNBUILDABLE_CONFIG)
    monkeypatch.setattr(staging, "_campaign_config_json", campaign_config_json)
    with pytest.raises(ValidationError):
        staging.resolve_optimisation_provenance(str(uuid4()), single_task_config_client())
    campaign_config_json.assert_not_called()


class TestCampaignConfigJson:
    @staticmethod
    def task_config(**kwargs):
        defaults = {
            "id": "config-id",
            "meta": {"scan_parameters": {}},
            "task_config_generator_id": "campaign-id",
        }
        return SimpleNamespace(**(defaults | kwargs))

    def test_rebuilds_single_config_from_scan_form(self, monkeypatch):
        scan = {
            "type": "GridScanGenerationTask",
            "form": {"type": "EModelOptimizationScanConfig", "initialize": {"emodel": "L5PC"}},
        }
        monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", lambda **_: scan)
        client = MagicMock()
        client.get_entity.return_value = SimpleNamespace(id="campaign-id", assets=[])
        result = staging._campaign_config_json(self.task_config(), client)
        assert result["type"] == "EModelOptimizationSingleConfig"
        assert result["initialize"] == {"emodel": "L5PC"}

    def test_bare_scan_config_without_form(self, monkeypatch):
        scan = {"type": "EModelOptimizationScanConfig", "initialize": {"emodel": "L5PC"}}
        monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", lambda **_: scan)
        client = MagicMock()
        client.get_entity.return_value = SimpleNamespace(id="campaign-id", assets=[])
        result = staging._campaign_config_json(self.task_config(), client)
        assert result["type"] == "EModelOptimizationSingleConfig"

    def test_scan_parameters_raise(self):
        task_config = self.task_config(meta={"scan_parameters": {"seed": [1, 2]}})
        with pytest.raises(ValueError, match="cannot be reconstructed"):
            staging._campaign_config_json(task_config, MagicMock())

    def test_missing_campaign_raises(self):
        task_config = self.task_config(task_config_generator_id=None)
        with pytest.raises(ValueError, match="no task_config asset and no campaign"):
            staging._campaign_config_json(task_config, MagicMock())

    def test_missing_campaign_asset_raises(self, monkeypatch):
        def raise_empty(**_):
            raise IteratorResultError

        monkeypatch.setattr(staging.db_sdk, "select_json_asset_content", raise_empty)
        client = MagicMock()
        client.get_entity.return_value = SimpleNamespace(id="campaign-id", assets=[])
        with pytest.raises(ValueError, match="no task_config asset either"):
            staging._campaign_config_json(self.task_config(), client)


class TestSummariseModel:
    @staticmethod
    def model():
        return SimpleNamespace(
            scores={"IDrest_150.soma.v.Spikecount": 1.0, "IDrest_150.soma.v.AP_amplitude": 2.0},
            scores_validation={"IDrest_250.soma.v.Spikecount": 6.0},
            features={"IDrest_250.soma.v.Spikecount": 12.0},
        )

    @staticmethod
    def settings(**kwargs):
        defaults = {
            "validation_protocols": ["IDrest_250"],
            "validation_protocols_only": False,
            "validation_function": "max_score",
            "validation_threshold": 5.0,
        }
        return validation_scoring.ResolvedValidationSettings(**(defaults | kwargs))

    def test_max_score(self):
        summary = validation_scoring.summarise_model(self.model(), self.settings())
        assert summary["passed"] is False
        assert summary["score"] == pytest.approx(6.0)
        assert summary["protocols"]["IDrest_150"] | {"features": None} == {
            "validation": False,
            "features": None,
            "score": 2.0,
            "passed": True,
        }
        protocol = summary["protocols"]["IDrest_250"]
        assert protocol["validation"] is True
        assert protocol["passed"] is False
        assert protocol["features"]["IDrest_250.soma.v.Spikecount"]["model_value"] == pytest.approx(
            12.0
        )

    def test_mean_score(self):
        summary = validation_scoring.summarise_model(
            self.model(), self.settings(validation_function="mean_score")
        )
        assert summary["score"] == pytest.approx(3.0)
        assert summary["passed"] is True

    def test_validation_protocols_only(self):
        summary = validation_scoring.summarise_model(
            self.model(),
            self.settings(validation_function="mean_score", validation_protocols_only=True),
        )
        assert summary["score"] == pytest.approx(6.0)


def test_aggregate_rejects_unknown_function():
    with pytest.raises(ValueError, match="Unknown validation function"):
        validation_scoring.aggregate([1.0], "median")


def test_morphology_cannot_be_overridden():
    with pytest.raises(ValidationError, match="morphology"):
        make_config(morphology={"type": "OtherMorphology", "cell_morphology": {"id_str": "m"}})


def test_targets_are_required():
    with pytest.raises(ValidationError, match="target_efeatures"):
        EModelValidationSingleConfig(info=INFO, emodel={"emodel": {"id_str": "emodel-id"}})


def test_uses_optimisation_targets():
    assert staging.uses_optimisation_targets(make_config(), optimisation_config())
    assert not staging.uses_optimisation_targets(
        make_config(targets="fresh-extraction-id"), optimisation_config()
    )


RUN_TIME = datetime(2026, 12, 2, 14, 35, 12, tzinfo=UTC)
STAMP = " (02Dec2026_1435UTC)"


def test_run_suffix_is_the_utc_date_and_time():
    assert registration.run_suffix(RUN_TIME) == STAMP
    # 15:35 in UTC+1 is 14:35 UTC
    assert (
        registration.run_suffix(datetime(2026, 12, 2, 15, 35, tzinfo=timezone(timedelta(hours=1))))
        == STAMP
    )
    # a naive time is taken to be UTC
    naive = datetime(2026, 1, 9, 8, 5)  # ruff: ignore[call-datetime-without-tzinfo]
    assert registration.run_suffix(naive) == " (09Jan2026_0805UTC)"
    assert registration.run_suffix(RUN_TIME, "a1b2c3d4") == " (02Dec2026_1435UTC, a1b2c3d4)"


SUMMARY = {
    "passed": False,
    "score": 6.0,
    "settings": {},
    "protocols": {
        "IDrest_150": {
            "validation": False,
            "passed": True,
            "features": {"f_skip": {"score": 0.1}},
        },
        "IDrest_250": {
            "validation": True,
            "passed": False,
            "features": {"f_val": {"score": 6.0}},
        },
    },
}
TASK2_NAMES = ["E-feature score validation", "E-feature validation: IDrest_250"]
RUN_NAMES = [f"{name}{STAMP}" for name in TASK2_NAMES]
ACTIVITY_ID = str(uuid4())


def make_emodel():
    return SimpleNamespace(id="emodel-id", name="L5PC")


def validation_client(existing=(), *, public=False):
    """A client whose EModel already has ValidationResults named ``existing``."""
    client = MagicMock()
    client.get_entity.return_value = SimpleNamespace(authorized_public=public, start_time=RUN_TIME)
    client.register_entity.return_value = SimpleNamespace(id="tr-id")

    def search_entity(*, entity_type, query):
        del entity_type
        name = query["name"]
        matches = [SimpleNamespace(id=f"old {name}")] if name in existing else []
        return SimpleNamespace(all=Mock(return_value=matches))

    client.search_entity.side_effect = search_entity
    return client


@dataclass
class Registration:
    outputs: Any
    registered: list
    activity_update: Mock


def run_registration(
    tmp_path, monkeypatch, client, *, config=None, register=None, activity_update=None
):
    """register_output_entities on SUMMARY, with a fake entitysdk register helper."""
    registered = []

    def fake_register(**kwargs):
        registered.append(kwargs)
        return SimpleNamespace(id=f"new {kwargs['name']}")

    activity_update = activity_update or Mock()
    monkeypatch.setattr(validation_scoring, "register_validation_result", register or fake_register)
    monkeypatch.setattr(
        registration.db_sdk, "update_execution_activity_with_generated", activity_update
    )
    figures = tmp_path / "figures"
    figures.mkdir(exist_ok=True)
    (figures / "traces.pdf").write_bytes(b"%PDF")
    (figures / "ignored.txt").write_text("x")
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=make_emodel(), config=optimisation_config())
    )
    outputs = registration.register_output_entities(
        config or make_config(),
        tmp_path,
        client,
        staged=staged,
        summary=SUMMARY,
        figures_dir=figures,
        execution_activity_id=ACTIVITY_ID,
    )
    return Registration(outputs, registered, activity_update)


def test_a_run_registers_new_results_named_with_its_date_and_time(tmp_path, monkeypatch):
    client = validation_client()

    run = run_registration(tmp_path, monkeypatch, client)

    assert [r["name"] for r in run.registered] == RUN_NAMES
    assert [r["passed"] for r in run.registered] == [False, False]
    assert run.registered[0]["figure_files"] == [tmp_path / "figures" / "traces.pdf"]
    assert run.registered[1]["figure_files"] is None
    assert (
        client.register_entity.call_args.args[0].name == f"EModel Validation Result — L5PC{STAMP}"
    )
    assert run.outputs.generated_ids == [*(f"new {name}" for name in RUN_NAMES), "tr-id"]
    assert run.activity_update.call_args.kwargs["generated_ids"] == run.outputs.generated_ids


def test_earlier_results_and_the_emodel_are_left_alone(tmp_path, monkeypatch):
    """Task 2's results keep their verdict; the run adds its own and changes no asset."""
    client = validation_client(existing=TASK2_NAMES)

    run = run_registration(tmp_path, monkeypatch, client)

    assert [r["name"] for r in run.registered] == RUN_NAMES
    client.update_entity.assert_not_called()
    client.update_asset_file.assert_not_called()
    client.delete_asset.assert_not_called()
    # only the TaskResult gets files: its summary and the one figure
    uploads = client.upload_file.call_args_list
    assert [c.kwargs["entity_id"] for c in uploads] == ["tr-id", "tr-id"]


@pytest.mark.parametrize("public", [False, True])
def test_results_follow_the_activity_visibility(tmp_path, monkeypatch, public):
    client = validation_client(public=public)

    run = run_registration(tmp_path, monkeypatch, client)

    assert all(r["authorized_public"] is public for r in run.registered)
    assert client.register_entity.call_args.args[0].authorized_public is public


def test_names_do_not_depend_on_the_settings(tmp_path, monkeypatch):
    """The run's settings are in each result's details, not in its name."""
    config = make_config(targets="fresh-extraction-id", settings={"validation_threshold": 3.0})

    run = run_registration(tmp_path, monkeypatch, validation_client(), config=config)

    assert [r["name"] for r in run.registered] == RUN_NAMES


def test_details_say_where_the_result_comes_from(tmp_path, monkeypatch):
    run = run_registration(tmp_path, monkeypatch, validation_client())

    overall, protocol = (json.loads(r["details_text"]) for r in run.registered)
    expected_run = {
        "date": "2026-12-02T14:35:12+00:00",
        "execution_activity_id": ACTIVITY_ID,
        "task_config_id": None,
        "campaign_id": None,
        "campaign_name": None,
        "target_efeatures_task_result_id": OPTIMISATION_TARGETS,
    }
    assert overall["run"] == protocol["run"] == expected_run
    assert overall["passed"] is False
    assert protocol["protocol"] == "IDrest_250"
    summary = json.loads((tmp_path / registration.SUMMARY_FILENAME).read_text())
    assert summary["run"] == expected_run


def test_details_name_the_task_config_and_campaign(tmp_path, monkeypatch):
    campaign_id, single_id = uuid4(), uuid4()
    config = make_config()
    config.set_single_entity(
        TaskConfig(
            id=single_id,
            name="E-model validation 0",
            description="",
            meta={},
            task_config_type=TaskConfigType.optimized_emodel_analysis_validation__config,
            task_config_generator_id=campaign_id,
        )
    )
    client = validation_client()
    campaign = SimpleNamespace(id=campaign_id, name="My validation")
    activity = SimpleNamespace(authorized_public=False, start_time=RUN_TIME)
    client.get_entity.side_effect = lambda *, entity_type, **_: (
        campaign if entity_type is TaskConfig else activity
    )

    run = run_registration(tmp_path, monkeypatch, client, config=config)

    details = json.loads(run.registered[0]["details_text"])["run"]
    assert details["task_config_id"] == str(single_id)
    assert details["campaign_id"] == str(campaign_id)
    assert details["campaign_name"] == "My validation"


def test_a_name_taken_in_the_same_minute_gets_the_run_id(tmp_path, monkeypatch):
    """Another run's results of the same minute (e.g. another scan coordinate) are kept."""
    client = validation_client(existing=RUN_NAMES)

    run = run_registration(tmp_path, monkeypatch, client)

    with_id = f" (02Dec2026_1435UTC, {ACTIVITY_ID[:8]})"
    assert [r["name"] for r in run.registered] == [f"{n}{with_id}" for n in TASK2_NAMES]


RANDOM_ID = UUID("deadbeef-0000-4000-8000-000000000000")


def test_a_retried_activity_names_its_results_with_a_random_id(tmp_path, monkeypatch):
    """A retry has the same start time and activity ID, so both names may be taken."""
    with_id = f" (02Dec2026_1435UTC, {ACTIVITY_ID[:8]})"
    client = validation_client(existing=[*RUN_NAMES, *(f"{n}{with_id}" for n in TASK2_NAMES)])
    monkeypatch.setattr(registration, "uuid4", lambda: RANDOM_ID)

    run = run_registration(tmp_path, monkeypatch, client)

    assert [r["name"] for r in run.registered] == [
        f"{n} (02Dec2026_1435UTC, deadbeef)" for n in TASK2_NAMES
    ]


def test_a_name_taken_three_times_stops_the_run(tmp_path, monkeypatch):
    stamps = [f" (02Dec2026_1435UTC, {run_id})" for run_id in (ACTIVITY_ID[:8], "deadbeef")]
    client = validation_client(
        existing=[*RUN_NAMES, *(f"{n}{stamp}" for n in TASK2_NAMES for stamp in stamps)]
    )
    monkeypatch.setattr(registration, "uuid4", lambda: RANDOM_ID)

    with pytest.raises(ValueError, match="already exist"):
        run_registration(tmp_path, monkeypatch, client)
    client.register_entity.assert_not_called()


def test_without_an_activity_the_names_use_the_current_time(tmp_path, monkeypatch):
    monkeypatch.setattr(
        validation_scoring,
        "register_validation_result",
        lambda **kw: SimpleNamespace(id=kw["name"]),
    )
    client = validation_client()
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=make_emodel(), config=optimisation_config())
    )

    outputs = registration.register_output_entities(
        make_config(), tmp_path, client, staged=staged, summary=SUMMARY, figures_dir=tmp_path
    )

    client.get_entity.assert_not_called()
    assert outputs.generated_ids[0].startswith("E-feature score validation (")
    assert outputs.generated_ids[0].endswith("UTC)")


def test_a_failed_result_write_leaves_no_task_result(tmp_path, monkeypatch):
    """The activity records the results written before the failure; no TaskResult."""
    calls = []

    def register(**kwargs):
        if calls:
            msg = "second write failed"
            raise RuntimeError(msg)
        calls.append(kwargs["name"])
        return SimpleNamespace(id=f"new {kwargs['name']}")

    client = validation_client()
    activity_update = Mock()

    with pytest.raises(RuntimeError, match="second write failed"):
        run_registration(
            tmp_path, monkeypatch, client, register=register, activity_update=activity_update
        )
    client.register_entity.assert_not_called()
    assert activity_update.call_args.kwargs["generated_ids"] == [f"new {RUN_NAMES[0]}"]


def test_a_result_registered_meanwhile_stops_the_run(tmp_path, monkeypatch):
    """entitysdk skips a name that appeared since the names were chosen: fail, do not reuse."""
    client = validation_client()

    with pytest.raises(RuntimeError, match="registered by another run"):
        run_registration(tmp_path, monkeypatch, client, register=lambda **_: None)
    client.register_entity.assert_not_called()


def write_typed_features(path, protocol_type, pre_protocols=()):
    protocols = [{"name": "IDrest_150", "protocol_type": protocol_type}]
    efeatures = [{"protocol_name": name} for name in ("IDrest_150", *pre_protocols)]
    path.write_text(json.dumps({"efeatures": efeatures, "protocols": protocols}), encoding="utf-8")


class TestCheckThresholdSearchTargets:
    def test_absolute_protocols_need_nothing(self, tmp_path):
        features = tmp_path / "f.json"
        write_typed_features(features, "Protocol")
        staging.check_threshold_search_targets(features)

    def test_threshold_based_with_targets(self, tmp_path):
        features = tmp_path / "f.json"
        write_typed_features(
            features,
            "ThresholdBasedProtocol",
            ("RMPProtocol", "RinProtocol", "SearchHoldingCurrent"),
        )
        staging.check_threshold_search_targets(features)

    def test_threshold_based_missing_targets(self, tmp_path):
        features = tmp_path / "f.json"
        write_typed_features(features, "ThresholdBasedProtocol", ("RMPProtocol",))
        with pytest.raises(ValueError, match=r"RinProtocol', 'SearchHoldingCurrent"):
            staging.check_threshold_search_targets(features)

    def test_no_holding_does_not_need_holding_search(self, tmp_path):
        features = tmp_path / "f.json"
        write_typed_features(
            features, "ThresholdBasedNoHoldingProtocol", ("RMPProtocol", "RinProtocol")
        )
        staging.check_threshold_search_targets(features)


def test_validation_protocols_cannot_be_set():
    with pytest.raises(ValidationError, match="validation_protocols"):
        make_config(settings={"validation_protocols": ["IDrest_250"]})
