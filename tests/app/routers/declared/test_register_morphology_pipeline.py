"""Behavior tests for /declared/register-morphology-with-calculated-metrics.

Only the entitysdk-facing calls are replaced: the client, and the upload and morphometrics
helpers, patched where db_sdk uses them (SDK_CALLS_AFTER_REGISTRATION).
Upload handling, temp files, conversion and the morphometrics run on the real minimal
morphologies, so the assertions are on behavior; moving those helpers means updating the patch
targets.
"""

import errno
import json
import tempfile
import uuid
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from unittest.mock import MagicMock

import entitysdk.client
import morph_tool
import morphio
import morphio.mut
import pytest
from entitysdk.exception import EntitySDKError
from entitysdk.models import (
    BrainLocation,
    BrainRegion,
    CellMorphology,
    CellMorphologyProtocol,
    License,
    Subject,
)
from entitysdk.models.cell_morphology_protocol import PlaceholderCellMorphologyProtocol
from entitysdk.types import EntityLifecycleStatus
from fastapi.testclient import TestClient

from app.application import DISK_FULL_MESSAGE
from app.dependencies.entitysdk import get_client
from app.errors import ApiError, ApiErrorCode
from app.services import morphology as morphology_service
from app.services.morphology import MorphologyFileError

from tests.utils import (
    AUTH_HEADER_USER_1,
    DATA_DIR,
    PROJECT_HEADERS,
    failing_writes,
    ignored_file_size_signal,
    sdk_error,
)

ROUTE = "/declared/register-morphology-with-calculated-metrics"
SERVICE = "app.services.morphology_registration"
PROTOCOL_ID = "6a8b0f4e-3f0c-4a51-9c41-0d6c1f0c2b77"
ALL_EXTENSIONS = {".swc", ".h5", ".asc"}
REGISTER = "obi_one.db_sdk.registration.morphology.register"
# The calls made after the morphology is registered, patched with the spy methods of the same name.
SDK_CALLS_AFTER_REGISTRATION = {
    "upload_morphology_file": f"{REGISTER}.upload_morphology_file",
    "register_morphometrics": f"{REGISTER}.register_morphometrics",
}
VALIDATION_ERROR = "Validation error"
VALID_METADATA = json.dumps({"cell_morphology_protocol_id": PROTOCOL_ID})


class SdkSpy:
    """Records the entitysdk-facing calls made by the endpoint.

    Referenced entities are found unless their type is added to ``missing``; the entity found for
    each type is kept in ``found``.
    """

    def __init__(self):
        self.entity_id = uuid.uuid4()
        self.missing: set[type] = set()
        self.found: dict[type, object] = {}
        self.registered: list[tuple[dict, EntityLifecycleStatus]] = []  # (fields, lifecycle status)
        self.uploads: list[tuple[str, bytes]] = []  # (file name, content), the original first
        self.analyzed_suffixes: list[str] = []
        self.upload_dirs: set[Path] = set()
        self.local_names: set[str] = set()
        self.morphometrics: list[list] = []
        self.db_client = MagicMock(entitysdk.client.Client)
        self.db_client.get_entity.side_effect = self.get_entity
        self.db_client.register_entity.side_effect = self.register_entity

    def get_entity(self, *, entity_id, entity_type):
        if entity_type in self.missing:
            raise sdk_error(HTTPStatus.NOT_FOUND)
        model = (
            PlaceholderCellMorphologyProtocol
            if entity_type is CellMorphologyProtocol
            else entity_type
        )
        found = self.found[entity_type] = model.model_construct(id=entity_id)
        return found

    def register_entity(self, *, entity):
        fields = {
            "name": entity.name,
            "description": entity.description,
            "authorized_public": entity.authorized_public,
            "brain_location": entity.location,
            "published_in": entity.published_in,
            "repair_pipeline_state": entity.repair_pipeline_state,
            "experiment_date": entity.experiment_date,
            "contact_email": entity.contact_email,
            "cell_morphology_protocol": entity.cell_morphology_protocol,
            "subject": entity.subject,
            "brain_region": entity.brain_region,
            "license": entity.license,
        }
        self.registered.append((fields, entity.lifecycle_status))
        return entity.model_copy(update={"id": self.entity_id})

    def upload_morphology_file(self, _client, _entity_id, file_path, *, file_name, **_kwargs):
        # The file is removed after the request, so record what is needed while it exists.
        self.uploads.append((file_name, Path(file_path).read_bytes()))
        self.local_names.add(Path(file_path).name)
        self.upload_dirs.add(Path(file_path).parent)

    @property
    def content_uploads(self) -> list[tuple[str, bytes]]:
        """The upload of the original file, which is uploaded first."""
        return self.uploads[:1]

    @property
    def file_uploads(self) -> list[tuple[str, int]]:
        """The uploads of the converted files, as (file name, size)."""
        return [(name, len(content)) for name, content in self.uploads[1:]]

    def register_morphometrics(self, _client, entity_id, measurements):
        self.morphometrics.append(measurements)
        return MagicMock(id=entity_id)

    @property
    def uploaded_suffixes(self) -> set[str]:
        return {Path(name).suffix for name, _ in self.file_uploads}

    @property
    def uploaded_names(self) -> set[str]:
        return {name for name, _ in self.file_uploads}


@pytest.fixture
def sdk(client, monkeypatch):
    spy = SdkSpy()
    for name, target in SDK_CALLS_AFTER_REGISTRATION.items():
        monkeypatch.setattr(target, getattr(spy, name))
    monkeypatch.setitem(client.app.dependency_overrides, get_client, lambda: spy.db_client)

    real_analysis = morphology_service.run_morphology_analysis

    def analysis(path):
        spy.analyzed_suffixes.append(Path(path).suffix)
        return real_analysis(path)

    monkeypatch.setattr(f"{SERVICE}.run_morphology_analysis", analysis)
    return spy


@pytest.fixture(autouse=True)  # ruff: ignore[pytest-fixture-autouse]
def temp_root(tmp_path, monkeypatch):
    """Make every temp file or directory of the request land in an observable directory.

    Also isolates parallel test workers, which would otherwise share the converted files in /tmp.
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


def read_morphology(extension: str) -> bytes:
    return (DATA_DIR / f"minimal_morphology{extension}").read_bytes()


def post(client, filename: str, content: bytes, metadata: dict | str | None = None):
    """Post a file, with a valid protocol id unless the metadata is given as a raw string."""
    if not isinstance(metadata, str):
        metadata = json.dumps({"cell_morphology_protocol_id": PROTOCOL_ID} | (metadata or {}))
    return client.post(ROUTE, data={"metadata": metadata}, files={"file": (filename, content)})


@pytest.mark.parametrize("extension", sorted(ALL_EXTENSIONS))
def test_registers_original_and_converted_files(client, sdk, temp_root, extension):
    content = read_morphology(extension)

    response = post(client, f"cell{extension}", content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json() == {
        "entity_id": str(sdk.entity_id),
        "measurement_entity_id": str(sdk.entity_id),
        "morphology_name": f"cell{extension}",
        "lifecycle_status": "active",
        "validation_error": None,
    }
    assert sdk.content_uploads == [(f"cell{extension}", content)]
    assert sdk.uploaded_suffixes == ALL_EXTENSIONS - {extension}
    assert sdk.uploaded_names == {f"cell{ext}" for ext in ALL_EXTENSIONS - {extension}}
    assert sdk.analyzed_suffixes == [".h5"]
    assert all(size > 0 for _, size in sdk.file_uploads)
    assert len(sdk.morphometrics) == 1
    assert sdk.morphometrics[0]
    assert sdk.registered[0][1] == EntityLifecycleStatus.active
    assert list(temp_root.iterdir()) == []


def test_converted_files_are_written_in_a_private_directory(client, sdk, temp_root):
    post(client, "cell.swc", read_morphology(".swc"))

    assert sdk.upload_dirs
    assert all(directory.parent == temp_root for directory in sdk.upload_dirs)


def test_extension_is_case_insensitive(client, sdk, temp_root):
    content = read_morphology(".swc")

    response = post(client, "CELL.SWC", content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert sdk.content_uploads == [("CELL.SWC", content)]
    assert sdk.uploaded_suffixes == ALL_EXTENSIONS - {".swc"}
    assert list(temp_root.iterdir()) == []


def test_metadata_is_required(client, sdk, temp_root):
    response = client.post(ROUTE, files={"file": ("cell.swc", read_morphology(".swc"))})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert [detail["loc"] for detail in response.json()["details"]] == [["body", "metadata"]]
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_name_defaults_to_the_file_name(client, sdk):
    post(client, "my_cell.swc", read_morphology(".swc"))

    fields = sdk.registered[0][0]
    assert fields["name"] == "Morphology: my_cell"
    assert not fields["description"]
    assert fields["authorized_public"] is False


def test_metadata_is_forwarded_to_the_entity(client, sdk):
    metadata = {
        "name": "Custom name",
        "description": "Custom description",
        "authorized_public": True,
        "brain_location": [1.0, 2.0, 3.0],
        "published_in": "a paper",
        "repair_pipeline_state": "raw",
        "experiment_date": "2026-12-01T00:00:00Z",
        "contact_email": "someone@example.org",
    }

    post(client, "cell.swc", read_morphology(".swc"), metadata)

    fields = sdk.registered[0][0]
    assert fields["name"] == "Custom name"
    assert fields["description"] == "Custom description"
    assert fields["authorized_public"] is True
    assert fields["brain_location"] == BrainLocation(x=1.0, y=2.0, z=3.0)
    assert fields["published_in"] == "a paper"
    assert fields["repair_pipeline_state"] == "raw"
    assert fields["experiment_date"] == datetime(2026, 12, 1, tzinfo=UTC)
    assert fields["contact_email"] == "someone@example.org"


# The metadata that core-web-app's cell morphology contribution sends (useCellMorphologyPipeline),
# with every optional field filled in, and with only the required ones.
CORE_WEB_APP_METADATA = {
    "full": {
        "name": "My cell",
        "description": "A cell",
        "brain_region_id": "44444444-4444-4444-4444-444444444444",
        "cell_morphology_protocol_id": "11111111-1111-1111-1111-111111111111",
        "subject_id": "55555555-5555-5555-5555-555555555555",
        "license_id": "66666666-6666-6666-6666-666666666666",
        "experiment_date": "2026-11-30T23:00:00.000Z",
        "contact_email": "someone@example.org",
        "published_in": "Some journal",
        "location": {"x": 1, "y": 2, "z": 3},
        "project_id": "77777777-7777-7777-7777-777777777777",
        "virtual_lab_id": "88888888-8888-8888-8888-888888888888",
        "repair_pipeline_state": "raw",
        "store_if_invalid": True,
    },
    "minimal": {
        "name": "My cell",
        "description": "A cell",
        "brain_region_id": "44444444-4444-4444-4444-444444444444",
        "cell_morphology_protocol_id": "11111111-1111-1111-1111-111111111111",
        "subject_id": "55555555-5555-5555-5555-555555555555",
        "license_id": "66666666-6666-6666-6666-666666666666",
        "contact_email": None,
        "location": None,
        "project_id": "77777777-7777-7777-7777-777777777777",
        "virtual_lab_id": "88888888-8888-8888-8888-888888888888",
        "store_if_invalid": True,
    },
}


def test_core_web_app_metadata_is_registered_with_its_fields(client, sdk):
    response = post(
        client, "MyCell.swc", read_morphology(".swc"), json.dumps(CORE_WEB_APP_METADATA["full"])
    )

    assert response.status_code == HTTPStatus.OK
    assert response.json()["lifecycle_status"] == EntityLifecycleStatus.active
    fields = sdk.registered[0][0]
    assert fields["brain_location"] == BrainLocation(x=1.0, y=2.0, z=3.0)
    assert fields["experiment_date"] == datetime(2026, 11, 30, 23, tzinfo=UTC)
    assert fields["contact_email"] == "someone@example.org"
    assert fields["published_in"] == "Some journal"


def test_core_web_app_metadata_without_optional_fields_is_registered(client, sdk):
    response = post(
        client, "MyCell.swc", read_morphology(".swc"), json.dumps(CORE_WEB_APP_METADATA["minimal"])
    )

    assert response.status_code == HTTPStatus.OK
    fields = sdk.registered[0][0]
    assert fields["brain_location"] is None
    assert fields["experiment_date"] is None
    assert fields["contact_email"] is None


def test_location_and_brain_location_together_are_rejected(client, sdk):
    location = {"x": 1, "y": 2, "z": 3}
    response = post(
        client,
        "cell.swc",
        read_morphology(".swc"),
        {"location": location, "brain_location": location},
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "brain_location or location, not both" in response.json()["details"][0]["msg"]
    assert sdk.registered == []


@pytest.mark.parametrize("experiment_date", ["30/11/2026", ""])
def test_malformed_experiment_date_is_rejected(client, sdk, experiment_date):
    response = post(
        client, "cell.swc", read_morphology(".swc"), {"experiment_date": experiment_date}
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"][0]["loc"][-1] == "experiment_date"
    assert sdk.registered == []


def test_location_errors_do_not_name_brain_location(client):
    response = post(client, "cell.swc", read_morphology(".swc"), {"location": [1, 2]})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"][0]["msg"] == (
        "Value error, The location must be a list of 3 coordinates [x, y, z]"
    )


def test_referenced_entities_are_fetched_by_id(client, sdk):
    ids = {
        "subject_id": str(uuid.uuid4()),
        "brain_region_id": str(uuid.uuid4()),
        "license_id": str(uuid.uuid4()),
    }
    post(client, "cell.swc", read_morphology(".swc"), ids)

    lookups = {
        (call.kwargs["entity_type"], str(call.kwargs["entity_id"]))
        for call in sdk.db_client.get_entity.call_args_list
    }
    assert lookups == {
        (CellMorphologyProtocol, PROTOCOL_ID),
        (Subject, ids["subject_id"]),
        (BrainRegion, ids["brain_region_id"]),
        (License, ids["license_id"]),
    }
    fields = sdk.registered[0][0]
    assert fields["cell_morphology_protocol"] is sdk.found[CellMorphologyProtocol]
    assert fields["subject"] is sdk.found[Subject]
    assert fields["brain_region"] is sdk.found[BrainRegion]
    assert fields["license"] is sdk.found[License]


def test_unreferenced_entities_are_not_fetched(client, sdk):
    post(client, "cell.swc", read_morphology(".swc"))

    assert [call.kwargs["entity_type"] for call in sdk.db_client.get_entity.call_args_list] == [
        CellMorphologyProtocol
    ]
    fields = sdk.registered[0][0]
    assert all(fields[name] is None for name in ("subject", "brain_region", "license"))


def test_missing_protocol_id_is_rejected_before_the_file_is_saved(client, sdk, temp_root):
    response = post(client, "cell.swc", read_morphology(".swc"), "{}")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert [detail["loc"] for detail in response.json()["details"]] == [
        ["body", "metadata", "cell_morphology_protocol_id"]
    ]
    sdk.db_client.get_entity.assert_not_called()
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_unknown_protocol_is_rejected_before_processing_the_file(client, sdk, monkeypatch):
    sdk.missing.add(CellMorphologyProtocol)
    convert = MagicMock()
    monkeypatch.setattr(f"{SERVICE}.convert_morphology", convert)

    response = post(client, "cell.swc", read_morphology(".swc"))

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["message"] == f"cell_morphology_protocol_id {PROTOCOL_ID} not found."
    convert.assert_not_called()
    assert sdk.registered == []


@pytest.mark.parametrize(
    ("field", "entity_type"),
    [("subject_id", Subject), ("brain_region_id", BrainRegion), ("license_id", License)],
)
def test_unknown_reference_is_rejected_before_processing_the_file(
    client, sdk, monkeypatch, field, entity_type
):
    sdk.missing.add(entity_type)
    convert = MagicMock()
    monkeypatch.setattr(f"{SERVICE}.convert_morphology", convert)
    entity_id = str(uuid.uuid4())

    response = post(client, "cell.swc", read_morphology(".swc"), {field: entity_id})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["message"] == f"{field} {entity_id} not found."
    convert.assert_not_called()
    assert sdk.registered == []


@pytest.mark.parametrize(
    "field", ["cell_morphology_protocol_id", "subject_id", "brain_region_id", "license_id"]
)
def test_malformed_reference_id_is_rejected_without_a_lookup(client, sdk, field):
    response = post(client, "cell.swc", read_morphology(".swc"), {field: "not-a-uuid"})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    sdk.db_client.get_entity.assert_not_called()
    assert sdk.registered == []


@pytest.mark.parametrize(
    ("filename", "content", "metadata", "status", "message"),
    [
        (
            "cell.txt",
            b"content",
            VALID_METADATA,
            HTTPStatus.BAD_REQUEST,
            "Invalid file extension. Must be one of ",
        ),
        (
            "cell",
            b"content",
            VALID_METADATA,
            HTTPStatus.BAD_REQUEST,
            "Invalid file extension. Must be one of ",
        ),
        (
            "cell.swc",
            b"",
            VALID_METADATA,
            HTTPStatus.BAD_REQUEST,
            "File size is 0 or could not be determined.",
        ),
        *(
            (name, b"content", VALID_METADATA, HTTPStatus.BAD_REQUEST, "Invalid file name")
            for name in [
                "..swc",
                "dir\\.swc",
                " .swc",
                "a" * 252 + ".swc",  # 256 bytes
                "é" * 126 + ".swc",  # 256 bytes in UTF-8
            ]
        ),
        # The name is checked before the extension and the content, as by /test-neuron-file.
        ("..txt", b"content", VALID_METADATA, HTTPStatus.BAD_REQUEST, "Invalid file name"),
        ("..swc", b"", VALID_METADATA, HTTPStatus.BAD_REQUEST, "Invalid file name"),
        ("cell.swc", b"content", "{not json", HTTPStatus.UNPROCESSABLE_ENTITY, VALIDATION_ERROR),
        ("cell.swc", b"content", "[1]", HTTPStatus.UNPROCESSABLE_ENTITY, VALIDATION_ERROR),
        (
            "cell.swc",
            b"content",
            '{"authorized_public": "maybe"}',
            HTTPStatus.UNPROCESSABLE_ENTITY,
            VALIDATION_ERROR,
        ),
        (
            "cell.swc",
            b"content",
            '{"brain_location": [1.0, 2.0]}',
            HTTPStatus.UNPROCESSABLE_ENTITY,
            VALIDATION_ERROR,
        ),
        (
            "cell.swc",
            b"content",
            '{"repair_pipeline_state": "unknown"}',
            HTTPStatus.UNPROCESSABLE_ENTITY,
            VALIDATION_ERROR,
        ),
        ("", b"content", "{}", HTTPStatus.UNPROCESSABLE_ENTITY, VALIDATION_ERROR),
    ],
)
def test_invalid_request_registers_nothing(
    client, sdk, temp_root, filename, content, metadata, status, message
):
    response = client.post(ROUTE, data={"metadata": metadata}, files={"file": (filename, content)})

    assert response.status_code == status
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert response.json()["message"].startswith(message)
    if status == HTTPStatus.BAD_REQUEST:
        assert response.json()["details"] is None
    assert sdk.registered == []
    assert sdk.content_uploads == []
    assert list(temp_root.iterdir()) == []


UNPARSABLE_MESSAGE = "Morphology validation failed: Cell.SWC:1:error Unable to parse this line"


def test_unparsable_morphology_is_rejected(client, sdk, temp_root):
    response = post(client, "Cell.SWC", b"this is not a morphology")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    # Named as uploaded, without the server path or morphio's colour codes.
    assert response.json()["message"] == UNPARSABLE_MESSAGE
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


# A dendrite with one bifurcation and no soma.
NO_SOMA_ASC = """("Dendrite"
  (Dendrite)
  (0 0 0 1) (0 5 0 1) (0 10 0 1)
  ((0 10 0 1) (3 13 0 0.8) | (0 10 0 1) (-3 13 0 0.8))
)
"""


@pytest.fixture(scope="module")
def no_soma_morphologies(tmp_path_factory) -> dict[str, bytes]:
    directory = tmp_path_factory.mktemp("no_soma")
    asc = directory / "cell.asc"
    asc.write_text(NO_SOMA_ASC)
    morphology = morphio.mut.Morphology(asc, warning_handler=morphio.WarningHandlerCollector())
    for extension in ALL_EXTENSIONS - {".asc"}:
        morphology.write(directory / f"cell{extension}")
    return {
        extension: (directory / f"cell{extension}").read_bytes() for extension in ALL_EXTENSIONS
    }


@pytest.mark.parametrize("extension", sorted(ALL_EXTENSIONS))
def test_morphology_without_soma_is_rejected(
    client, sdk, temp_root, no_soma_morphologies, extension
):
    response = post(client, f"cell{extension}", no_soma_morphologies[extension])

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert (
        response.json()["message"] == f"Morphology validation failed: cell{extension} has no soma"
    )
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize("extension", sorted(ALL_EXTENSIONS))
def test_morphology_without_soma_is_disqualified_on_opt_in(
    client, sdk, temp_root, no_soma_morphologies, extension
):
    content = no_soma_morphologies[extension]

    response = post(client, f"cell{extension}", content, {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["lifecycle_status"] == "disqualified"
    assert response.json()["validation_error"] == (
        f"Morphology validation failed: cell{extension} has no soma"
    )
    assert sdk.registered[0][1] == EntityLifecycleStatus.disqualified
    # Nothing is converted or analysed: only the upload is kept.
    assert sdk.content_uploads == [(f"cell{extension}", content)]
    assert sdk.file_uploads == []
    assert sdk.analyzed_suffixes == []
    assert sdk.morphometrics == []
    assert list(temp_root.iterdir()) == []


def test_system_error_during_conversion_is_not_a_file_error(client, sdk, monkeypatch):
    """A server problem such as a full disk must not create a disqualified entity."""
    monkeypatch.setattr(
        f"{SERVICE}.convert_morphology", MagicMock(side_effect=OSError("No space left"))
    )

    with pytest.raises(OSError, match="No space left"):
        post(client, "cell.swc", read_morphology(".swc"), {"store_if_invalid": True})

    assert sdk.registered == []


@pytest.fixture
def client_without_raise(client, session_client):
    """The same app, returning the response of an unhandled error instead of raising it.

    It shares the state of the session client, so the lifespan does not run again.
    """
    test_client = TestClient(
        client.app,
        raise_server_exceptions=False,
        headers=AUTH_HEADER_USER_1 | PROJECT_HEADERS,
    )
    test_client.app_state.update(session_client.app_state)
    return test_client


@pytest.mark.parametrize("extension", [".swc", ".h5"])
def test_failed_write_during_conversion_registers_nothing(
    client_without_raise, sdk, temp_root, monkeypatch, extension
):
    """morph-tool does not report a failed .swc or .asc write; nothing truncated is stored."""
    monkeypatch.setattr(
        "app.services.morphology.morph_tool.convert", failing_writes(morph_tool.convert)
    )

    with ignored_file_size_signal():
        response = post(client_without_raise, f"cell{extension}", read_morphology(extension))

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["error_code"] == ApiErrorCode.INTERNAL_ERROR
    assert response.json()["message"].startswith("[Errno 5] Failed to write input.")
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_full_disk_during_conversion_is_insufficient_storage(
    client_without_raise, sdk, temp_root, monkeypatch
):
    monkeypatch.setattr(
        "app.services.morphology.morph_tool.convert", failing_writes(morph_tool.convert)
    )
    monkeypatch.setattr(
        "app.services.morphology.shutil.disk_usage",
        lambda _path: MagicMock(total=1, used=1, free=0),
    )

    with ignored_file_size_signal():
        response = post(
            client_without_raise, "cell.h5", read_morphology(".h5"), {"store_if_invalid": True}
        )

    assert response.status_code == HTTPStatus.INSUFFICIENT_STORAGE
    assert response.json()["error_code"] == ApiErrorCode.INTERNAL_ERROR
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_unexpected_error_removes_the_files(client, sdk, temp_root):
    sdk.db_client.register_entity.side_effect = RuntimeError("unexpected")

    with pytest.raises(RuntimeError, match="unexpected"):
        post(client, "cell.swc", read_morphology(".swc"))

    assert list(temp_root.iterdir()) == []


class TestFailureAfterRegistration:
    """An entity left without all of its assets is removed again."""

    @pytest.mark.parametrize("failing_call", SDK_CALLS_AFTER_REGISTRATION)
    def test_registered_entity_is_deleted(self, client, sdk, temp_root, monkeypatch, failing_call):
        monkeypatch.setattr(
            SDK_CALLS_AFTER_REGISTRATION[failing_call],
            MagicMock(side_effect=EntitySDKError("failed")),
        )

        response = post(client, "cell.swc", read_morphology(".swc"))

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        assert response.json()["error_code"] == ApiErrorCode.DATABASE_CLIENT_ERROR
        # Deleted, so there is no entity to report.
        assert response.json()["details"] is None
        sdk.db_client.delete_entity.assert_called_once_with(
            entity_id=sdk.entity_id, entity_type=CellMorphology
        )
        assert list(temp_root.iterdir()) == []

    @pytest.mark.parametrize(
        ("error", "status", "error_code", "message"),
        [
            (
                EntitySDKError("failed"),
                HTTPStatus.INTERNAL_SERVER_ERROR,
                ApiErrorCode.DATABASE_CLIENT_ERROR,
                "failed",
            ),
            (
                ApiError(
                    message="Storage is full",
                    error_code=ApiErrorCode.INTERNAL_ERROR,
                    http_status_code=HTTPStatus.INSUFFICIENT_STORAGE,
                ),
                HTTPStatus.INSUFFICIENT_STORAGE,
                ApiErrorCode.INTERNAL_ERROR,
                "Storage is full",
            ),
            (
                RuntimeError(),
                HTTPStatus.INTERNAL_SERVER_ERROR,
                ApiErrorCode.INTERNAL_ERROR,
                "RuntimeError",
            ),
            (
                OSError(errno.ENOSPC, "No space left on device"),
                HTTPStatus.INSUFFICIENT_STORAGE,
                ApiErrorCode.INTERNAL_ERROR,
                DISK_FULL_MESSAGE,
            ),
        ],
    )
    def test_entity_id_is_reported_when_it_cannot_be_deleted(
        self, client, sdk, monkeypatch, caplog, error, status, error_code, message
    ):
        monkeypatch.setattr(f"{REGISTER}.register_morphometrics", MagicMock(side_effect=error))
        # As for a public morphology, which only service maintainers can delete.
        sdk.db_client.delete_entity.side_effect = EntitySDKError("delete failed")

        response = post(client, "cell.swc", read_morphology(".swc"))

        assert response.status_code == status
        assert response.json() == {
            "error_code": error_code,
            "message": message,
            "details": {"entity_id": str(sdk.entity_id)},
        }
        sdk.db_client.delete_entity.assert_called_once()
        assert f"Could not delete morphology {sdk.entity_id}" in caplog.text
        (logged,) = [record for record in caplog.records if record.levelname == "ERROR"]
        assert logged.exc_info[1].__cause__ is error

    def test_details_of_the_error_are_kept_with_the_entity_id(self, client, sdk, monkeypatch):
        error = ApiError(
            message="failed",
            error_code=ApiErrorCode.INTERNAL_ERROR,
            http_status_code=HTTPStatus.BAD_GATEWAY,
            details={"step": "morphometrics"},
        )
        monkeypatch.setattr(f"{REGISTER}.register_morphometrics", MagicMock(side_effect=error))
        sdk.db_client.delete_entity.side_effect = EntitySDKError("delete failed")

        response = post(client, "cell.swc", read_morphology(".swc"))

        assert response.status_code == HTTPStatus.BAD_GATEWAY
        assert response.json()["details"] == {
            "step": "morphometrics",
            "entity_id": str(sdk.entity_id),
        }

    def test_nothing_is_deleted_when_registration_itself_fails(self, client, sdk):
        sdk.db_client.register_entity.side_effect = EntitySDKError("failed")

        response = post(client, "cell.swc", read_morphology(".swc"))

        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
        sdk.db_client.delete_entity.assert_not_called()


def test_invalid_morphology_is_kept_as_disqualified_on_opt_in(client, sdk, temp_root):
    content = b"this is not a morphology"

    response = post(client, "Cell.SWC", content, {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["lifecycle_status"] == "disqualified"
    assert response.json()["validation_error"] == UNPARSABLE_MESSAGE
    assert response.json()["measurement_entity_id"] is None
    assert sdk.registered[0][1] == EntityLifecycleStatus.disqualified
    assert sdk.content_uploads == [("Cell.SWC", content)]
    assert sdk.file_uploads == []
    assert sdk.morphometrics == []
    assert list(temp_root.iterdir()) == []


def test_disqualified_entity_is_deleted_when_its_upload_fails(client, sdk, monkeypatch):
    monkeypatch.setattr(
        f"{REGISTER}.upload_morphology_file", MagicMock(side_effect=EntitySDKError("failed"))
    )

    response = post(client, "cell.swc", b"not a morphology", {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["details"] is None
    sdk.db_client.delete_entity.assert_called_once_with(
        entity_id=sdk.entity_id, entity_type=CellMorphology
    )


def test_disqualified_entity_id_is_reported_when_it_cannot_be_deleted(client, sdk, monkeypatch):
    monkeypatch.setattr(
        f"{REGISTER}.upload_morphology_file", MagicMock(side_effect=EntitySDKError("failed"))
    )
    sdk.db_client.delete_entity.side_effect = EntitySDKError("delete failed")

    response = post(client, "cell.swc", b"not a morphology", {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json() == {
        "error_code": ApiErrorCode.DATABASE_CLIENT_ERROR,
        "message": "failed",
        "details": {"entity_id": str(sdk.entity_id)},
    }


@pytest.mark.parametrize("filename", ["../../dir/cell.swc", "C:\\Users\\me\\cell.swc"])
def test_only_the_base_name_of_the_upload_is_used(client, sdk, filename):
    content = read_morphology(".swc")

    response = post(client, filename, content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["morphology_name"] == "cell.swc"
    assert sdk.content_uploads == [("cell.swc", content)]
    assert sdk.uploaded_names == {"cell.h5", "cell.asc"}


@pytest.mark.usefixtures("sdk")
def test_extensions_are_listed_in_order(client):
    response = post(client, "cell.txt", b"content")

    assert response.json()["message"] == "Invalid file extension. Must be one of .asc, .h5, .swc"


def test_longest_file_name_is_accepted(client, sdk, temp_root):
    """The file name only names the assets: the files on disk are named after the input."""
    stem = "a" * 251

    response = post(client, f"{stem}.swc", read_morphology(".swc"))

    assert response.status_code == HTTPStatus.OK, response.json()
    assert sdk.content_uploads == [(f"{stem}.swc", read_morphology(".swc"))]
    assert sdk.uploaded_names == {f"{stem}.h5", f"{stem}.asc"}
    assert sdk.local_names == {"input.swc", "input.h5", "input.asc"}
    assert list(temp_root.iterdir()) == []


@pytest.mark.parametrize("control", [b"\x00", b"\t", "\u202e".encode()])
def test_control_character_in_the_file_name_is_rejected(client, sdk, temp_root, control):
    """httpx percent-encodes control characters in a file name, so write the body by hand."""
    boundary = b"BOUNDARY"
    body = b"".join(
        [
            b"--" + boundary + b"\r\n",
            b'Content-Disposition: form-data; name="metadata"\r\n\r\n',
            json.dumps({"cell_morphology_protocol_id": PROTOCOL_ID}).encode() + b"\r\n",
            b"--" + boundary + b"\r\n",
            b'Content-Disposition: form-data; name="file"; filename="ce'
            + control
            + b'll.swc"\r\n\r\n',
            read_morphology(".swc") + b"\r\n",
            b"--" + boundary + b"--\r\n",
        ]
    )

    response = client.post(
        ROUTE,
        content=body,
        headers={"content-type": f"multipart/form-data; boundary={boundary.decode()}"},
    )

    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert (
        response.json()["message"] == f"Invalid file name: {'ce' + control.decode() + 'll.swc'!r}"
    )
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_colon_is_kept_in_a_posix_file_name(client, sdk):
    content = read_morphology(".swc")

    response = post(client, "a:cell.swc", content)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert sdk.content_uploads == [("a:cell.swc", content)]
    assert sdk.uploaded_names == {"a:cell.h5", "a:cell.asc"}


@pytest.mark.parametrize("coordinate", ["NaN", "Infinity", "-Infinity", "1e400"])
def test_non_finite_brain_location_is_rejected(client, sdk, temp_root, coordinate):
    """JSON parsing gives NaN and infinities for these, which are not coordinates."""
    metadata = VALID_METADATA[:-1] + f', "brain_location": [{coordinate}, 1, 2]}}'

    response = post(client, "cell.swc", read_morphology(".swc"), metadata)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"][0]["loc"] == ["body", "metadata", "brain_location"]
    assert "coordinates must be finite numbers" in response.json()["details"][0]["msg"]
    assert sdk.registered == []
    assert list(temp_root.iterdir()) == []


def test_unknown_metadata_field_is_rejected(client, sdk):
    response = post(client, "cell.swc", read_morphology(".swc"), {"subjectid": str(uuid.uuid4())})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"][0]["loc"] == ["body", "metadata", "subjectid"]
    assert sdk.registered == []


# Sent by UploadScripts and accepted on main, though a morphology's species is its subject's.
@pytest.mark.parametrize(
    ("fields", "logged"),
    [
        ({"species_id": "a-species"}, "species_id"),
        ({"strain_id": "a-strain"}, "strain_id"),
        ({"species_id": "a-species", "strain_id": "a-strain"}, "species_id and strain_id"),
    ],
)
def test_species_and_strain_are_ignored_with_a_warning(client, sdk, caplog, fields, logged):
    response = post(client, "cell.swc", read_morphology(".swc"), fields)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert sdk.registered[0][1] == EntityLifecycleStatus.active
    assert not {"species_id", "strain_id"} & sdk.registered[0][0].keys()
    assert f"Ignoring {logged} of morphology 'cell.swc'" in caplog.text


def test_species_and_strain_are_not_logged_when_absent(client, sdk, caplog):
    post(client, "cell.swc", read_morphology(".swc"))

    assert sdk.registered
    assert "Ignoring" not in caplog.text


def test_unknown_single_point_soma_extension_is_rejected(client, sdk):
    response = post(
        client, "cell.swc", read_morphology(".swc"), {"single_point_soma_by_ext": {"swc": True}}
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert sdk.registered == []


@pytest.mark.usefixtures("sdk")
def test_single_point_soma_options_are_merged_over_the_defaults(client, monkeypatch):
    received = []
    real_convert = morphology_service.convert_morphology

    def convert(**kwargs):
        received.append(kwargs["single_point_soma_by_ext"])
        return real_convert(**kwargs)

    monkeypatch.setattr(f"{SERVICE}.convert_morphology", convert)

    post(client, "cell.h5", read_morphology(".h5"), {"single_point_soma_by_ext": {".swc": False}})

    assert received == [{".h5": False, ".swc": False, ".asc": False}]


@pytest.mark.parametrize("extension", [".h5", ".asc"])
def test_single_point_soma_is_rejected_where_it_cannot_be_read_back(client, sdk, extension):
    """morphio cannot read a single-point soma from .h5 or .asc, and the analysis reads the .h5."""
    response = post(
        client, "cell.swc", read_morphology(".swc"), {"single_point_soma_by_ext": {extension: True}}
    )

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["details"][0]["msg"] == (
        f"Value error, A single-point soma can only be written to .swc, not {extension}"
    )
    assert sdk.registered == []


@pytest.mark.usefixtures("sdk")
def test_single_point_soma_options_as_sent_by_upload_scripts_are_accepted(client):
    metadata = {"single_point_soma_by_ext": {".h5": False, ".swc": True, ".asc": False}}

    response = post(client, "cell.asc", read_morphology(".asc"), metadata)

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["lifecycle_status"] == "active"


# A contour soma of one distinct point, which morph-tool cannot convert to an .swc soma.
DEGENERATE_CONTOUR_ASC = (
    '("CellBody"\n (CellBody)\n (0 0 0 1)\n (0 0 0 1)\n (0 0 0 1)\n)\n'
    '("Dendrite"\n (Dendrite)\n (0 0 0 1)\n (0 5 0 1)\n (5 10 0 1)\n)\n'
)
UNCONVERTIBLE_MESSAGE = (
    "Failed to convert the file: the soma contour of cell.asc does not outline an area, so it "
    "cannot be converted to the soma of an .swc file"
)
UNANALYSABLE_MESSAGE = "Morphology analysis failed: bad"


@pytest.fixture(params=["unconvertible", "unanalysable"])
def invalid_morphology(request, monkeypatch) -> tuple[str, bytes, str]:
    """The name, content and validation error of a file that fails conversion or analysis."""
    if request.param == "unconvertible":
        return "cell.asc", DEGENERATE_CONTOUR_ASC.encode(), UNCONVERTIBLE_MESSAGE
    monkeypatch.setattr(
        f"{SERVICE}.run_morphology_analysis",
        MagicMock(side_effect=MorphologyFileError(UNANALYSABLE_MESSAGE)),
    )
    return "cell.swc", read_morphology(".swc"), UNANALYSABLE_MESSAGE


def test_invalid_morphology_is_rejected(client, sdk, temp_root, invalid_morphology):
    filename, content, message = invalid_morphology

    response = post(client, filename, content)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["error_code"] == ApiErrorCode.INVALID_REQUEST
    assert response.json()["message"] == message
    assert sdk.registered == []
    assert sdk.content_uploads == []
    assert list(temp_root.iterdir()) == []


def test_invalid_morphology_is_disqualified_on_opt_in(client, sdk, temp_root, invalid_morphology):
    filename, content, message = invalid_morphology

    response = post(client, filename, content, {"store_if_invalid": True})

    assert response.status_code == HTTPStatus.OK, response.json()
    assert response.json()["lifecycle_status"] == "disqualified"
    assert response.json()["validation_error"] == message
    assert sdk.registered[0][1] == EntityLifecycleStatus.disqualified
    assert sdk.content_uploads == [(filename, content)]
    assert sdk.file_uploads == []
    assert sdk.morphometrics == []
    assert list(temp_root.iterdir()) == []
