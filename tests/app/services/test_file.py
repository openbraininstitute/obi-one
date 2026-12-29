"""Unit tests for the file-service helpers (upload validation and zip creation)."""

import io
import zipfile
from http import HTTPStatus

import pytest
from fastapi import UploadFile

from app.errors import ApiError, ApiErrorCode
from app.services import file as test_module


def _detail_message(exc: ApiError) -> str:
    """The message of a 400 INVALID_REQUEST error, checking its code, status and empty details."""
    assert exc.error_code == ApiErrorCode.INVALID_REQUEST
    assert exc.http_status_code == HTTPStatus.BAD_REQUEST
    assert exc.details is None
    return exc.message


@pytest.fixture
def make_upload_file():
    def _make(filename: str, content: bytes) -> UploadFile:
        return UploadFile(filename=filename, file=io.BytesIO(content), size=len(content))

    return _make


def test_save_upload_file_with_output_stem(tmp_path, make_upload_file):
    upload = make_upload_file("input.SWC", b"morphology-bytes")
    output = test_module.save_upload_file(
        upload,
        tmp_path,
        output_stem="cell",
        allowed_extensions={".swc"},
        force_lower_case=True,
    )
    assert output == tmp_path / "cell.swc"
    assert output.read_bytes() == b"morphology-bytes"


def test_save_upload_file_rejects_disallowed_extension(tmp_path, make_upload_file):
    class ReverseOrderSet(set[str]):
        """A set iterating in reverse sorted order, whatever the hash seed."""

        def __iter__(self):
            return iter(sorted(set.__iter__(self), reverse=True))

    upload = make_upload_file("input.txt", b"data")
    with pytest.raises(ApiError) as exc:
        test_module.save_upload_file(
            upload,
            tmp_path,
            output_stem="cell",
            allowed_extensions=ReverseOrderSet({".swc", ".h5"}),
            force_lower_case=True,
        )
    assert exc.value.http_status_code == HTTPStatus.BAD_REQUEST
    assert _detail_message(exc.value) == "Invalid file extension. Must be one of .h5, .swc"


def test_save_upload_file_rejects_missing_filename(tmp_path, make_upload_file):
    upload = make_upload_file("x.swc", b"data")
    upload.filename = None
    with pytest.raises(ApiError) as exc:
        test_module.save_upload_file(
            upload,
            tmp_path,
            output_stem="cell",
            allowed_extensions={".swc"},
            force_lower_case=True,
        )
    assert _detail_message(exc.value) == "No filename provided"


def test_save_upload_file_rejects_empty_file(tmp_path, make_upload_file):
    upload = make_upload_file("input.swc", b"")
    with pytest.raises(ApiError) as exc:
        test_module.save_upload_file(
            upload,
            tmp_path,
            output_stem="cell",
            allowed_extensions={".swc"},
            force_lower_case=True,
        )
    assert "File size is 0" in _detail_message(exc.value)


def test_save_upload_file_rejects_file_over_given_max_size(tmp_path, make_upload_file):
    upload = make_upload_file("input.swc", b"12345")
    with pytest.raises(ApiError) as exc:
        test_module.save_upload_file(
            upload,
            tmp_path,
            output_stem="cell",
            allowed_extensions={".swc"},
            force_lower_case=True,
            max_file_size=4,
        )
    assert exc.value.http_status_code == HTTPStatus.BAD_REQUEST
    assert "exceeds the maximum size" in _detail_message(exc.value)
    assert not (tmp_path / "cell.swc").exists()


def test_save_upload_file_case_sensitive_extension_rejects_upper(tmp_path, make_upload_file):
    upload = make_upload_file("input.SWC", b"data")
    with pytest.raises(ApiError):
        test_module.save_upload_file(
            upload,
            tmp_path,
            output_stem="cell",
            allowed_extensions={".swc"},
            force_lower_case=False,
        )


def test_create_zip_file_with_all_inputs(tmp_path):
    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("aaa")
    b.write_text("bbb")
    out = tmp_path / "out.zip"

    test_module.create_zip_file([a, b], out, delete_input=False)

    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["a.txt", "b.txt"]
        assert zf.read("a.txt") == b"aaa"
    assert a.exists()
    assert b.exists()


def test_create_zip_file_names_the_files_with_the_given_stem(tmp_path):
    files = [tmp_path / "input.h5", tmp_path / "input.asc"]
    for path in files:
        path.write_text(path.suffix)
    out = tmp_path / "out.zip"

    test_module.create_zip_file(files, out, delete_input=False, stem="Cell 42")

    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["Cell 42.asc", "Cell 42.h5"]
        assert zf.read("Cell 42.asc") == b".asc"


def test_create_zip_file_delete_input_removes_source_files(tmp_path):
    a = tmp_path / "a.txt"
    a.write_text("aaa")
    out = tmp_path / "out.zip"

    test_module.create_zip_file([a], out, delete_input=True)

    assert out.exists()
    assert not a.exists()


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("cell.swc", "cell.swc"),
        ("dir/sub/cell.swc", "cell.swc"),
        ("C:\\dir\\cell.swc", "cell.swc"),
        ("a" * 251 + ".swc", "a" * 251 + ".swc"),
        ("é" * 125 + ".swc", "é" * 125 + ".swc"),  # 254 bytes in UTF-8
        ("cell", "cell"),
        # Persian for "cells", with the zero-width non-joiner the language needs.
        ("\u0633\u0644\u0648\u0644\u200c\u0647\u0627.swc",) * 2,
        ("cell\u200d.swc", "cell\u200d.swc"),  # a zero-width joiner
        ("ce ll.swc", "ce ll.swc"),
    ],
)
def test_upload_base_name(filename, expected):
    assert test_module.upload_base_name(filename) == expected


@pytest.mark.parametrize(
    "filename",
    [
        None,
        "",
        "dir/",
        "..swc",
        ".cell.swc",
        " .swc",
        "a" * 252 + ".swc",
        "é" * 126 + ".swc",
        "ce\x00ll.swc",
        "ce\nll.swc",
        "ce\x7fll.swc",
        "ce\u202ell.swc",  # right-to-left override
        "ce\u200ell.swc",  # left-to-right mark
        "ce\u200bll.swc",  # zero-width space
        "ce\u00adll.swc",  # soft hyphen
        "ce\u2028ll.swc",  # line separator
        "ce\u2029ll.swc",  # paragraph separator
    ],
)
def test_upload_base_name_rejects_unusable_names(filename):
    with pytest.raises(ApiError) as excinfo:
        test_module.upload_base_name(filename)

    assert excinfo.value.http_status_code == HTTPStatus.BAD_REQUEST
    assert _detail_message(excinfo.value) == f"Invalid file name: {filename!r}"
