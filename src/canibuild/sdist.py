"""Static inspection of source distributions without executing them."""

from __future__ import annotations

import importlib
import io
import re
import stat
import sys
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

if sys.version_info >= (3, 11):
    tomllib: Any = importlib.import_module("tomllib")
else:
    tomllib: Any = importlib.import_module("tomli")

MAX_FILE_SIZE = 512 * 1024
MAX_FILES = 400
MAX_PYTHON_DEPTH = 3
NATIVE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".pyx", ".f", ".f90", ".rs", ".cu"}


class SdistError(Exception):
    """The archive could not be read as a source distribution."""


@dataclass
class SdistInfo:
    filename: str
    pyproject: dict[str, Any] | None
    build_requires: list[str] | None
    build_backend: str | None
    files: dict[str, str]
    has_native_sources: bool

    @property
    def setup_py(self) -> str | None:
        return self.files.get("setup.py")


def _safe_relpath(name: str) -> str | None:
    name = name.replace("\\", "/")
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _archive_kind(filename: str) -> str | None:
    lower = filename.lower()
    if lower.endswith(".zip"):
        return "zip"
    if lower.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tar.xz", ".tar")):
        return "tar"
    return None


def _tar_entries(data: bytes) -> list[tuple[str, bytes | None]]:
    entries: list[tuple[str, bytes | None]] = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            path = _safe_relpath(member.name)
            if path is None:
                continue
            if member.size > MAX_FILE_SIZE:
                entries.append((path, None))
                continue
            stream = archive.extractfile(member)
            if stream is None:
                continue
            entries.append((path, stream.read()))
    return entries


def _zip_entries(data: bytes) -> list[tuple[str, bytes | None]]:
    entries: list[tuple[str, bytes | None]] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for item in archive.infolist():
            if item.is_dir():
                continue
            if stat.S_ISLNK(item.external_attr >> 16):
                continue
            path = _safe_relpath(item.filename)
            if path is None:
                continue
            if item.file_size > MAX_FILE_SIZE:
                entries.append((path, None))
                continue
            entries.append((path, archive.read(item)))
    return entries


def _read_entries(data: bytes, kind: str) -> list[tuple[str, bytes | None]]:
    if kind == "zip":
        return _zip_entries(data)
    return _tar_entries(data)


def _project_root(paths: list[str]) -> str:
    tops = {path.split("/", 1)[0] for path in paths}
    if len(tops) == 1 and all("/" in path for path in paths):
        return next(iter(tops))
    return ""


def _parse_pyproject(data: bytes | None) -> dict[str, Any] | None:
    if data is None:
        return None
    try:
        parsed = tomllib.loads(data.decode("utf-8", errors="replace"))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def inspect_sdist(data: bytes, filename: str) -> SdistInfo:
    """Read an sdist archive and extract the metadata the rules need."""

    first = _archive_kind(filename)
    order = [first] if first else []
    for kind in ("tar", "zip"):
        if kind not in order:
            order.append(kind)

    entries: list[tuple[str, bytes | None]] | None = None
    last_error: BaseException | None = None
    for kind in order:
        try:
            entries = _read_entries(data, kind)
        except (
            tarfile.TarError,
            zipfile.BadZipFile,
            OSError,
            EOFError,
            ValueError,
            RuntimeError,
        ) as exc:
            last_error = exc
            continue
        break
    if entries is None:
        raise SdistError(f"corrupt sdist: {filename}") from last_error

    root = _project_root([path for path, _ in entries])
    contents: dict[str, bytes | None] = {}
    for path, content in entries:
        if root:
            prefix = root + "/"
            if not path.startswith(prefix):
                continue
            path = path[len(prefix) :]
        contents[path] = content

    pyproject = _parse_pyproject(contents.get("pyproject.toml"))
    build_requires: list[str] | None = None
    build_backend: str | None = None
    if pyproject is not None:
        build_system = pyproject.get("build-system")
        if isinstance(build_system, dict):
            backend = build_system.get("build-backend")
            if isinstance(backend, str):
                build_backend = backend
            requires = build_system.get("requires")
            if isinstance(requires, list):
                build_requires = [str(item) for item in requires]

    files: dict[str, str] = {}
    for path, content in contents.items():
        is_script = path.endswith(".py") and path.count("/") <= MAX_PYTHON_DEPTH
        if not (is_script or path == "setup.cfg"):
            continue
        if content is None:
            continue
        if len(files) >= MAX_FILES:
            break
        files[path] = content.decode("utf-8", errors="replace")

    has_native_sources = any(
        PurePosixPath(path).suffix.lower() in NATIVE_SUFFIXES for path in contents
    ) or any(
        path.lower() in ("cmakelists.txt", "meson.build") and "/" not in path for path in contents
    )

    return SdistInfo(
        filename=filename,
        pyproject=pyproject,
        build_requires=build_requires,
        build_backend=build_backend,
        files=files,
        has_native_sources=has_native_sources,
    )
