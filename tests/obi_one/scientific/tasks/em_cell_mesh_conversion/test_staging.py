import json
from types import SimpleNamespace
from unittest.mock import create_autospec, patch
from uuid import uuid4

from entitysdk import Client
from entitysdk.types import TaskConfigType

from obi_one.scientific.tasks.em_cell_mesh_conversion import staging as test_module


def test_register_conversion_config_uploads_the_mesh_config():
    mesh = SimpleNamespace(id=uuid4(), name="neuron 42")
    db_client = create_autospec(Client, instance=True)
    task_config = SimpleNamespace(id=uuid4())
    uploaded = {}

    def register(**kwargs):
        uploaded.update(kwargs, config=json.loads(kwargs["task_config_file_path"].read_text()))
        return task_config, None

    with patch.object(test_module.db_sdk, "register_task_config_with_asset", side_effect=register):
        result = test_module.register_conversion_config(db_client, mesh)

    assert result is task_config
    assert uploaded["client"] is db_client
    assert uploaded["name"] == "EM cell mesh conversion neuron 42"
    assert uploaded["task_config_type"] == TaskConfigType.em_cell_mesh_conversion__config
    assert uploaded["input_entities"] == [mesh]
    assert uploaded["config"]["em_cell_mesh_id"] == str(mesh.id)
