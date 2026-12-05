"""Fetch direct git, path and URL dependencies without running their code."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .model import DirectSource, Pin
from .pypi import Index
from .sdist import SdistInfo, inspect_sdist, inspect_tree


class SourceError(Exception):
    """A direct source could not be fetched or read."""


GitRunner = Callable[[list[str], Path], str]


def _default_git(argv: list[str], cwd: Path) -> str:
    if shutil.which("git") is None:
        raise SourceError("git is not installed")
    environment = dict(os.environ)
    environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        completed = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=300,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SourceError(str(exc)) from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise SourceError(detail or f"git exited with status {completed.returncode}")
    return completed.stdout


def remove_tree(path: Path) -> None:
    """Delete a directory, including git's read-only object files on Windows."""

    def retry(function: Callable[..., object], target: str, _error: object) -> None:
        try:
            os.chmod(target, stat.S_IWRITE)
            function(target)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=retry)


def _last_segment(value: str) -> str:
    path = unquote(urlsplit(value).path)
    return path.rstrip("/").rsplit("/", 1)[-1]


def _is_full_commit(revision: str | None) -> bool:
    return bool(revision and re.fullmatch(r"[0-9a-fA-F]{40}", revision))


def _subdirectory(root: Path, subdirectory: str | None) -> Path:
    if not subdirectory:
        return root
    relative = subdirectory.replace("\\", "/").strip("/")
    target = (root / relative).resolve()
    base = root.resolve()
    if not target.is_relative_to(base):
        raise SourceError(f"subdirectory escapes the source: {subdirectory}")
    return target


def fetch_git(
    url: str,
    revision: str | None,
    dest: Path,
    *,
    run: GitRunner | None = None,
) -> str:
    """Check out a git revision into dest and return the commit."""

    runner: GitRunner = run if run is not None else _default_git
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    hooks = Path(tempfile.mkdtemp(prefix="canibuild-hooks-"))
    try:
        runner(["git", "init", "-q", str(dest)], dest.parent)
        runner(["git", "-C", str(dest), "remote", "add", "origin", url], dest.parent)

        wanted = revision or "HEAD"
        shallow = [
            "git",
            "-C",
            str(dest),
            "-c",
            f"core.hooksPath={hooks}",
            "fetch",
            "-q",
            "--depth",
            "1",
            "--no-tags",
            "origin",
            wanted,
        ]
        checkout = "FETCH_HEAD"
        try:
            runner(shallow, dest)
        except SourceError:
            if revision is None:
                raise
            runner(
                [
                    "git",
                    "-C",
                    str(dest),
                    "-c",
                    f"core.hooksPath={hooks}",
                    "fetch",
                    "-q",
                    "--no-tags",
                    "--filter=blob:none",
                    "origin",
                ],
                dest,
            )
            checkout = revision

        runner(
            [
                "git",
                "-C",
                str(dest),
                "-c",
                f"core.hooksPath={hooks}",
                "-c",
                "advice.detachedHead=false",
                "checkout",
                "-q",
                checkout,
            ],
            dest,
        )
        output = runner(["git", "-C", str(dest), "rev-parse", "HEAD"], dest)
        if output.strip():
            return output.strip().splitlines()[-1]
        return revision or "HEAD"
    finally:
        remove_tree(hooks)


class Sources:
    """Read direct sources into the same SdistInfo the rules use."""

    def __init__(
        self,
        index: Index,
        cache_dir: Path | None,
        *,
        git: GitRunner | None = None,
        base: Path,
    ) -> None:
        self._index = index
        self._cache_dir = cache_dir
        self._git = git
        self._base = base

    def info(self, pin: Pin) -> tuple[SdistInfo | None, str | None]:
        direct = pin.direct
        if direct is None:
            raise SourceError("no direct source")
        if direct.kind == "git":
            return self._git_info(direct)
        if direct.kind == "path":
            base = Path(pin.lockfile).resolve().parent if pin.lockfile else self._base
            return self._path_info(direct, base)
        if direct.kind == "url":
            return self._url_info(direct, pin.name)
        raise SourceError(f"unknown source kind: {direct.kind}")

    def _git_info(self, direct: DirectSource) -> tuple[SdistInfo | None, str | None]:
        url = direct.location
        revision = direct.revision
        cache: Path | None = None
        if _is_full_commit(revision) and self._cache_dir is not None:
            key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            cache = self._cache_dir / "git" / f"{key}-{revision}"
            if cache.is_dir():
                info = inspect_tree(_subdirectory(cache, direct.subdirectory))
                info.commit = revision
                return info, None
            cache.parent.mkdir(parents=True, exist_ok=True)

        # Check out into a temporary directory, so a failed fetch never leaves a
        # half-filled cache entry behind.
        temporary = Path(
            tempfile.mkdtemp(
                prefix="canibuild-git-", dir=str(cache.parent) if cache is not None else None
            )
        )
        try:
            dest = temporary / "repo"
            commit = fetch_git(url, revision, dest, run=self._git)
            info = inspect_tree(_subdirectory(dest, direct.subdirectory))
            info.commit = commit
            if cache is not None:
                try:
                    os.replace(dest, cache)
                except OSError:
                    pass  # another thread stored the same commit first
            return info, None
        finally:
            remove_tree(temporary)

    def _path_info(self, direct: DirectSource, base: Path) -> tuple[SdistInfo | None, str | None]:
        path = Path(direct.location)
        if not path.is_absolute():
            path = base / path
        path = path.resolve()
        if not path.exists():
            raise SourceError(f"path not found: {path}")
        if path.is_file():
            if path.name.lower().endswith(".whl"):
                return None, path.name
            return inspect_sdist(
                path.read_bytes(), path.name, subdirectory=direct.subdirectory
            ), None
        if path.is_dir():
            return inspect_tree(_subdirectory(path, direct.subdirectory)), None
        raise SourceError(f"path not found: {path}")

    def _url_info(self, direct: DirectSource, name: str) -> tuple[SdistInfo | None, str | None]:
        url = direct.location
        filename = _last_segment(url)
        if urlsplit(url).path.lower().endswith(".whl"):
            return None, filename
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        data = self._index.download(url, f"{key}-{filename}")
        info = inspect_sdist(data, filename, subdirectory=direct.subdirectory)
        return info, None
