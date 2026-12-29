import uuid
from unittest.mock import MagicMock, patch

import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import MeasurementAnnotation
from entitysdk.models.measurement_annotation import MeasurementKind
from entitysdk.types import AssetLabel

from obi_one.core.exception import OBIONEError
from obi_one.db_sdk.registration.morphology import (
    register as register_module,
    register_morphology_with_assets_and_metrics,
    register_morphometrics,
    upload_morphology_file,
)


def test_upload_morphology_file_unsupported_extension(tmp_path):
    client = MagicMock()
    file_path = tmp_path / "file.xyz"
    file_path.write_bytes(b"data")
    with pytest.raises(ValueError, match="Unsupported file extension"):
        upload_morphology_file(client, uuid.uuid4(), file_path)


def test_upload_morphology_file_entity_sdk_error(tmp_path):
    client = MagicMock()
    client.upload_file.side_effect = EntitySDKError("Network error")
    file_path = tmp_path / "file.swc"
    file_path.write_bytes(b"data")
    with pytest.raises(EntitySDKError):
        upload_morphology_file(client, uuid.uuid4(), file_path)


def test_register_morphometrics_success():
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id="result-id")
    result = register_morphometrics(client, uuid.uuid4(), [])
    assert result.id == "result-id"


def test_register_morphometrics_entity_sdk_error():
    client = MagicMock()
    client.register_entity.side_effect = EntitySDKError("Network error")
    with pytest.raises(EntitySDKError):
        register_morphometrics(client, uuid.uuid4(), [])


COMPUTE_MORPHOMETRICS = "obi_one.db_sdk.registration.morphology.register.compute_morphometrics"


@pytest.fixture
def morphology_files(tmp_path):
    files = []
    for ext in (".swc", ".h5"):
        path = tmp_path / f"morph{ext}"
        path.write_bytes(b"data")
        files.append(path)
    return files


def test_register_morphology_with_assets_and_metrics(morphology_files, tmp_path):
    client = MagicMock()
    registered = MagicMock(id=uuid.uuid4())
    client.register_entity.return_value = registered
    spines_file = tmp_path / "spines.h5"
    spines_file.write_bytes(b"data")

    with patch(COMPUTE_MORPHOMETRICS, return_value=[]) as compute:
        result = register_morphology_with_assets_and_metrics(
            client,
            MagicMock(),
            morphology_files,
            extra_assets={AssetLabel.morphology_with_spines: spines_file},
        )

    assert result.morphology is registered
    assert result.measurement_annotation is client.register_entity.return_value
    compute.assert_called_once_with(morphology_files[1])
    assert client.upload_file.call_count == 3
    assert client.upload_file.call_args.kwargs["asset_label"] == AssetLabel.morphology_with_spines
    measurement = client.register_entity.call_args_list[-1].kwargs["entity"]
    assert isinstance(measurement, MeasurementAnnotation)
    assert measurement.entity_id == registered.id


def test_register_morphology_with_assets_and_metrics_metrics_failure(morphology_files):
    client = MagicMock()
    registered = MagicMock(id=uuid.uuid4())
    client.register_entity.return_value = registered

    with patch(COMPUTE_MORPHOMETRICS, side_effect=RuntimeError("bad morphology")):
        result = register_morphology_with_assets_and_metrics(client, MagicMock(), morphology_files)

    assert result.morphology is registered
    assert result.measurement_annotation is None
    client.register_entity.assert_called_once()


@pytest.mark.parametrize(
    ("file_stem", "expected_names"),
    [(None, [None, None]), ("cell", ["cell.h5", "cell.asc"])],
)
def test_upload_morphology_files_names_the_assets(tmp_path, file_stem, expected_names):
    client = MagicMock()
    entity_id = uuid.uuid4()
    paths = [tmp_path / "input.h5", tmp_path / "input.asc"]

    assets = register_module.upload_morphology_files(client, entity_id, paths, file_stem=file_stem)

    assert assets == [client.upload_file.return_value] * 2
    assert [call.kwargs["file_path"] for call in client.upload_file.call_args_list] == paths
    assert [
        call.kwargs["file_name"] for call in client.upload_file.call_args_list
    ] == expected_names
    assert [call.kwargs["file_content_type"] for call in client.upload_file.call_args_list] == [
        "application/x-hdf5",
        "application/asc",
    ]


class TestDeleteMorphologyOnError:
    def test_nothing_is_deleted_without_an_error(self):
        client = MagicMock()

        with register_module.delete_morphology_on_error(client, uuid.uuid4()):
            pass

        client.delete_entity.assert_not_called()

    def test_morphology_is_deleted_and_the_error_reraised(self):
        client = MagicMock()
        entity_id = uuid.uuid4()
        error = EntitySDKError("upload failed")

        with (
            pytest.raises(EntitySDKError) as excinfo,
            register_module.delete_morphology_on_error(client, entity_id),
        ):
            raise error

        assert excinfo.value is error
        client.delete_entity.assert_called_once_with(
            entity_id=entity_id, entity_type=register_module.CellMorphology
        )

    def test_failed_delete_is_a_warning_and_names_the_morphology(self, caplog):
        client = MagicMock()
        entity_id = uuid.uuid4()
        client.delete_entity.side_effect = EntitySDKError("delete failed")
        error = RuntimeError("upload failed")

        with (
            pytest.raises(register_module.MorphologyNotDeletedError) as excinfo,
            register_module.delete_morphology_on_error(client, entity_id),
        ):
            raise error

        assert excinfo.value.entity_id == entity_id
        assert excinfo.value.__cause__ is error
        assert str(excinfo.value) == (
            f"Could not delete morphology {entity_id} after a failed registration: upload failed"
        )
        assert isinstance(excinfo.value, OBIONEError)
        client.delete_entity.assert_called_once()
        assert [record.levelname for record in caplog.records] == ["WARNING"]
        assert caplog.records[0].getMessage() == (
            f"Could not delete morphology {entity_id} after a failed registration"
        )
        # The traceback names the delete error, chained to the error of the block.
        assert "delete failed" in caplog.text
        assert "upload failed" in caplog.text


@pytest.mark.parametrize(("delete_error", "deleted"), [(None, True), (EntitySDKError("no"), False)])
def test_delete_morphology_reports_whether_it_deleted(delete_error, deleted):
    client = MagicMock()
    client.delete_entity.side_effect = delete_error
    entity_id = uuid.uuid4()

    assert register_module.delete_morphology(client, entity_id) is deleted
    client.delete_entity.assert_called_once_with(
        entity_id=entity_id, entity_type=register_module.CellMorphology
    )


@pytest.mark.parametrize("failing_upload", [1, 3])
def test_register_morphology_with_assets_and_metrics_deletes_on_upload_failure(
    morphology_files, tmp_path, failing_upload
):
    """A failed morphology or extra asset upload removes the morphology, without morphometrics."""
    client = MagicMock()
    registered = MagicMock(id=uuid.uuid4())
    client.register_entity.return_value = registered
    client.upload_file.side_effect = [
        MagicMock() if call != failing_upload else EntitySDKError("upload failed")
        for call in range(1, 4)
    ]
    spines_file = tmp_path / "spines.h5"
    spines_file.write_bytes(b"data")

    with (
        patch(COMPUTE_MORPHOMETRICS) as compute,
        pytest.raises(EntitySDKError, match="upload failed"),
    ):
        register_morphology_with_assets_and_metrics(
            client,
            MagicMock(),
            morphology_files,
            extra_assets={AssetLabel.morphology_with_spines: spines_file},
        )

    client.delete_entity.assert_called_once_with(
        entity_id=registered.id, entity_type=register_module.CellMorphology
    )
    compute.assert_not_called()


def test_register_morphology_with_assets_and_metrics_requires_an_id(morphology_files):
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id=None)

    with pytest.raises(RuntimeError, match="Registered morphology entity has no id"):
        register_morphology_with_assets_and_metrics(client, MagicMock(), morphology_files)

    client.upload_file.assert_not_called()


def test_register_morphology_with_assets_and_metrics_uses_the_given_metrics_source(
    morphology_files, tmp_path
):
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id=uuid.uuid4())
    source = tmp_path / "source.swc"
    source.write_bytes(b"data")

    with patch(COMPUTE_MORPHOMETRICS, return_value=[]) as compute:
        register_morphology_with_assets_and_metrics(
            client, MagicMock(), morphology_files, metrics_source_path=source
        )

    compute.assert_called_once_with(source)


@pytest.mark.parametrize("files", [[], ["morph.asc"], ["morph.h5"]])  # morph.h5 not written
def test_register_morphology_with_assets_and_metrics_without_a_file_to_analyse(
    tmp_path, caplog, files
):
    client = MagicMock()
    entity_id = uuid.uuid4()
    client.register_entity.return_value = MagicMock(id=entity_id)
    files = [tmp_path / name for name in files]

    with patch(COMPUTE_MORPHOMETRICS) as compute:
        result = register_morphology_with_assets_and_metrics(client, MagicMock(), files)

    compute.assert_not_called()
    client.register_entity.assert_called_once()
    assert result.measurement_annotation is None
    assert f"Morphometrics computation failed for {entity_id}" in caplog.text
    assert "No morphology file to compute the morphometrics" in caplog.text


def test_register_morphology_with_assets_and_metrics_requires_a_file_to_analyse(tmp_path):
    client = MagicMock()
    entity_id = uuid.uuid4()
    client.register_entity.return_value = MagicMock(id=entity_id)

    with pytest.raises(FileNotFoundError, match="No morphology file to compute the morphometrics"):
        register_morphology_with_assets_and_metrics(
            client,
            MagicMock(),
            [tmp_path / "morph.asc"],
            metrics=register_module.MetricsMode.required,
        )

    client.delete_entity.assert_called_once_with(
        entity_id=entity_id, entity_type=register_module.CellMorphology
    )


def test_register_morphology_with_assets_and_metrics_can_skip_the_metrics(morphology_files):
    client = MagicMock()
    registered = MagicMock(id=uuid.uuid4())
    client.register_entity.return_value = registered

    with patch(COMPUTE_MORPHOMETRICS) as compute:
        result = register_morphology_with_assets_and_metrics(
            client, MagicMock(), morphology_files, metrics=register_module.MetricsMode.skip
        )

    compute.assert_not_called()
    client.register_entity.assert_called_once()
    assert client.upload_file.call_count == len(morphology_files)
    assert result == register_module.RegisteredMorphology(registered, None)


def test_register_morphology_with_assets_and_metrics_analyses_the_swc_without_an_h5(tmp_path):
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id=uuid.uuid4())
    files = [tmp_path / "morph.asc", tmp_path / "morph.swc"]
    for path in files:
        path.write_bytes(b"data")

    with patch(COMPUTE_MORPHOMETRICS, return_value=[]) as compute:
        register_morphology_with_assets_and_metrics(client, MagicMock(), files)

    compute.assert_called_once_with(files[1])


def test_register_morphology_with_assets_and_metrics_names_the_assets(morphology_files, tmp_path):
    client = MagicMock()
    client.register_entity.return_value = MagicMock(id=uuid.uuid4())
    original = tmp_path / "input.swc"
    original.write_bytes(b"data")

    with patch(COMPUTE_MORPHOMETRICS, return_value=[]):
        register_morphology_with_assets_and_metrics(
            client,
            MagicMock(),
            morphology_files,
            named_files={"Cell 1.SWC": original},
            file_stem="Cell 1",
        )

    assert [
        (call.kwargs["file_path"], call.kwargs["file_name"])
        for call in client.upload_file.call_args_list
    ] == [
        (original, "Cell 1.SWC"),
        (morphology_files[0], "Cell 1.swc"),
        (morphology_files[1], "Cell 1.h5"),
    ]


def test_register_morphology_with_assets_and_metrics_registers_the_given_metrics(
    morphology_files,
):
    client = MagicMock()
    registered = MagicMock(id=uuid.uuid4())
    client.register_entity.return_value = registered
    kinds = [
        MeasurementKind(structural_domain="soma", pref_label="soma_radius", measurement_items=[])
    ]

    with patch(COMPUTE_MORPHOMETRICS) as compute:
        register_morphology_with_assets_and_metrics(
            client, MagicMock(), morphology_files, measurement_kinds=kinds
        )

    compute.assert_not_called()
    measurement = client.register_entity.call_args_list[-1].kwargs["entity"]
    assert measurement.measurement_kinds == kinds
    assert measurement.entity_id == registered.id


class TestRequiredMetrics:
    @pytest.fixture
    def client(self):
        client = MagicMock()
        self.registered = MagicMock(id=uuid.uuid4())
        client.register_entity.side_effect = [self.registered, EntitySDKError("metrics failed")]
        return client

    def test_failed_metrics_delete_the_morphology(self, client, morphology_files):
        with (
            patch(COMPUTE_MORPHOMETRICS, return_value=[]),
            pytest.raises(EntitySDKError, match="metrics failed"),
        ):
            register_morphology_with_assets_and_metrics(
                client, MagicMock(), morphology_files, metrics=register_module.MetricsMode.required
            )

        client.delete_entity.assert_called_once_with(
            entity_id=self.registered.id, entity_type=register_module.CellMorphology
        )

    def test_a_morphology_that_cannot_be_deleted_is_named(self, client, morphology_files):
        client.delete_entity.side_effect = EntitySDKError("delete failed")

        with (
            patch(COMPUTE_MORPHOMETRICS, return_value=[]),
            pytest.raises(register_module.MorphologyNotDeletedError) as excinfo,
        ):
            register_morphology_with_assets_and_metrics(
                client, MagicMock(), morphology_files, metrics=register_module.MetricsMode.required
            )

        assert excinfo.value.entity_id == self.registered.id
        assert str(excinfo.value.__cause__) == "metrics failed"

    def test_failed_metrics_are_only_logged_otherwise(self, client, morphology_files, caplog):
        with patch(COMPUTE_MORPHOMETRICS, return_value=[]):
            result = register_morphology_with_assets_and_metrics(
                client, MagicMock(), morphology_files
            )

        assert result.morphology is self.registered
        assert result.measurement_annotation is None
        client.delete_entity.assert_not_called()
        assert f"Morphometrics computation failed for {self.registered.id}" in caplog.text
