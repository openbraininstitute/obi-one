"""Asset and lifecycle rules of an EM cell mesh whose OBJ is converted to GLB.

The mesh stays ``draft`` while it is converted. It ends ``active`` with only a GLB, or, when
the conversion fails before a GLB upload finished, ``disqualified`` with no mesh file. The OBJ
is never kept. A mesh that is not ``draft`` is never changed.
"""

import logging
from uuid import UUID

from entitysdk import Client
from entitysdk.models import Activity, Asset, EMCellMesh, TaskConfig
from entitysdk.types import (
    AssetLabel,
    AssetStatus,
    ContentType,
    EntityLifecycleStatus,
    EntityType,
)
from entitysdk.utils.asset import filter_assets

L = logging.getLogger(__name__)

OBJ_MAX_BYTES = 6 * 1024**3
# The conversion task refuses a mesh pylmesh cannot hold in this memory.
CONVERSION_JOB_MEMORY_GB = 30


def obj_assets(mesh: EMCellMesh) -> list[Asset]:
    """All OBJ surface mesh assets, whatever their upload status."""
    return filter_assets(
        mesh.assets,
        {"label": AssetLabel.cell_surface_mesh, "content_type": ContentType.application_obj},
    )


def _all_glb_assets(mesh: EMCellMesh) -> list[Asset]:
    return filter_assets(
        mesh.assets,
        {"label": AssetLabel.cell_surface_mesh, "content_type": ContentType.model_gltf_binary},
    )


def glb_assets(mesh: EMCellMesh) -> list[Asset]:
    """The GLB surface mesh assets whose upload completed."""
    return [asset for asset in _all_glb_assets(mesh) if asset.status == AssetStatus.created]


def _unfinished_glb_assets(mesh: EMCellMesh) -> list[Asset]:
    return [asset for asset in _all_glb_assets(mesh) if asset.status != AssetStatus.created]


def _delete_assets(db_client: Client, mesh: EMCellMesh, assets: list[Asset]) -> None:
    """Tries every delete, then raises the first error."""
    errors = []
    for asset in assets:
        try:
            db_client.delete_asset(entity_id=mesh.id, entity_type=EMCellMesh, asset_id=asset.id)
        except Exception as error:  # ruff: ignore[blind-except]
            L.exception(f"Could not delete asset {asset.id} of EM cell mesh {mesh.id}")
            errors.append(error)
    if errors:
        raise errors[0]


def delete_obj_assets(db_client: Client, mesh: EMCellMesh) -> None:
    _delete_assets(db_client, mesh, obj_assets(mesh))


def delete_unfinished_glb_assets(db_client: Client, mesh: EMCellMesh) -> None:
    _delete_assets(db_client, mesh, _unfinished_glb_assets(mesh))


def set_lifecycle_status(db_client: Client, mesh_id: UUID, status: EntityLifecycleStatus) -> None:
    db_client.update_entity(
        entity_id=mesh_id,
        entity_type=EMCellMesh,
        attrs_or_entity={"lifecycle_status": status},
    )
    L.info(f"EM cell mesh {mesh_id} is now {status}")


def settle_failed_conversion(db_client: Client, mesh_id: UUID) -> None:
    """Deletes the OBJ and any unfinished GLB, then marks the mesh active if a GLB was uploaded,
    else disqualified. A mesh that is not draft is left as it is.

    The status is set even when a delete fails, so the mesh never stays ``draft``; the delete
    error is raised after it.
    """
    mesh = db_client.get_entity(entity_id=mesh_id, entity_type=EMCellMesh)
    if mesh.lifecycle_status != EntityLifecycleStatus.draft:
        L.warning(f"EM cell mesh {mesh_id} is {mesh.lifecycle_status}; not settling it")
        return
    status = (
        EntityLifecycleStatus.active if glb_assets(mesh) else EntityLifecycleStatus.disqualified
    )
    try:
        _delete_assets(db_client, mesh, [*obj_assets(mesh), *_unfinished_glb_assets(mesh)])
    finally:
        set_lifecycle_status(db_client, mesh_id, status)


def settle_meshes_of_failed_job(*, db_client: Client, activity: Activity) -> None:
    """Settles the meshes of a conversion job that died without settling them.

    The meshes are the inputs of the task config the activity used. The job settles the mesh
    itself on errors it can catch; this covers a killed container, a timeout and a job that
    never started.
    """
    settled = False
    for used in activity.used or []:
        if used.type != EntityType.task_config:
            continue
        config = db_client.get_entity(entity_id=used.id, entity_type=TaskConfig)
        for entity in config.inputs or []:
            if entity.type == EntityType.em_cell_mesh:
                settle_failed_conversion(db_client, entity.id)
                settled = True
    if not settled:
        L.warning(f"Activity {activity.id} used no task config with an EM cell mesh input")
