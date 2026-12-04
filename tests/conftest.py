"""Shared helpers that build source distributions in memory."""

from __future__ import annotations

import io
import tarfile
import zipfile
from collections.abc import Callable

import pytest


def make_tar_gz(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in files.items():
            data = text.encode("utf-8")
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
    return buffer.getvalue()


def make_zip(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


@pytest.fixture(params=["tar.gz", "zip"])
def build_sdist(request: pytest.FixtureRequest) -> Callable[[dict[str, str]], tuple[bytes, str]]:
    def build(files: dict[str, str]) -> tuple[bytes, str]:
        if request.param == "zip":
            return make_zip(files), "pkg-1.0.zip"
        return make_tar_gz(files), "pkg-1.0.tar.gz"

    return build
