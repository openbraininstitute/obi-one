"""Unit tests for circuit_customization — trigger_validation_task and _run_validations."""

import json
from io import BytesIO
from unittest.mock import MagicMock, patch
from uuid import uuid4

import h5py
import numpy as np
import pytest
from fastapi import UploadFile

from app.endpoints.circuit_customization import (
    CircuitCustomizationResponse,
    _run_validations,
    _save_uploads,
    _validate_file_groups,
)
from app.endpoints.circuit_helpers import trigger_validation_task

# ---------------------------------------------------------------------------
# CircuitCustomizationResponse
# ---------------------------------------------------------------------------


class TestCircuitCustomizationResponse:
    def test_includes_optional_job_id(self):
        job_id = uuid4()
        circuit_id = uuid4()
        response = CircuitCustomizationResponse(
            circuit_id=circuit_id,
            status="draft",
            message="Validation pending.",
            job_id=job_id,
        )
        assert response.job_id == job_id
        assert response.model_dump()["job_id"] == job_id

    def test_job_id_defaults_to_none(self):
        response = CircuitCustomizationResponse(
            circuit_id=uuid4(),
            status="draft",
            message="Validation pending.",
        )
        assert response.job_id is None


class TestCustomizeCircuitEndpointJobId:
    @patch("app.endpoints.circuit_customization.trigger_validation_task")
    @patch("app.endpoints.circuit_customization._stage_and_register")
    @patch("app.endpoints.circuit_customization._run_cross_validations")
    @patch("app.endpoints.circuit_customization._run_validations")
    def test_returns_validation_job_id(
        self,
        mock_run_validations,
        mock_cross,
        mock_stage_register,
        mock_trigger,
        client,
    ):
        from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]

        from app.application import app  # ruff: ignore[import-outside-top-level]
        from app.dependencies.compute_cell import (  # ruff: ignore[import-outside-top-level]
            get_compute_cell,
        )
        from app.dependencies.entitysdk import get_client  # ruff: ignore[import-outside-top-level]

        parent_id = uuid4()
        circuit_id = uuid4()
        job_id = uuid4()

        mock_parent = MagicMock()
        mock_parent.lifecycle_status = EntityLifecycleStatus.active

        mock_db = MagicMock()
        mock_db.get_entity.return_value = mock_parent
        mock_db.project_context.project_id = uuid4()
        mock_db.project_context.virtual_lab_id = uuid4()

        mock_run_validations.return_value = ([], [], [], [], None, [])
        mock_cross.return_value = []
        mock_registered = MagicMock()
        mock_registered.id = circuit_id
        mock_stage_register.return_value = mock_registered
        mock_trigger.return_value = job_id

        app.dependency_overrides[get_client] = lambda: mock_db
        app.dependency_overrides[get_compute_cell] = lambda: "cell_a"

        try:
            resp = client.post(
                "/declared/circuit/customize",
                data={
                    "parent_circuit_id": str(parent_id),
                    "name": "custom-circuit",
                    "description": "test",
                },
                files={"emodel_files": ("Cell.hoc", b"begintemplate Cell\nendtemplate Cell\n")},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["circuit_id"] == str(circuit_id)
            assert body["job_id"] == str(job_id)
            mock_trigger.assert_called_once()
        finally:
            app.dependency_overrides.pop(get_client, None)
            app.dependency_overrides.pop(get_compute_cell, None)

    @pytest.mark.usefixtures("_override_check_user_info")
    @patch("app.endpoints.circuit_customization._stage_and_register")
    @patch("app.endpoints.circuit_customization._run_cross_validations")
    @patch("app.endpoints.circuit_customization._get_parent_context")
    @patch("app.endpoints.circuit_customization._run_validations")
    def test_unreadable_parent_returns_500(
        self,
        mock_run_validations,
        mock_parent_context,
        mock_cross,
        mock_stage_register,
        tmp_path,
    ):
        """The parent read failure reaches the catch-all structured 500.

        FastAPI's ServerErrorMiddleware re-raises after writing the response, so the
        TestClient must disable ``raise_server_exceptions`` to observe that body.
        """
        from entitysdk.types import EntityLifecycleStatus  # ruff: ignore[import-outside-top-level]
        from fastapi.testclient import TestClient  # ruff: ignore[import-outside-top-level]

        from app.application import app  # ruff: ignore[import-outside-top-level]
        from app.dependencies.compute_cell import (  # ruff: ignore[import-outside-top-level]
            get_compute_cell,
        )
        from app.dependencies.entitysdk import get_client  # ruff: ignore[import-outside-top-level]

        from tests.utils import (  # ruff: ignore[import-outside-top-level]
            AUTH_HEADER_USER_1,
            PROJECT_HEADERS,
        )

        parent_id = uuid4()
        mock_parent = MagicMock()
        mock_parent.lifecycle_status = EntityLifecycleStatus.active
        mock_db = MagicMock()
        mock_db.get_entity.return_value = mock_parent

        mock_run_validations.return_value = ([], [tmp_path / "Cell.hoc"], [], [], None, [])
        mock_parent_context.side_effect = OSError("storage unavailable")

        app.dependency_overrides[get_client] = lambda: mock_db
        app.dependency_overrides[get_compute_cell] = lambda: "cell_a"

        try:
            with TestClient(app, raise_server_exceptions=False) as test_client:
                resp = test_client.post(
                    "/declared/circuit/customize",
                    data={"parent_circuit_id": str(parent_id), "name": "custom-circuit"},
                    files={"emodel_files": ("Cell.hoc", b"begintemplate Cell\nendtemplate Cell\n")},
                    headers=AUTH_HEADER_USER_1 | PROJECT_HEADERS,
                )
            assert resp.status_code == 500, resp.text
            assert resp.json()["message"] == "storage unavailable"
            mock_cross.assert_not_called()
            mock_stage_register.assert_not_called()
        finally:
            app.dependency_overrides.pop(get_client, None)
            app.dependency_overrides.pop(get_compute_cell, None)


# ---------------------------------------------------------------------------
# _save_uploads
# ---------------------------------------------------------------------------


class TestSaveUploads:
    def test_saves_files(self, tmp_path):
        content = b"file content here"
        upload = MagicMock(spec=UploadFile)
        upload.filename = "test.hoc"
        upload.file = BytesIO(content)

        paths = _save_uploads([upload], tmp_path)
        assert len(paths) == 1
        assert paths[0] == tmp_path / "test.hoc"
        assert paths[0].read_bytes() == content

    def test_saves_multiple(self, tmp_path):
        uploads = []
        for name in ["a.mod", "b.mod", "c.mod"]:
            u = MagicMock(spec=UploadFile)
            u.filename = name
            u.file = BytesIO(b"NEURON { SUFFIX X }\n")
            uploads.append(u)

        paths = _save_uploads(uploads, tmp_path)
        assert len(paths) == 3
        assert all(p.exists() for p in paths)

    def test_strips_path_components_from_filename(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "../../etc/passwd"
        upload.file = BytesIO(b"NEURON { SUFFIX X }\n")

        paths = _save_uploads([upload], tmp_path)

        assert len(paths) == 1
        assert paths[0] == tmp_path / "passwd"
        assert paths[0].read_bytes() == b"NEURON { SUFFIX X }\n"


# ---------------------------------------------------------------------------
# _validate_file_groups
# ---------------------------------------------------------------------------


class TestValidateFileGroups:
    def test_all_none(self, tmp_path):
        edge_paths, hoc_paths, mod_paths, node_paths, errors = _validate_file_groups(
            tmp_path, None, None, None, None
        )
        assert edge_paths == []
        assert hoc_paths == []
        assert mod_paths == []
        assert node_paths == []
        assert errors == []

    def test_valid_hoc_file(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "cell.hoc"
        upload.file = BytesIO(b"begintemplate X\nendtemplate X\n")

        _, hoc_paths, _, _, errors = _validate_file_groups(tmp_path, None, [upload], None, None)
        assert len(hoc_paths) == 1
        assert errors == []

    def test_invalid_hoc_file(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "bad.hoc"
        upload.file = BytesIO(b"no template here\n")

        _, hoc_paths, _, _, errors = _validate_file_groups(tmp_path, None, [upload], None, None)
        assert len(hoc_paths) == 1
        assert len(errors) == 1
        assert "emodels" in errors[0]

    def test_valid_mod_file(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "NaTg.mod"
        upload.file = BytesIO(b"NEURON { SUFFIX NaTg }\n")

        _, _, mod_paths, _, errors = _validate_file_groups(tmp_path, None, None, [upload], None)
        assert len(mod_paths) == 1
        assert errors == []

    def test_invalid_mod_file(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "bad.mod"
        upload.file = BytesIO(b"no neuron block\n")

        _, _, mod_paths, _, errors = _validate_file_groups(tmp_path, None, None, [upload], None)
        assert len(mod_paths) == 1
        assert len(errors) == 1
        assert "mechanisms" in errors[0]

    def test_valid_edge_file(self, tmp_path):
        # Create an actual HDF5 edge file in memory
        edge_data = BytesIO()
        with h5py.File(edge_data, "w") as f:
            pop = f.create_group("edges/pop_a")
            n = 5
            pop.create_dataset("source_node_id", data=np.arange(n, dtype=np.int64))
            pop.create_dataset("target_node_id", data=np.arange(n, dtype=np.int64))
            pop.create_dataset("edge_type_id", data=np.zeros(n, dtype=np.int32))
        edge_data.seek(0)

        upload = MagicMock(spec=UploadFile)
        upload.filename = "edges.h5"
        upload.file = edge_data

        edge_paths, _, _, _, errors = _validate_file_groups(tmp_path, [upload], None, None, None)
        assert len(edge_paths) == 1
        assert errors == []

    def test_invalid_edge_file(self, tmp_path):
        upload = MagicMock(spec=UploadFile)
        upload.filename = "bad_edges.h5"
        upload.file = BytesIO(b"not hdf5 content")

        edge_paths, _, _, _, errors = _validate_file_groups(tmp_path, [upload], None, None, None)
        assert len(edge_paths) == 1
        assert len(errors) == 1
        assert "edges" in errors[0]

    def test_valid_node_file(self, tmp_path):
        node_data = BytesIO()
        with h5py.File(node_data, "w") as f:
            grp = f.create_group("nodes/pop_a")
            grp.create_dataset("node_type_id", data=np.zeros(5, dtype=np.int32))
        node_data.seek(0)

        upload = MagicMock(spec=UploadFile)
        upload.filename = "nodes.h5"
        upload.file = node_data

        _, _, _, node_paths, errors = _validate_file_groups(tmp_path, None, None, None, [upload])
        assert len(node_paths) == 1
        assert errors == []


# ---------------------------------------------------------------------------
# _run_validations (with node_sets)
# ---------------------------------------------------------------------------


class TestRunValidations:
    def test_valid_node_sets(self, tmp_path):
        ns_upload = MagicMock(spec=UploadFile)
        ns_upload.filename = "node_sets.json"
        ns_upload.file = BytesIO(json.dumps({"All": {"population": "default"}}).encode())

        _, _, _, _, ns_path, errors = _run_validations(tmp_path, None, None, None, None, ns_upload)
        assert ns_path is not None
        assert ns_path.exists()
        assert errors == []

    def test_invalid_node_sets(self, tmp_path):
        ns_upload = MagicMock(spec=UploadFile)
        ns_upload.filename = "node_sets.json"
        ns_upload.file = BytesIO(b"not valid json {{")

        _, _, _, _, ns_path, errors = _run_validations(tmp_path, None, None, None, None, ns_upload)
        assert ns_path is not None
        assert len(errors) == 1
        assert "node_sets" in errors[0]

    def test_no_node_sets(self, tmp_path):
        _, _, _, _, ns_path, errors = _run_validations(tmp_path, None, None, None, None, None)
        assert ns_path is None
        assert errors == []


# ---------------------------------------------------------------------------
# _trigger_validation_task
# ---------------------------------------------------------------------------


class TestTriggerValidationTask:
    @patch("app.endpoints.circuit_helpers.settings")
    def test_success(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = "1.2.3-dev"

        ls_client = MagicMock()
        job_id = uuid4()
        response = MagicMock()
        response.is_success = True
        response.json.return_value = {"id": str(job_id)}
        ls_client.post.return_value = response

        circuit_id = uuid4()
        project_id = uuid4()
        virtual_lab_id = uuid4()

        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=circuit_id,
                project_id=project_id,
                virtual_lab_id=virtual_lab_id,
                compute_cell="cell_a",
            )
            == job_id
        )

        ls_client.post.assert_called_once()
        call_kwargs = ls_client.post.call_args[1]
        assert call_kwargs["url"] == "/job"
        job_data = call_kwargs["json"]
        assert job_data["code"]["ref"] == "tag:1.2.3"
        assert "staged_directories" not in job_data["code"]
        assert job_data["resources"]["compute_cell"] == "cell_a"
        assert f"--circuit_id {circuit_id}" in job_data["inputs"]
        assert "--force false" in job_data["inputs"]
        assert str(project_id) == job_data["project_id"]

    @patch("app.endpoints.circuit_helpers.settings")
    def test_forwards_force_true(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = "1.2.3"

        ls_client = MagicMock()
        job_id = uuid4()
        response = MagicMock()
        response.is_success = True
        response.json.return_value = {"id": str(job_id)}
        ls_client.post.return_value = response

        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=uuid4(),
                project_id=uuid4(),
                virtual_lab_id=uuid4(),
                compute_cell="cell_b",
                force=True,
            )
            == job_id
        )

        job_data = ls_client.post.call_args[1]["json"]
        assert "--force true" in job_data["inputs"]
        assert job_data["resources"]["compute_cell"] == "cell_b"

    @patch("app.endpoints.circuit_helpers.settings")
    def test_failure_logs_warning(self, mock_settings):
        mock_settings.API_URL = "http://localhost:8100"
        mock_settings.OBI_ONE_REPO = "https://github.com/org/repo.git"
        mock_settings.APP_VERSION = None

        ls_client = MagicMock()
        response = MagicMock()
        response.is_success = False
        response.text = "server error"
        ls_client.post.return_value = response

        # Should not raise, just return None
        assert (
            trigger_validation_task(
                ls_client=ls_client,
                circuit_id=uuid4(),
                project_id=uuid4(),
                virtual_lab_id=uuid4(),
                compute_cell="cell_a",
            )
            is None
        )
        ls_client.post.assert_called_once()
        assert ls_client.post.call_args[1]["json"]["code"]["ref"] == "tag:0.0.0"
        assert "--force false" in ls_client.post.call_args[1]["json"]["inputs"]
