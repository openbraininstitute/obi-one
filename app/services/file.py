import re
import shutil
import unicodedata
import zipfile
from collections.abc import Iterable, Set as AbstractSet
from http import HTTPStatus
from pathlib import Path, PurePosixPath

from fastapi import UploadFile

from app.errors import ApiError, ApiErrorCode

MAX_FILE_SIZE = 128 * 1024 * 1024  # bytes
# The longest file name most file systems accept.
MAX_FILE_NAME_BYTES = 255
# Characters a file name may not contain: control characters, line and paragraph separators, and
# format characters, which are invisible and include the bidirectional overrides that can make a
# name display with another extension.
INVALID_FILE_NAME_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})
# The zero-width non-joiner and joiner are format characters that some scripts (e.g. Persian)
# need in words.
ALLOWED_FORMAT_CHARACTERS = frozenset({"\u200c", "\u200d"})


def _validate_file_extension(
    filename: str | None, *, allowed_extensions: AbstractSet[str], force_lower_case: bool
) -> str:
    """Validate the file name and extension."""
    if not filename:
        msg = "No filename provided"
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )

    file_extension = Path(filename).suffix
    if force_lower_case:
        file_extension = file_extension.lower()

    if file_extension not in allowed_extensions:
        msg = f"Invalid file extension. Must be one of {', '.join(sorted(allowed_extensions))}"
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )
    return file_extension


def _validate_file_size(size: float | None, max_file_size: float) -> None:
    if not size or size <= 0:
        msg = "File size is 0 or could not be determined."
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )
    if size > max_file_size:
        msg = f"File size exceeds the maximum size of {max_file_size / (1024**2)} MB"
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )


def upload_base_name(filename: str | None) -> str:
    """Return the base name of an uploaded file, whether the client sent a POSIX or a Windows path.

    A 400 rejects a missing file name, and a base name without a usable stem (e.g. ``..swc``,
    ``dir/.swc``), longer than a file name can be (``MAX_FILE_NAME_BYTES`` in UTF-8) or with an
    invisible or control character (``INVALID_FILE_NAME_CATEGORIES``).
    """
    base_name = re.split(r"[/\\]", filename or "")[-1]
    stem = PurePosixPath(base_name).stem
    if (
        not stem.strip()
        or stem.startswith(".")
        or len(base_name.encode()) > MAX_FILE_NAME_BYTES
        or any(_is_invalid_file_name_character(char) for char in base_name)
    ):
        msg = f"Invalid file name: {filename!r}"
        raise ApiError(
            message=msg,
            error_code=ApiErrorCode.INVALID_REQUEST,
            http_status_code=HTTPStatus.BAD_REQUEST,
        )
    return base_name


def _is_invalid_file_name_character(char: str) -> bool:
    return (
        unicodedata.category(char) in INVALID_FILE_NAME_CATEGORIES
        and char not in ALLOWED_FORMAT_CHARACTERS
    )


def save_upload_file(
    upload_file: UploadFile,
    output_dir: Path,
    *,
    output_stem: str,
    allowed_extensions: AbstractSet[str],
    force_lower_case: bool,
    max_file_size: int = MAX_FILE_SIZE,
) -> Path:
    """Validate the upload file and save it to the given directory.

    Args:
        upload_file: file uploaded by the user.
        output_dir: directory where to save the file.
        output_stem: stem of the output file (without extension).
        allowed_extensions: set of allowed file extensions (e.g. {".swc", ".h5", ".asc"}).
        force_lower_case: whether to convert the file extension to lower case before validating it.
        max_file_size: largest accepted upload, in bytes.
    """
    _validate_file_size(
        size=upload_file.size,
        max_file_size=max_file_size,
    )
    file_extension = _validate_file_extension(
        filename=upload_file.filename,
        allowed_extensions=allowed_extensions,
        force_lower_case=force_lower_case,
    )
    output_file = output_dir / f"{output_stem}{file_extension}"

    with output_file.open("wb") as f:
        shutil.copyfileobj(upload_file.file, f)

    return output_file


def create_zip_file(
    input_files: Iterable[Path],
    output_file: Path,
    *,
    delete_input: bool,
    stem: str | None = None,
) -> None:
    """Create a zip file from the given input files, optionally deleting them once consumed.

    Args:
        input_files: iterable of files to include in the zip file.
        output_file: path of the output zip file.
        delete_input: whether to delete the input files after adding them to the zip file.
        stem: stem of the files in the zip file, with their extensions; by default their names.
    """
    with zipfile.ZipFile(output_file, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for input_file in input_files:
            arcname = input_file.name if stem is None else f"{stem}{input_file.suffix}"
            zip_file.write(input_file, arcname=arcname)
            if delete_input:
                input_file.unlink()
