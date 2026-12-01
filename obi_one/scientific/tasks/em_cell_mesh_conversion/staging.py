import tempfile
from pathlib import Path

from entitysdk import Client
from entitysdk.models import EMCellMesh, TaskConfig
from entitysdk.types import TaskConfigType

from obi_one.core.serialization_constants import COORDINATE_CONFIG_FILENAME
from obi_one.db_sdk import db_sdk
from obi_one.scientific.tasks.em_cell_mesh_conversion.config import (
    EMCellMeshConversionSingleConfig,
)


def register_conversion_config(db_client: Client, mesh: EMCellMesh) -> TaskConfig:
    config = EMCellMeshConversionSingleConfig(em_cell_mesh_id=mesh.id)
    with tempfile.TemporaryDirectory() as tmp_dir:
        config_path = Path(tmp_dir) / COORDINATE_CONFIG_FILENAME
        config_path.write_text(config.model_dump_json())
        task_config, _ = db_sdk.register_task_config_with_asset(
            client=db_client,
            name=f"EM cell mesh conversion {mesh.name}",
            description=f"OBJ to GLB conversion of EM cell mesh {mesh.id}",
            task_config_type=TaskConfigType.em_cell_mesh_conversion__config,
            multiple_value_parameters_dictionary={},
            input_entities=[mesh],  # ty:ignore[invalid-argument-type]
            task_config_file_path=config_path,
        )
    return task_config
