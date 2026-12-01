---
tags:
  - contribute-and-fix-data
---

# EM Cell Mesh Conversion

`POST /declared/em-cell-mesh/{entity_id}/convert` launches a job that converts the OBJ surface mesh of a draft `EMCellMesh` to a Draco-compressed GLB with pylmesh, at full resolution. The conversion is free. Launch it through this endpoint: the generic `POST /declared/task/launch` skips the checks below and charges the job. Even then, the task never changes a mesh that is not `draft`.

## Lifecycle

The mesh stays `draft` while it is converted, and ends in one of these states:

| Result | Assets | `lifecycle_status` |
| --- | --- | --- |
| Converted | the GLB only; the OBJ is deleted | `active` |
| Failed after the GLB upload finished | the GLB only; the OBJ is deleted | `active` |
| Failed before that | none; the OBJ is deleted | `disqualified` |

There is no retry. A job that is killed or times out is settled by the failure callback, which finds the mesh among the inputs of the task config the activity used. A mesh that is not `draft` is never changed, by the job or by the failure callback.

If the launch fails before the job reaches the launch system, the endpoint settles the mesh itself and returns a 500 with `details: {"mesh_settled": true}`. If the job may have been submitted (an activity that uses this call's task config is still unfinished, for example because the launch system did not answer), the endpoint returns a 500 with `details: {"mesh_settled": false}` and leaves the mesh to the job and the failure callback.

## Requests that are refused

The endpoint returns a 409 when the mesh:

- is not `draft`,
- already has a GLB surface mesh, or
- does not have exactly one fully uploaded OBJ surface mesh.

It returns a 413 when the OBJ is larger than 6 GiB, the uploader's limit. The job's memory is checked later, from the vertex and face counts.

The endpoint doesn't look for a conversion that is already running, so a second call for the same mesh launches a second job. Whichever job finishes second finds the mesh no longer `draft` and leaves it, but if the second job fails first, its cleanup disqualifies the mesh while the first one is still converting. The UI calls the endpoint once per new mesh.

## OBJ requirements

pylmesh does not check its input, so the job scans the OBJ first and disqualifies the mesh when:

- a line is longer than 64 KiB, or lines end with a bare carriage return (only LF and CRLF are read),
- a face does not have exactly three vertices (polygons are not triangulated),
- a face index is zero, negative or past the last vertex,
- a vertex does not have three finite coordinates,
- the mesh needs more memory than the job has (pylmesh needs about 81 bytes a vertex plus 137 bytes a face, and the limit is 26 GiB), or
- pylmesh reads, or writes to the GLB, a different number of vertices or faces than the scan found.

## Resources

4 vCPU, 30 GB of memory, 30 GB of disk and 45 minutes. A typical mesh has about half as many vertices as faces, so the memory holds about 155M triangles. pylmesh is single-threaded.
