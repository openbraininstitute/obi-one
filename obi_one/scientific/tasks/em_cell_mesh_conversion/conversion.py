"""OBJ to Draco GLB conversion with pylmesh, with the checks pylmesh does not make itself.

pylmesh does not range-check face indices: an index past the last vertex crashes the process
in ``save_mesh`` instead of raising. It keeps only the first three indices of a polygon, and
a vertex line it cannot parse leaves its coordinates uninitialised. So the OBJ is scanned first,
reading lines the way pylmesh does, and pylmesh's counts must match the scan's before the GLB
is written.
"""

import json
import logging
import math
import struct
import sys
from dataclasses import dataclass
from functools import partial
from io import BufferedReader
from pathlib import Path

import pylmesh

from obi_one.core.exception import OBIONEError
from obi_one.db_sdk.em_cell_mesh import CONVERSION_JOB_MEMORY_GB

L = logging.getLogger(__name__)

# pylmesh picks its reader by a lowercase ".obj" suffix, so the OBJ is saved under this name.
OBJ_FILE_NAME = "mesh.obj"
GLB_FILE_NAME = "mesh.glb"
GLB_MAGIC = b"glTF"
GLB_VERSION = 2
GLB_JSON_CHUNK = b"JSON"
GLB_HEADER = struct.Struct("<4sIII4s")
DRACO_EXTENSION = "KHR_draco_mesh_compression"
TRIANGLE_VERTICES = 3
VERTEX_COORDINATES = 3
VERTEX_STATEMENT = b"v"
FACE_STATEMENT = b"f"
MAX_LINE_BYTES = 64 * 1024
# pylmesh's peak memory, measured on macOS: about 81 bytes a vertex plus 137 bytes a face.
BYTES_PER_VERTEX = 81
BYTES_PER_FACE = 137
# 4 GB of the job's memory is left for Python and the scan.
MESH_MEMORY_LIMIT_BYTES = (CONVERSION_JOB_MEMORY_GB - 4) * 1024**3


class MeshConversionError(OBIONEError):
    """The OBJ could not be converted to a valid Draco GLB."""


@dataclass(frozen=True)
class ObjSummary:
    vertices: int
    faces: int
    min_index: int
    max_index: int


def _check_vertex(line: bytes, parts: list[bytes], line_number: int) -> None:
    try:
        # float() also reads "1_000"; a C parser does not.
        finite = (
            len(parts) > VERTEX_COORDINATES
            and b"_" not in line
            and all(map(math.isfinite, map(float, parts[1 : VERTEX_COORDINATES + 1])))
        )
    except ValueError:
        finite = False
    if not finite:
        msg = f"Line {line_number} of the OBJ is not a vertex with three finite coordinates."
        raise MeshConversionError(msg)


def _not_a_face(line_number: int) -> MeshConversionError:
    return MeshConversionError(f"Line {line_number} of the OBJ is not a valid face.")


def _face_indices(line: bytes, parts: list[bytes], line_number: int) -> list[int]:
    # int() also reads "0_5"; a C parser stops at the "_".
    if b"_" in line:
        raise _not_a_face(line_number)
    try:
        indices = [int(token.split(b"/", 1)[0]) for token in parts[1:]]
    except ValueError as error:
        raise _not_a_face(line_number) from error
    if len(indices) != TRIANGLE_VERTICES:
        msg = (
            f"Line {line_number} of the OBJ is a face with {len(indices)} vertices;"
            " only triangles are supported."
        )
        raise MeshConversionError(msg)
    return indices


def _check_line_end(obj_file: BufferedReader, line: bytes, line_number: int) -> None:
    """Refuses a line with a bare carriage return or longer than ``MAX_LINE_BYTES``."""
    if b"\r" in line.rstrip(b"\r\n"):
        msg = f"Line {line_number} of the OBJ has a carriage return inside it; use LF or CRLF."
        raise MeshConversionError(msg)
    if line[-1:] != b"\n" and obj_file.peek(1):
        msg = f"Line {line_number} of the OBJ is longer than {MAX_LINE_BYTES} bytes."
        raise MeshConversionError(msg)


def scan_obj(obj_path: Path) -> ObjSummary:
    """Counts vertices and faces, checks vertex coordinates and finds the face index range.

    One streaming pass. A line's statement is its first whitespace-separated token, as in
    pylmesh's reader.
    """
    vertices = 0
    faces = 0
    min_index = sys.maxsize
    max_index = 0
    with obj_path.open("rb") as obj_file:
        lines = iter(partial(obj_file.readline, MAX_LINE_BYTES), b"")
        for line_number, line in enumerate(lines, 1):
            if b"\r" in line or line[-1:] != b"\n":
                _check_line_end(obj_file, line, line_number)
            parts = line.split()
            if not parts:
                continue
            if parts[0] == VERTEX_STATEMENT:
                vertices += 1
                _check_vertex(line, parts, line_number)
            elif parts[0] == FACE_STATEMENT:
                faces += 1
                indices = _face_indices(line, parts, line_number)
                min_index = min(min_index, *indices)
                max_index = max(max_index, *indices)
    return ObjSummary(vertices=vertices, faces=faces, min_index=min_index, max_index=max_index)


def check_obj(summary: ObjSummary) -> None:
    if summary.faces == 0:
        msg = "The OBJ has no faces."
        raise MeshConversionError(msg)
    if summary.min_index < 1:
        msg = "The OBJ has a face with a zero or relative (negative) vertex index."
        raise MeshConversionError(msg)
    if summary.max_index > summary.vertices:
        msg = (
            f"A face of the OBJ refers to vertex {summary.max_index},"
            f" but the OBJ has {summary.vertices} vertices."
        )
        raise MeshConversionError(msg)
    if summary.vertices * BYTES_PER_VERTEX + summary.faces * BYTES_PER_FACE > (
        MESH_MEMORY_LIMIT_BYTES
    ):
        msg = (
            f"The OBJ has {summary.vertices} vertices and {summary.faces} faces,"
            " more than the conversion job's memory holds."
        )
        raise MeshConversionError(msg)


def _check_glb_counts(gltf: dict, summary: ObjSummary) -> None:
    try:
        (primitive,) = [p for mesh in gltf["meshes"] for p in mesh["primitives"]]
        accessors = gltf["accessors"]
        positions = accessors[primitive["attributes"]["POSITION"]]["count"]
        indices = accessors[primitive["indices"]]["count"]
    except (KeyError, IndexError, TypeError, ValueError) as error:
        msg = "The conversion wrote a GLB without one indexed triangle mesh."
        raise MeshConversionError(msg) from error
    if (positions, indices) != (summary.vertices, TRIANGLE_VERTICES * summary.faces):
        msg = (
            f"The conversion wrote a GLB with {positions} vertices and {indices} indices,"
            f" but the OBJ has {summary.vertices} vertices and {summary.faces} faces."
        )
        raise MeshConversionError(msg)


def check_glb(glb_path: Path, summary: ObjSummary) -> None:
    """Checks that the file is a complete binary glTF 2.0 that uses Draco compression and holds
    the scanned mesh's vertex and face counts.
    """
    with glb_path.open("rb") as glb_file:
        header = glb_file.read(GLB_HEADER.size)
        if len(header) < GLB_HEADER.size:
            msg = "The conversion wrote a GLB that is too short."
            raise MeshConversionError(msg)
        magic, version, length, json_length, chunk_type = GLB_HEADER.unpack(header)
        if magic != GLB_MAGIC or version != GLB_VERSION or chunk_type != GLB_JSON_CHUNK:
            msg = "The conversion wrote a file that is not a binary glTF 2.0."
            raise MeshConversionError(msg)
        if length != glb_path.stat().st_size:
            msg = "The conversion wrote an incomplete GLB."
            raise MeshConversionError(msg)
        try:
            gltf = json.loads(glb_file.read(json_length))
        except ValueError as error:
            msg = "The conversion wrote a GLB whose JSON chunk cannot be read."
            raise MeshConversionError(msg) from error
    if DRACO_EXTENSION not in gltf.get("extensionsUsed", []):
        msg = "The conversion wrote a GLB without Draco compression."
        raise MeshConversionError(msg)
    _check_glb_counts(gltf, summary)


def _load_mesh(obj_path: Path, summary: ObjSummary) -> pylmesh.Mesh:
    try:
        mesh = pylmesh.load_mesh(str(obj_path))
    except (RuntimeError, ValueError) as error:
        msg = f"pylmesh could not read the OBJ: {error}"
        raise MeshConversionError(msg) from error
    vertices, faces = mesh.vertex_count(), mesh.face_count()
    L.info(f"pylmesh read {vertices} vertices and {faces} faces")
    if (vertices, faces) != (summary.vertices, summary.faces):
        msg = (
            f"pylmesh read {vertices} vertices and {faces} faces,"
            f" but the scan found {summary.vertices} and {summary.faces}."
        )
        raise MeshConversionError(msg)
    return mesh


def convert_obj_to_glb(obj_path: Path, work_dir: Path) -> Path:
    """Converts the OBJ to a Draco GLB in ``work_dir`` and returns the GLB's path.

    ``obj_path`` must end in a lowercase ``.obj``; see ``OBJ_FILE_NAME``.
    """
    summary = scan_obj(obj_path)
    L.info(f"OBJ scan: {summary}")
    check_obj(summary)

    mesh = _load_mesh(obj_path, summary)
    glb_path = work_dir / GLB_FILE_NAME
    try:
        pylmesh.save_mesh(str(glb_path), mesh)
    except (RuntimeError, ValueError) as error:
        msg = f"pylmesh could not write the GLB: {error}"
        raise MeshConversionError(msg) from error
    check_glb(glb_path, summary)
    return glb_path
