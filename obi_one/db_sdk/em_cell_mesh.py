"""Asset and lifecycle rules of an EM cell mesh whose OBJ is converted to GLB.

The mesh stays ``draft`` while it is converted. It ends ``active`` with only a GLB, or, when
the conversion fails before a GLB upload finished, ``disqualified`` with no mesh file. The OBJ
is never kept. A mesh that is not ``draft`` is never changed.
"""

import logging
from datetime import datetime
from uuid import UUID

from entitysdk import Client
from entitysdk.models import Activity, Asset, EMCellMesh, TaskActivity
from entitysdk.types import (
    ActivityStatus,
    AssetLabel,
    AssetStatus,
    ContentType,
    EntityLifecycleStatus,
    EntityType,
    TaskActivityType,
)
from entitysdk.utils.asset import filter_assets

L = logging.getLogger(__name__)

OBJ_MAX_BYTES = 6 * 1024**3

UNFINISHED_ACTIVITY_STATUSES = {
    ActivityStatus.created,
    ActivityStatus.pending,
    ActivityStatus.running,
}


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


def _unfinished_conversions(db_client: Client, mesh_id: UUID) -> list[TaskActivity]:
    conversions = db_client.search_entity(
        entity_type=TaskActivity,
        query={
            "used__id": str(mesh_id),
            "task_activity_type": TaskActivityType.em_cell_mesh_conversion__execution,
        },
    )
    return [activity for activity in conversions if activity.status in UNFINISHED_ACTIVITY_STATUSES]


def has_unfinished_conversion(db_client: Client, mesh_id: UUID) -> bool:
    """Whether a conversion activity that uses the mesh is still created, pending or running."""
    return bool(_unfinished_conversions(db_client, mesh_id))


def _creation_order(activity: TaskActivity) -> tuple[datetime, str]:
    return activity.creation_date, str(activity.id)


def has_earlier_unfinished_conversion(db_client: Client, mesh_id: UUID, activity_id: UUID) -> bool:
    """Whether a conversion of the mesh created before ``activity_id`` is still unfinished.

    Of two jobs launched for the same mesh, only the one with the earliest activity converts.
    """
    unfinished = _unfinished_conversions(db_client, mesh_id)
    own = next((activity for activity in unfinished if activity.id == activity_id), None)
    if own is None:
        return False
    return any(_creation_order(activity) < _creation_order(own) for activity in unfinished)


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


def settle_unless_converting(db_client: Client, mesh_id: UUID) -> bool:
    """Settles the failed mesh unless a conversion of it is unfinished; returns whether it did.

    An unfinished conversion's job may be running; that job, or its failure callback, settles
    the mesh.
    """
    if has_unfinished_conversion(db_client, mesh_id):
        L.warning(f"EM cell mesh {mesh_id} has an unfinished conversion; not settling it")
        return False
    settle_failed_conversion(db_client, mesh_id)
    return True


def settle_meshes_of_failed_job(*, db_client: Client, activity: Activity) -> None:
    """Settles the meshes a conversion job used when the job died without settling them.

    The job settles the mesh itself on errors it can catch; this covers a killed container, a
    timeout and a job that never started.
    """
    for entity in activity.used or []:
        if entity.type == EntityType.em_cell_mesh:
            settle_unless_converting(db_client, entity.id)
