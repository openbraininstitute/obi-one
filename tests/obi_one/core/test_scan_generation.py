import json
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from obi_one.core.deserializable_types import TYPE_MAP, load_class
from obi_one.core.deserialize import deserialize_obi_object_from_json_file
from obi_one.core.exception import ConfigValidationError, OBIONEError
from obi_one.core.path import NamedPath
from obi_one.core.scan_generation import (
    SCAN_GENERATION_TASKS,
    CoupledScanGenerationTask,
    GridScanGenerationTask,
    ScanGenerationTask,
)
from obi_one.core.serialization_constants import SCAN_CONFIG_FILENAME
from obi_one.core.single import SingleConfigMixin, SingleCoordinateScanParams
from obi_one.scientific.tasks.folder_compression.config import (
    FolderCompressionScanConfig,
    FolderCompressionSingleConfig,
)
from obi_one.types import ScanType


def make_config(**init_kwargs):
    """Helper to create a FolderCompressionScanConfig."""
    defaults = {
        "folder_path": NamedPath(name="test", path="/data/test"),
    }
    defaults.update(init_kwargs)
    return FolderCompressionScanConfig(
        initialize=FolderCompressionScanConfig.Initialize(**defaults)
    )


def make_grid_scan(config, output_root=None):
    return GridScanGenerationTask(
        form=config,
        output_root=output_root or Path(),
    )


def make_coupled_scan(config, output_root=None):
    return CoupledScanGenerationTask(
        form=config,
        output_root=output_root or Path(),
    )


class TestScanGenerationTaskCreation:
    def test_create_grid_scan(self):
        config = make_config()
        scan = make_grid_scan(config)
        assert scan.form is not None

    def test_create_coupled_scan(self):
        config = make_config()
        scan = make_coupled_scan(config)
        assert scan.form is not None

    def test_default_output_root(self):
        scan = make_grid_scan(make_config())
        assert scan.output_root == Path()

    def test_default_coordinate_directory_option(self):
        scan = make_grid_scan(make_config())
        assert scan.coordinate_directory_option == "NAME_EQUALS_VALUE"


class TestSingleConfigsProperty:
    def test_raises_when_not_generated(self):
        scan = make_grid_scan(make_config())
        with pytest.raises(OBIONEError, match="No single_configs"):
            _ = scan.single_configs


class TestMultipleValueParameters:
    def test_no_multi_value_params(self):
        config = make_config()
        scan = make_grid_scan(config)
        params = scan.multiple_value_parameters()
        assert len(params) == 0

    def test_single_list_param(self):
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config)
        params = scan.multiple_value_parameters()
        assert len(params) == 1
        assert params[0].values == ["gz", "bz2"]

    def test_multiple_list_params(self):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2"],
        )
        scan = make_grid_scan(config)
        params = scan.multiple_value_parameters()
        assert len(params) == 2

    def test_multiple_value_parameters_dictionary(self):
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config)
        d = scan.multiple_value_parameters_dictionary
        assert len(d) == 1
        values = next(iter(d.values()))
        assert values == ["gz", "bz2"]


class TestGridScanCoordinateParameters:
    def test_no_multi_values_single_coordinate(self):
        config = make_config()
        scan = make_grid_scan(config)
        coords = scan.coordinate_parameters()
        assert len(coords) == 1
        assert isinstance(coords[0], SingleCoordinateScanParams)

    def test_single_dimension(self):
        config = make_config(file_format=["gz", "bz2", "xz"])
        scan = make_grid_scan(config)
        coords = scan.coordinate_parameters()
        assert len(coords) == 3

    def test_two_dimensions_cartesian_product(self):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2", "out3"],
        )
        scan = make_grid_scan(config)
        coords = scan.coordinate_parameters()
        assert len(coords) == 6  # 2 * 3

    def test_coordinate_values_correct(self):
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config)
        coords = scan.coordinate_parameters()
        values = [cp.scan_params[0].value for cp in coords]
        assert "gz" in values
        assert "bz2" in values


class TestCoupledScanCoordinateParameters:
    def test_no_multi_values_single_coordinate(self):
        config = make_config()
        scan = make_coupled_scan(config)
        coords = scan.coordinate_parameters()
        assert len(coords) == 1

    def test_equal_length_params(self):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2"],
        )
        scan = make_coupled_scan(config)
        coords = scan.coordinate_parameters()
        assert len(coords) == 2  # Coupled, not Cartesian

    @pytest.mark.parametrize("method", ["coordinate_parameters", "coordinate_count"])
    def test_unequal_length_params_name_each_param_with_its_length(self, method):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2", "out3"],
        )
        scan = make_coupled_scan(config)
        with pytest.raises(ConfigValidationError, match="different lengths") as exc_info:
            getattr(scan, method)()
        message = str(exc_info.value)
        assert "initialize.file_format (2)" in message
        assert "initialize.file_name (3)" in message

    def test_unequal_length_params_are_refused_before_anything_is_written(self, tmp_path):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2", "out3"],
        )
        output_root = tmp_path / "scan"
        with pytest.raises(ConfigValidationError):
            make_coupled_scan(config, output_root=output_root).execute()
        assert not output_root.exists()

    def test_values_paired_by_position(self):
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2"],
        )
        coords = make_coupled_scan(config).coordinate_parameters()
        assert [{p.location_str: p.value for p in coord.scan_params} for coord in coords] == [
            {"initialize.file_format": "gz", "initialize.file_name": "out1"},
            {"initialize.file_format": "bz2", "initialize.file_name": "out2"},
        ]


class TestCoordinateCount:
    @pytest.mark.parametrize(
        ("scan_type", "init_kwargs", "expected"),
        [
            (ScanType.grid, {}, 1),
            (ScanType.grid, {"file_format": ["gz", "bz2", "xz"]}, 3),
            (ScanType.grid, {"file_format": ["gz", "bz2"], "file_name": ["a", "b", "c"]}, 6),
            (ScanType.coupled, {}, 1),
            (ScanType.coupled, {"file_format": ["gz", "bz2", "xz"]}, 3),
            (ScanType.coupled, {"file_format": ["gz", "bz2"], "file_name": ["a", "b"]}, 2),
        ],
    )
    def test_counts_the_coordinates_the_scan_generates(self, scan_type, init_kwargs, expected):
        scan = SCAN_GENERATION_TASKS[scan_type](form=make_config(**init_kwargs))
        assert scan.coordinate_count() == expected
        assert len(scan.coordinate_parameters()) == expected


def _single_config_classes():
    """Every registered single config class whose optional extra is installed here."""
    classes = []
    for type_name in TYPE_MAP:
        try:
            cls = load_class(type_name)
        except ImportError:
            continue
        if (
            isinstance(cls, type)
            and issubclass(cls, SingleConfigMixin)
            and issubclass(cls, BaseModel)
        ):
            classes.append(cls)
    return classes


class TestScanTypeInTheConfig:
    @pytest.mark.parametrize(
        ("scan_type", "task"),
        [
            (None, GridScanGenerationTask),
            (ScanType.grid, GridScanGenerationTask),
            (ScanType.coupled, CoupledScanGenerationTask),
        ],
    )
    def test_from_config_picks_the_task_of_the_scan_type(self, scan_type, task):
        config = make_config(file_format=["gz", "bz2"])
        config.scan_type = scan_type

        assert type(ScanGenerationTask.from_config(config)) is task

    @pytest.mark.parametrize("task", [GridScanGenerationTask, CoupledScanGenerationTask])
    def test_an_unset_scan_type_takes_the_task_s_on_a_copy(self, task):
        config = make_config(file_format=["gz", "bz2"])

        scan = task(form=config)

        assert scan.form.scan_type == task.scan_type
        assert config.scan_type is None

    @pytest.mark.parametrize(
        ("task", "scan_type"),
        [(CoupledScanGenerationTask, ScanType.grid), (GridScanGenerationTask, ScanType.coupled)],
    )
    def test_a_config_naming_the_other_scan_type_is_refused(self, task, scan_type):
        config = make_config(file_format=["gz", "bz2"])
        config.scan_type = scan_type

        with pytest.raises(ValidationError, match="from_config"):
            task(form=config)

    def test_an_unset_scan_type_survives_a_save_and_reload(self):
        config = make_config(file_format=["gz", "bz2"], file_name=["a", "b"])

        reloaded = FolderCompressionScanConfig.model_validate(config.model_dump(mode="json"))

        assert reloaded.scan_type is None
        assert CoupledScanGenerationTask(form=reloaded).coordinate_count() == 2

    @pytest.mark.parametrize("task", [GridScanGenerationTask, CoupledScanGenerationTask])
    def test_a_scan_saved_before_the_field_loads_with_the_type_of_its_task(self, tmp_path, task):
        path = tmp_path / SCAN_CONFIG_FILENAME
        task(form=make_config(file_format=["gz", "bz2"])).serialize(path)
        saved = json.loads(path.read_text())
        del saved["form"]["scan_type"]
        path.write_text(json.dumps(saved))

        loaded = deserialize_obi_object_from_json_file(path)

        assert type(loaded) is task
        assert loaded.form.scan_type == task.scan_type

    def test_the_saved_scan_records_its_scan_type(self, tmp_path):
        config = make_config(file_format=["gz", "bz2"], file_name=["a", "b"])

        make_coupled_scan(config, output_root=tmp_path).execute()

        saved = json.loads((tmp_path / SCAN_CONFIG_FILENAME).read_text())
        assert saved["form"]["scan_type"] == "coupled"

    def test_single_configs_leave_the_scan_type_out(self, tmp_path):
        config = make_config(file_format=["gz", "bz2"], file_name=["a", "b"])
        scan = make_coupled_scan(config, output_root=tmp_path)
        scan.execute()

        for single in scan.single_configs:
            assert "scan_type" not in single.model_dump()
            assert "scan_type" not in json.loads(single.model_dump_json())
        for saved in tmp_path.rglob("*.json"):
            if saved.name != SCAN_CONFIG_FILENAME:
                assert "scan_type" not in json.loads(saved.read_text())

    def test_every_single_config_class_leaves_the_scan_type_out(self):
        classes = _single_config_classes()

        # Built on ScanConfig directly rather than cast from a scan config.
        assert any(
            "SimulationExecutionSingleConfig" in {base.__name__ for base in cls.__mro__}
            for cls in classes
        )
        for cls in classes:
            assert "_without_scan_type" in cls.__pydantic_decorators__.model_serializers, cls


class TestCreateSingleConfigs:
    def test_no_multi_values(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        scan.coordinate_parameters()
        singles = scan.create_single_configs()
        assert len(singles) == 1

    def test_with_multi_values(self, tmp_path):
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config, output_root=tmp_path)
        scan.coordinate_parameters()
        singles = scan.create_single_configs()
        assert len(singles) == 2

    def test_single_config_idx(self, tmp_path):
        config = make_config(file_format=["gz", "bz2", "xz"])
        scan = make_grid_scan(config, output_root=tmp_path)
        scan.coordinate_parameters()
        singles = scan.create_single_configs()
        indices = [s.idx for s in singles]
        assert indices == [0, 1, 2]

    def test_single_config_has_single_values(self, tmp_path):
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config, output_root=tmp_path)
        scan.coordinate_parameters()
        singles = scan.create_single_configs()
        for single in singles:
            assert not isinstance(single.initialize.file_format, list)


class TestScanGenerationTaskSerialize:
    def test_serialize_creates_file(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        output_path = tmp_path / "scan.json"
        result = scan.serialize(output_path)

        assert output_path.exists()
        assert isinstance(result, dict)

    def test_serialize_includes_version(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        output_path = tmp_path / "scan.json"
        result = scan.serialize(output_path)

        assert "obi_one_version" in result

    def test_serialize_key_order(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        output_path = tmp_path / "scan.json"
        result = scan.serialize(output_path)

        keys = list(result.keys())
        assert keys[0] == "obi_one_version"
        assert keys[1] == "type"
        assert keys[2] == "output_root"

    def test_serialize_form_has_type_first(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        output_path = tmp_path / "scan.json"
        result = scan.serialize(output_path)

        form_keys = list(result["form"].keys())
        assert form_keys[0] == "type"

    def test_serialize_file_is_valid_json(self, tmp_path):
        config = make_config()
        scan = make_grid_scan(config, output_root=tmp_path)
        output_path = tmp_path / "scan.json"
        scan.serialize(output_path)

        data = json.loads(output_path.read_text())
        assert data["type"] == "GridScanGenerationTask"


class TestScanGenerationTaskExecute:
    def test_execute_creates_output_dir(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config()
        scan = make_grid_scan(config, output_root=output_root)
        scan.execute()

        assert output_root.exists()

    def test_execute_creates_scan_config_file(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config()
        scan = make_grid_scan(config, output_root=output_root)
        scan.execute()

        assert (output_root / "obi_one_scan.json").exists()

    def test_execute_creates_coordinate_config_files(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config, output_root=output_root)
        scan.execute()

        # Should have 2 coordinate directories
        coord_files = list(output_root.rglob("obi_one_coordinate.json"))
        assert len(coord_files) == 2

    def test_execute_populates_single_configs(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config(file_format=["gz", "bz2"])
        scan = make_grid_scan(config, output_root=output_root)
        scan.execute()

        assert len(scan.single_configs) == 2

    def test_execute_no_multi_values(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config()
        scan = make_grid_scan(config, output_root=output_root)
        scan.execute()

        assert len(scan.single_configs) == 1

    def test_execute_with_zero_index_option(self, tmp_path):
        output_root = tmp_path / "scan_output"
        config = make_config(file_format=["gz", "bz2"])
        scan = GridScanGenerationTask(
            form=config,
            output_root=output_root,
            coordinate_directory_option="ZERO_INDEX",
        )
        scan.execute()

        assert (output_root / "0").exists()
        assert (output_root / "1").exists()


class TestCoupledScanExecute:
    def test_coupled_execute(self, tmp_path):
        output_root = tmp_path / "coupled_output"
        config = make_config(
            file_format=["gz", "bz2"],
            file_name=["out1", "out2"],
        )
        scan = make_coupled_scan(config, output_root=output_root)
        scan.execute()

        assert len(scan.single_configs) == 2

    def test_coupled_no_multi_values(self, tmp_path):
        output_root = tmp_path / "coupled_output"
        config = make_config()
        scan = make_coupled_scan(config, output_root=output_root)
        scan.execute()

        assert len(scan.single_configs) == 1


class FakeEntity:
    def __init__(self, entity_id):
        self.id = entity_id


class FakeCampaign(FakeEntity):
    pass


class FakeSingle(FakeEntity):
    pass


class FakeGeneration(FakeEntity):
    pass


class RecordingClient:
    """Records each deletion; raises for the ids in `fail_for`."""

    def __init__(self, fail_for=()):
        self.deleted = []
        self.fail_for = set(fail_for)

    def delete_entity(self, *, entity_id, entity_type):
        if entity_id in self.fail_for:
            msg = f"cannot delete {entity_id}"
            raise RuntimeError(msg)
        self.deleted.append((entity_type.__name__, entity_id))


class TestDeleteRegisteredEntities:
    @staticmethod
    def registered_scan(tmp_path, *, singles=True, generation=True):
        scan = make_grid_scan(make_config(file_format=["gz", "bz2"]), output_root=tmp_path)
        scan.execute()
        scan.form._campaign = FakeCampaign("campaign")
        if singles:
            for idx, single_config in enumerate(scan.single_configs):
                single_config.set_single_entity(FakeSingle(f"single-{idx}"))
        if generation:
            scan._campaign_generation = FakeGeneration("generation")
        return scan

    def test_deletes_the_generation_then_the_singles_then_the_campaign(self, tmp_path):
        client = RecordingClient()

        self.registered_scan(tmp_path).delete_registered_entities(client)

        assert client.deleted == [
            ("FakeGeneration", "generation"),
            ("FakeSingle", "single-1"),
            ("FakeSingle", "single-0"),
            ("FakeCampaign", "campaign"),
        ]

    def test_skips_what_was_never_registered(self, tmp_path):
        client = RecordingClient()

        scan = self.registered_scan(tmp_path, singles=False, generation=False)
        scan.delete_registered_entities(client)

        assert client.deleted == [("FakeCampaign", "campaign")]

    def test_a_failed_deletion_does_not_stop_the_others(self, tmp_path):
        client = RecordingClient(fail_for={"single-1"})

        with pytest.raises(OBIONEError, match="FakeSingle single-1: cannot delete single-1"):
            self.registered_scan(tmp_path).delete_registered_entities(client)

        assert client.deleted == [
            ("FakeGeneration", "generation"),
            ("FakeSingle", "single-0"),
            ("FakeCampaign", "campaign"),
        ]

    def test_execute_keeps_the_generation_it_registers(self, tmp_path, monkeypatch):
        generation = FakeGeneration("generation")
        monkeypatch.setattr(
            FolderCompressionScanConfig,
            "create_campaign_entity_with_config",
            lambda *_args, **_kwargs: FakeCampaign("campaign"),
        )
        monkeypatch.setattr(
            FolderCompressionSingleConfig,
            "create_single_entity_with_config",
            lambda *_args, **_kwargs: FakeSingle("single"),
        )
        monkeypatch.setattr(
            FolderCompressionScanConfig,
            "create_campaign_generation_entity",
            lambda *_args, **_kwargs: generation,
        )
        scan = make_grid_scan(make_config(), output_root=tmp_path)

        scan.execute(db_client=object())

        assert scan._campaign_generation is generation
