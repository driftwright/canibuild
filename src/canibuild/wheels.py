"""Compiled modules in a release's wheels, to compare with what a source build installed."""

from __future__ import annotations

import io
import os
import re
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path

from packaging.tags import Tag
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

from . import __version__
from .pypi import FetchError, FileInfo, Index
from .target import Target, _current_platform, _platform_tags

_EXTENSION = re.compile(r"^(?P<stem>[A-Za-z_][A-Za-z0-9_]*)(?:\.[^/]*)?\.(?:so|pyd)$")
# Shared libraries that auditwheel, delocate or delvewheel bundle next to the package.
_BUNDLED = re.compile(r"(?:\.libs|\.dylibs|\.data)$|\.dist-info$")

# (package, version) -> (wheel filename, its compiled modules), or None.
Reference = Callable[[str, str], "tuple[str, frozenset[str]] | None"]


def extension_modules(paths: Iterable[str]) -> frozenset[str]:
    """Dotted names of the extension modules among wheel or RECORD paths.

    "PIL/_imaging.cpython-313-x86_64-linux-gnu.so" -> "PIL._imaging".
    """
    modules: set[str] = set()
    for path in paths:
        parts = path.replace("\\", "/").split("/")
        if any(part in {"", ".", ".."} or _BUNDLED.search(part) for part in parts[:-1]):
            continue
        match = _EXTENSION.match(parts[-1])
        if match is None:
            continue
        modules.add(".".join([*parts[:-1], match.group("stem")]))
    return frozenset(modules)


def _cpython_rank(tag: Tag, free_threaded: bool) -> tuple[int, int] | None:
    """How well a wheel tag stands in for a CPython build, higher is better."""
    match = re.fullmatch(r"cp3(\d+)", tag.interpreter)
    if match is None:
        return None
    if tag.abi == "none":
        return None
    matches_threading = tag.abi.endswith("t") == free_threaded
    return (1 if matches_threading else 0, int(match.group(1)))


def pick_wheel(
    files: list[FileInfo], target: Target, platform: str | None = None
) -> FileInfo | None:
    """The compiled wheel closest to a build on this machine for ``target``.

    It must be for this machine's platform; among those, prefer the same free-threading
    and then the newest CPython.
    """
    platforms = set(_platform_tags(platform or _current_platform()))
    best: tuple[tuple[int, int], FileInfo] | None = None
    for item in files:
        if item.packagetype != "bdist_wheel" or item.yanked:
            continue
        try:
            _, _, _, tags = parse_wheel_filename(item.filename)
        except (InvalidWheelFilename, ValueError):
            continue
        ranks = [
            rank
            for tag in tags
            if tag.platform in platforms
            and (rank := _cpython_rank(tag, target.free_threaded)) is not None
        ]
        if not ranks:
            continue
        rank = max(ranks)
        if best is None or rank > best[0]:
            best = (rank, item)
    return None if best is None else best[1]


class _RemoteFile(io.RawIOBase):
    """A read-only, seekable view of a URL, read with HTTP range requests."""

    def __init__(self, url: str, timeout: float) -> None:
        self._url = url
        self._timeout = timeout
        self._position = 0
        self._agent = f"canibuild/{__version__} (+https://github.com/driftwright/canibuild)"
        self._size = int(self._request(0, 0)[1])

    def _request(self, start: int, end: int) -> tuple[bytes, str]:
        request = urllib.request.Request(
            self._url, headers={"User-Agent": self._agent, "Range": f"bytes={start}-{end}"}
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                if response.status != 206:
                    raise FetchError(f"{self._url}: range requests not supported")
                total = response.headers.get("Content-Range", "").rpartition("/")[2]
                return response.read(), total
        except urllib.error.URLError as exc:
            raise FetchError(f"{self._url}: {exc}") from exc

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        self._position = base + offset
        return self._position

    def tell(self) -> int:
        return self._position

    def readinto(self, buffer: bytearray | memoryview) -> int:  # type: ignore[override]
        if self._position >= self._size or len(buffer) == 0:
            return 0
        end = min(self._size, self._position + len(buffer)) - 1
        data, _ = self._request(self._position, end)
        buffer[: len(data)] = data
        self._position += len(data)
        return len(data)


def remote_names(url: str, timeout: float = 30.0) -> list[str]:
    """File names in a remote wheel, reading only its zip directory."""
    raw = _RemoteFile(url, timeout)
    with zipfile.ZipFile(io.BufferedReader(raw, buffer_size=256 * 1024)) as archive:
        return archive.namelist()


def _cached_names(
    cache_dir: Path | None, filename: str, url: str, names: Callable[[str], list[str]]
) -> list[str]:
    """A wheel's file names, kept in the cache: files on an index never change."""
    if cache_dir is None or "/" in filename or filename.startswith("."):
        return names(url)
    path = cache_dir / "wheel-files" / f"{filename}.txt"
    try:
        return path.read_text(encoding="utf-8").splitlines()
    except OSError:
        pass
    found = names(url)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("".join(f"{name}\n" for name in found))
        os.replace(temporary, path)
    except OSError:
        pass  # A read-only cache only costs another fetch next time.
    return found


def index_reference(
    index: Index,
    target: Target,
    names: Callable[[str], list[str]] = remote_names,
) -> Reference:
    """Look up the reference wheel of a release on ``index``, for --verify.

    File lists are cached in the index's cache directory, when it has one.
    """

    def reference(package: str, version: str) -> tuple[str, frozenset[str]] | None:
        try:
            wheel = pick_wheel(index.release_files(package, version), target)
            if wheel is None:
                return None
            listed = _cached_names(index.cache_dir, wheel.filename, wheel.url, names)
            return wheel.filename, extension_modules(listed)
        except (FetchError, OSError, zipfile.BadZipFile, ValueError):
            return None

    return reference
