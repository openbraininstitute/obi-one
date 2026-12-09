import base64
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

    def test_validation_only_without_protocols_raises(self, tmp_path):
        features = tmp_path / "f.json"
        write_features(features, ["IDrest_150"])
        config = make_config(settings={"validation_protocols_only": True})
        with pytest.raises(ValueError, match="no validation protocols"):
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


USER, COLLEAGUE, PROJECT = uuid4(), uuid4(), uuid4()
RUN_TIME = datetime(2026, 12, 2, 14, 35, 12, tzinfo=UTC)
COPY = " (02Dec2026_1435UTC)"


def test_result_name_suffix():
    # the optimisation's own targets and default settings: Task 2's names
    assert not registration.result_name_suffix(make_config(), uses_optimisation_targets=True)
    config = make_config(
        targets="1234567890",
        settings={
            "validation_protocols_only": True,
            "validation_function": "mean_score",
            "validation_threshold": 3.0,
        },
    )
    assert registration.result_name_suffix(config, uses_optimisation_targets=False) == (
        " (extraction 12345678, validation protocols only, mean_score, threshold 3)"
    )


def test_copy_suffix_is_the_utc_date_and_time():
    assert registration.copy_suffix(RUN_TIME) == COPY
    # 15:35 in UTC+1 is 14:35 UTC
    assert (
        registration.copy_suffix(datetime(2026, 12, 2, 15, 35, tzinfo=timezone(timedelta(hours=1))))
        == COPY
    )
    # a naive time is taken to be UTC
    naive = datetime(2026, 1, 9, 8, 5)  # ruff: ignore[call-datetime-without-tzinfo]
    assert registration.copy_suffix(naive) == " (09Jan2026_0805UTC)"
    assert registration.copy_suffix(RUN_TIME, "a1b2c3d4") == " (02Dec2026_1435UTC, a1b2c3d4)"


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
COPY_NAMES = [f"{name}{COPY}" for name in TASK2_NAMES]
ACTIVITY_ID = str(uuid4())


def token_for(sub):
    """An unsigned JWT whose ``sub`` claim is ``sub``."""
    payload = base64.urlsafe_b64encode(json.dumps({"sub": str(sub)}).encode()).rstrip(b"=")
    return f"header.{payload.decode()}.signature"


def owned_entity(entity_id, *, owner=USER, project=PROJECT, public=False):
    return SimpleNamespace(
        id=entity_id,
        authorized_public=public,
        authorized_project_id=project,
        created_by=SimpleNamespace(id=owner),
    )


def validation_client(existing=None):
    """A client for USER in PROJECT; ``existing`` maps result names to their owner kwargs."""
    existing = existing or {}
    client = MagicMock()
    client._token_manager.get_token.return_value = token_for(USER)
    client.project_context = SimpleNamespace(project_id=PROJECT)
    client.get_entity.return_value = SimpleNamespace(authorized_public=False, start_time=RUN_TIME)
    client.register_entity.return_value = SimpleNamespace(id="tr-id")

    def search_entity(*, entity_type, query):
        del entity_type
        name = query["name"]
        matches = [owned_entity(f"old {name}", **existing[name])] if name in existing else []
        return SimpleNamespace(all=Mock(return_value=matches))

    client.search_entity.side_effect = search_entity
    return client


@dataclass
class Registration:
    outputs: Any
    registered: list
    updated: list
    sync: Mock
    activity_update: Mock


def run_registration(tmp_path, monkeypatch, client, *, emodel=None, config=None, sync_error=None):
    """register_output_entities on SUMMARY, with fake entitysdk register/update helpers."""
    registered, updated = [], []

    def fake_register(**kwargs):
        registered.append(kwargs)
        return SimpleNamespace(id=f"new {kwargs['name']}")

    def fake_update(**kwargs):
        updated.append(kwargs)
        return SimpleNamespace(id=kwargs["validation_result_id"])

    sync, activity_update = Mock(side_effect=sync_error), Mock()
    monkeypatch.setattr(validation_scoring, "register_validation_result", fake_register)
    monkeypatch.setattr(validation_scoring, "update_validation_result", fake_update)
    monkeypatch.setattr(registration, "sync_emodel_output_verdict", sync)
    monkeypatch.setattr(
        registration.db_sdk, "update_execution_activity_with_generated", activity_update
    )
    figures = tmp_path / "figures"
    figures.mkdir(exist_ok=True)
    (figures / "traces.pdf").write_bytes(b"%PDF")
    (figures / "ignored.txt").write_text("x")
    emodel = emodel or owned_entity("emodel-id")
    emodel.name = "L5PC"
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=emodel, config=optimisation_config())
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
    return Registration(outputs, registered, updated, sync, activity_update)


def test_own_emodel_registers_task2_names(tmp_path, monkeypatch):
    client = validation_client()

    run = run_registration(tmp_path, monkeypatch, client)

    # the optimisation's own targets and default settings: Task 2's names, no suffix
    assert [r["name"] for r in run.registered] == TASK2_NAMES
    assert run.updated == []
    assert run.registered[0]["figure_files"] == [tmp_path / "figures" / "traces.pdf"]
    assert run.outputs.generated_ids == [*(f"new {name}" for name in TASK2_NAMES), "tr-id"]
    assert run.activity_update.call_args.kwargs["generated_ids"] == run.outputs.generated_ids
    assert client.upload_file.call_count == 2  # TaskResult: summary + one figure
    run.sync.assert_called_once()


def test_own_emodel_updates_task2_results_in_place(tmp_path, monkeypatch):
    """Task 2's results are updated in place, so the EModel carries the latest verdict."""
    client = validation_client(existing={name: {} for name in TASK2_NAMES})

    run = run_registration(tmp_path, monkeypatch, client)

    assert run.registered == []
    assert [u["validation_result_id"] for u in run.updated] == [f"old {n}" for n in TASK2_NAMES]
    assert [u["passed"] for u in run.updated] == [False, False]
    # the overall result's figures are replaced; the per-protocol results have none
    assert run.updated[0]["figure_files"] == [tmp_path / "figures" / "traces.pdf"]
    assert run.updated[1]["figure_files"] is None
    assert run.outputs.generated_ids == [*(f"old {name}" for name in TASK2_NAMES), "tr-id"]
    run.sync.assert_called_once()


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


def test_custom_settings_on_own_emodel_keep_their_own_names(tmp_path, monkeypatch):
    client = validation_client()
    config = make_config(settings={"validation_threshold": 3.0})

    run = run_registration(tmp_path, monkeypatch, client, config=config)

    assert [r["name"] for r in run.registered] == [f"{n} (threshold 3)" for n in TASK2_NAMES]
    # Task 2's results keep their verdict, so the optimisation output does too
    run.sync.assert_not_called()


def test_rejects_ambiguous_results(tmp_path, monkeypatch):
    client = validation_client()
    client.search_entity.side_effect = None
    client.search_entity.return_value.all.return_value = [
        owned_entity("a"),
        owned_entity("b"),
    ]

    with pytest.raises(ValueError, match="cannot choose the one to update"):
        run_registration(tmp_path, monkeypatch, client)
    # nothing was registered, not even the TaskResult
    client.register_entity.assert_not_called()
    client.upload_file.assert_not_called()


@pytest.mark.parametrize(
    "owner",
    [
        pytest.param({"owner": COLLEAGUE}, id="colleague"),
        pytest.param({"public": True}, id="public"),
        pytest.param({"project": uuid4()}, id="other project"),
    ],
)
def test_results_of_others_get_private_copies(tmp_path, monkeypatch, owner):
    """Results the user did not create are left alone: this run registers dated copies."""
    client = validation_client(existing=dict.fromkeys(TASK2_NAMES, owner))

    run = run_registration(tmp_path, monkeypatch, client)

    assert run.updated == []
    assert [r["name"] for r in run.registered] == COPY_NAMES
    assert all(r["authorized_public"] is False for r in run.registered)
    assert client.register_entity.call_args.args[0].name == f"EModel Validation Result — L5PC{COPY}"
    run.sync.assert_not_called()


def test_one_result_of_another_user_sends_the_whole_run_to_copies(tmp_path, monkeypatch):
    client = validation_client(existing={TASK2_NAMES[0]: {}, TASK2_NAMES[1]: {"owner": COLLEAGUE}})

    run = run_registration(tmp_path, monkeypatch, client)

    assert run.updated == []
    assert [r["name"] for r in run.registered] == COPY_NAMES


@pytest.mark.parametrize(
    "emodel",
    [
        pytest.param(owned_entity("emodel-id", public=True), id="public"),
        pytest.param(owned_entity("emodel-id", owner=COLLEAGUE), id="colleague"),
    ],
)
def test_emodel_of_others_gets_private_copies(tmp_path, monkeypatch, emodel):
    """Even without results to protect, a run on another's EModel never takes Task 2's names."""
    client = validation_client()
    client.get_entity.return_value = SimpleNamespace(authorized_public=True, start_time=RUN_TIME)

    run = run_registration(tmp_path, monkeypatch, client, emodel=emodel)

    assert [r["name"] for r in run.registered] == COPY_NAMES
    assert all(r["authorized_public"] is False for r in run.registered)
    assert client.register_entity.call_args.args[0].authorized_public is False
    run.sync.assert_not_called()


@pytest.mark.parametrize("owner", [{}, {"owner": COLLEAGUE}], ids=["own", "colleague"])
def test_a_copy_name_taken_in_the_same_minute_gets_the_run_id(tmp_path, monkeypatch, owner):
    """Copies are never updated: another run's copies of the same minute are kept."""
    client = validation_client(existing=dict.fromkeys(COPY_NAMES, owner))
    emodel = owned_entity("emodel-id", public=True)

    run = run_registration(tmp_path, monkeypatch, client, emodel=emodel)

    assert run.updated == []
    with_id = f" (02Dec2026_1435UTC, {ACTIVITY_ID[:8]})"
    assert [r["name"] for r in run.registered] == [f"{n}{with_id}" for n in TASK2_NAMES]


RANDOM_ID = UUID("deadbeef-0000-4000-8000-000000000000")


def test_a_retried_activity_names_its_copies_with_a_random_id(tmp_path, monkeypatch):
    """A retry has the same start time and activity ID, so both names may be taken."""
    with_id = f" (02Dec2026_1435UTC, {ACTIVITY_ID[:8]})"
    taken = [*COPY_NAMES, *(f"{n}{with_id}" for n in TASK2_NAMES)]
    client = validation_client(existing={name: {} for name in taken})
    monkeypatch.setattr(registration, "uuid4", lambda: RANDOM_ID)

    run = run_registration(
        tmp_path, monkeypatch, client, emodel=owned_entity("emodel-id", public=True)
    )

    assert [r["name"] for r in run.registered] == [
        f"{n} (02Dec2026_1435UTC, deadbeef)" for n in TASK2_NAMES
    ]


def test_a_copy_name_taken_three_times_stops_the_run(tmp_path, monkeypatch):
    stamps = [f" (02Dec2026_1435UTC, {run_id})" for run_id in (ACTIVITY_ID[:8], "deadbeef")]
    taken = [*COPY_NAMES, *(f"{n}{stamp}" for n in TASK2_NAMES for stamp in stamps)]
    client = validation_client(existing={name: {} for name in taken})
    monkeypatch.setattr(registration, "uuid4", lambda: RANDOM_ID)
    emodel = owned_entity("emodel-id", public=True)

    with pytest.raises(ValueError, match="already exist"):
        run_registration(tmp_path, monkeypatch, client, emodel=emodel)
    client.register_entity.assert_not_called()


def test_without_an_activity_the_copies_use_the_current_time(tmp_path, monkeypatch):
    monkeypatch.setattr(
        validation_scoring,
        "register_validation_result",
        lambda **kw: SimpleNamespace(id=kw["name"]),
    )
    client = validation_client()
    staged = SimpleNamespace(
        provenance=SimpleNamespace(
            emodel=owned_entity("emodel-id", public=True), config=optimisation_config()
        )
    )
    staged.provenance.emodel.name = "L5PC"

    outputs = registration.register_output_entities(
        make_config(), tmp_path, client, staged=staged, summary=SUMMARY, figures_dir=tmp_path
    )

    client.get_entity.assert_not_called()
    assert outputs.generated_ids[0].startswith("E-feature score validation (")
    assert outputs.generated_ids[0].endswith("UTC)")


def test_a_failed_verdict_sync_fails_the_run_after_recording_the_results(tmp_path, monkeypatch):
    client = validation_client()
    activity_update = Mock()
    monkeypatch.setattr(
        registration.db_sdk, "update_execution_activity_with_generated", activity_update
    )
    monkeypatch.setattr(
        registration, "sync_emodel_output_verdict", Mock(side_effect=RuntimeError("boom"))
    )
    monkeypatch.setattr(
        validation_scoring,
        "register_validation_result",
        lambda **kw: SimpleNamespace(id=f"new {kw['name']}"),
    )
    emodel = owned_entity("emodel-id")
    emodel.name = "L5PC"
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=emodel, config=optimisation_config())
    )

    with pytest.raises(RuntimeError, match="boom"):
        registration.register_output_entities(
            make_config(),
            tmp_path,
            client,
            staged=staged,
            summary=SUMMARY,
            figures_dir=tmp_path,
            execution_activity_id=ACTIVITY_ID,
        )
    assert activity_update.call_args.kwargs["generated_ids"] == [
        *(f"new {name}" for name in TASK2_NAMES),
        "tr-id",
    ]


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
    monkeypatch.setattr(validation_scoring, "register_validation_result", register)
    monkeypatch.setattr(
        registration.db_sdk, "update_execution_activity_with_generated", activity_update
    )
    emodel = owned_entity("emodel-id")
    emodel.name = "L5PC"
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=emodel, config=optimisation_config())
    )

    with pytest.raises(RuntimeError, match="second write failed"):
        registration.register_output_entities(
            make_config(),
            tmp_path,
            client,
            staged=staged,
            summary=SUMMARY,
            figures_dir=tmp_path,
            execution_activity_id=ACTIVITY_ID,
        )
    client.register_entity.assert_not_called()
    assert activity_update.call_args.kwargs["generated_ids"] == [f"new {TASK2_NAMES[0]}"]


def test_refreshes_the_optimisation_output(tmp_path, monkeypatch):
    """On the user's own EModel the optimisation output verdict follows the new summary."""
    monkeypatch.setattr(
        validation_scoring, "register_validation_result", lambda **_: SimpleNamespace(id="vr")
    )
    monkeypatch.setattr(registration.db_sdk, "update_execution_activity_with_generated", Mock())
    client = validation_client()
    asset = SimpleNamespace(id="asset-1", path="emodel_optimization_output.json")
    client.select_assets.return_value = SimpleNamespace(one=Mock(return_value=asset))
    client.download_content.return_value = json.dumps(
        {"passedValidation": None, "scoreValidation": [], "parameter": []}
    ).encode()
    emodel = owned_entity("emodel-id")
    emodel.name, emodel.type, emodel.assets = "L5PC", "emodel", [asset]
    staged = SimpleNamespace(
        provenance=SimpleNamespace(emodel=emodel, config=optimisation_config())
    )

    registration.register_output_entities(
        make_config(),
        tmp_path,
        client,
        staged=staged,
        summary=SUMMARY,
        figures_dir=tmp_path / "no-figures",
        execution_activity_id=ACTIVITY_ID,
    )

    assert client.update_asset_file.call_args.kwargs["asset_id"] == "asset-1"
    updated = json.loads((tmp_path / "emodel_optimization_output.json").read_text())
    assert updated["passedValidation"] is False
    assert updated["scoreValidation"] == [{"name": "f_val", "value": 6.0, "unitCode": ""}]


def test_sync_emodel_output_verdict_missing_asset_changes_nothing(tmp_path, caplog):
    client = MagicMock()
    client.select_assets.return_value.one.side_effect = IteratorResultError
    emodel = SimpleNamespace(id="emodel-id", type="emodel", assets=[])
    registration.sync_emodel_output_verdict(
        client, emodel, {"passed": True, "protocols": {}}, tmp_path
    )
    client.update_asset_file.assert_not_called()
    assert "Could not read the optimisation output" in caplog.text


def test_sync_emodel_output_verdict_failed_replacement_raises(tmp_path, monkeypatch):
    client = MagicMock()
    client.download_content.return_value = json.dumps({"passedValidation": True})
    client.update_asset_file.side_effect = RuntimeError("upload failed")
    asset = SimpleNamespace(id="asset-id", path="emodel_optimization_output.json")
    monkeypatch.setattr(registration.db_sdk, "get_entity_asset_by_label", lambda **_: asset)
    emodel = SimpleNamespace(id="emodel-id")

    with pytest.raises(RuntimeError, match="the asset may be gone") as error:
        registration.sync_emodel_output_verdict(
            client, emodel, {"passed": False, "protocols": {}}, tmp_path
        )
    assert str(tmp_path / "emodel_optimization_output.json") in str(error.value)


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
