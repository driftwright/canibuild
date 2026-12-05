"""A small, cacheable client for the PyPI JSON API."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import __version__


class FetchError(Exception):
    """A file could not be fetched from the index."""


Fetcher = Callable[[str], bytes]


def urllib_fetcher(timeout: float = 30.0) -> Fetcher:
    """Return a fetcher that reads URLs with urllib."""

    user_agent = f"canibuild/{__version__} (+https://github.com/driftwright/canibuild)"

    def fetch(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": user_agent})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise FetchError(f"{url}: HTTP {exc.code}") from exc

    return fetch


def default_cache_dir() -> Path:
    """Return the platform cache directory used for downloaded files."""

    override = os.environ.get("CANIBUILD_CACHE_DIR")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA")
        base = Path(local) if local else Path.home() / "AppData" / "Local"
        return base / "canibuild" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "canibuild"
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "canibuild"


@dataclass(frozen=True)
class FileInfo:
    filename: str
    url: str
    packagetype: str
    yanked: bool = False
    requires_python: str | None = None


def _is_not_found(exc: BaseException) -> bool:
    return "HTTP 404" in str(exc)


def _file_info(item: dict[str, object]) -> FileInfo:
    requires_python = item.get("requires_python")
    return FileInfo(
        filename=str(item.get("filename", "")),
        url=str(item.get("url", "")),
        packagetype=str(item.get("packagetype", "")),
        yanked=bool(item.get("yanked", False)),
        requires_python=requires_python if isinstance(requires_python, str) else None,
    )


class Index:
    """Read release metadata from a PyPI-compatible JSON API."""

    def __init__(
        self,
        fetch: Fetcher | None = None,
        cache_dir: Path | None = None,
        base_url: str = "https://pypi.org/pypi",
    ) -> None:
        self._fetch = fetch or urllib_fetcher()
        self._cache_dir = cache_dir
        self._base_url = base_url.rstrip("/")
        self._lock = threading.Lock()
        self._releases: dict[str, dict[str, list[FileInfo]]] = {}
        self._requires: dict[tuple[str, str], tuple[str, ...] | None] = {}

    @property
    def cache_dir(self) -> Path | None:
        return self._cache_dir

    def releases(self, name: str) -> dict[str, list[FileInfo]]:
        """Return all files grouped by version, memoized per project name."""

        key = str(canonicalize_name(name))
        with self._lock:
            cached = self._releases.get(key)
            if cached is not None:
                return cached
            try:
                data = self._fetch(f"{self._base_url}/{key}/json")
            except FetchError as exc:
                if _is_not_found(exc):
                    result: dict[str, list[FileInfo]] = {}
                else:
                    raise
            else:
                payload = json.loads(data)
                raw = payload.get("releases") or {}
                result = {
                    str(version): [_file_info(item) for item in items or []]
                    for version, items in raw.items()
                }
            self._releases[key] = result
            return result

    def release_requires(self, name: str, version: str) -> tuple[str, ...] | None:
        """Return Requires-Dist for one release, or None if the index doesn't say.

        A missing or unreadable per-version document is None, not an error: callers
        then fall back to metadata already read from an sdist, or follow nothing.
        An empty tuple means the release is known to declare no dependencies.
        """

        key = (str(canonicalize_name(name)), version)
        with self._lock:
            if key in self._requires:
                return self._requires[key]
        result: tuple[str, ...] | None
        try:
            data = self._fetch(f"{self._base_url}/{key[0]}/{version}/json")
        except (FetchError, OSError):
            result = None
        else:
            try:
                payload = json.loads(data)
            except (ValueError, TypeError, UnicodeDecodeError):
                result = None
            else:
                info = payload.get("info") if isinstance(payload, dict) else None
                raw = info.get("requires_dist") if isinstance(info, dict) else None
                if raw is None:
                    result = None
                elif isinstance(raw, list):
                    result = tuple(str(item) for item in raw)
                else:
                    result = ()
        with self._lock:
            self._requires[key] = result
            return result

    def release_files(self, name: str, version: str) -> list[FileInfo]:
        """Return the files for one exact release."""

        key = str(canonicalize_name(name))
        releases = self.releases(key)
        if version in releases:
            return releases[version]
        # "1.26" and "1.26.0" are the same release; PyPI keys it by the uploaded spelling.
        try:
            wanted = Version(version)
        except InvalidVersion:
            wanted = None
        if wanted is not None:
            for key_version, files in releases.items():
                try:
                    if Version(key_version) == wanted:
                        return files
                except InvalidVersion:
                    continue
        try:
            data = self._fetch(f"{self._base_url}/{key}/{version}/json")
        except FetchError as exc:
            if _is_not_found(exc):
                return []
            raise
        payload = json.loads(data)
        return [_file_info(item) for item in payload.get("urls") or []]

    def versions(self, name: str, *, include_prereleases: bool = False) -> list[Version]:
        """Return usable versions, newest first."""

        releases = self.releases(name)
        result: list[Version] = []
        for version, files in releases.items():
            if not files or all(item.yanked for item in files):
                continue
            try:
                parsed = Version(version)
            except InvalidVersion:
                continue
            if parsed.is_prerelease and not include_prereleases:
                continue
            result.append(parsed)
        result.sort(reverse=True)
        return result

    def download(self, url: str, filename: str) -> bytes:
        """Download a file, reusing the on-disk cache when enabled."""

        target: Path | None = None
        if self._cache_dir is not None:
            target = self._cache_dir / "files" / filename
            if target.exists():
                return target.read_bytes()
        data = self._fetch(url)
        if target is not None:
            target.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                dir=str(target.parent), prefix=target.name + ".", suffix=".tmp"
            )
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(data)
                os.replace(temporary, target)
            except BaseException:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        return data
