"""Read pins and artifacts from uv, poetry, pylock and requirements lockfiles."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from packaging.markers import Marker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .model import Artifact, BuildPolicy, DirectSource, Pin

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on Python 3.10
    import tomli as tomllib  # type: ignore[import-not-found]


class LockfileError(Exception):
    """A lockfile could not be read or understood."""


_UV_SOURCES = {
    "registry": "registry",
    "editable": "editable",
    "virtual": "virtual",
    "git": "git",
    "path": "path",
    "directory": "path",
    "url": "url",
}

_NAME_AT_URL = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?"
    r"\s*@\s*(?P<url>[^\s;]+)(?:\s*;\s*(?P<marker>.+))?$"
)

_OPTION_NAMES = {
    "-c",
    "--constraint",
    "--index-url",
    "--extra-index-url",
    "-i",
    "--find-links",
    "-f",
    "--trusted-host",
    "--prefer-binary",
    "--only-binary",
    "--no-binary",
    "--pre",
    "--hash",
}


def detect_format(path: Path) -> str:
    """Return the lockfile format indicated by a path's name."""
    name = path.name.lower()
    if name == "uv.lock" or name.endswith(".uv.lock"):
        return "uv.lock"
    if name == "poetry.lock" or name.endswith(".poetry.lock"):
        return "poetry.lock"
    if name == "pylock.toml" or (name.startswith("pylock.") and name.endswith(".toml")):
        return "pylock"
    return "requirements"


def requires_python(path: Path) -> str | None:
    """Return the lockfile's requires-python, if it has one that PEP 440 can express.

    uv.lock and pylock.toml store this as ``requires-python``. poetry.lock stores
    Poetry's ``metadata.python-versions`` constraint; caret and tilde forms are
    converted when possible. Unions with ``||`` are not.
    """
    path = Path(path)
    format_name = detect_format(path)
    if format_name == "requirements":
        return None
    data = _load_toml(path)
    if format_name == "poetry.lock":
        return _poetry_requires_python(data)
    value = data.get("requires-python")
    return value if isinstance(value, str) else None


def load(path: Path, env: dict[str, str] | None = None) -> list[Pin]:
    """Read a lockfile, dropping pins that do not apply to ``env`` when given."""
    path = Path(path)
    format_name = detect_format(path)
    if format_name == "uv.lock":
        return _load_uv(path, env)
    if format_name == "poetry.lock":
        return _load_poetry(path, env)
    if format_name == "pylock":
        return _load_pylock(path, env)
    return _load_requirements(path, env, [])


class _PolicyState:
    """Mutable form of BuildPolicy while reading settings in order."""

    def __init__(self) -> None:
        self.no_binary_all = False
        self.no_binary: set[str] = set()
        self.no_build_all = False
        self.no_build: set[str] = set()
        self.origins: list[str] = []

    def signature(self) -> tuple[bool, frozenset[str], bool, frozenset[str]]:
        return (
            self.no_binary_all,
            frozenset(self.no_binary),
            self.no_build_all,
            frozenset(self.no_build),
        )

    def add_origin(self, origin: str) -> None:
        if origin not in self.origins:
            self.origins.append(origin)

    def build(self) -> BuildPolicy:
        return BuildPolicy(
            no_binary_all=self.no_binary_all,
            no_binary=frozenset(self.no_binary),
            no_build_all=self.no_build_all,
            no_build=frozenset(self.no_build),
            origins=tuple(self.origins),
        )

    def set_option(self, option: str, value: str) -> None:
        for item in value.split(","):
            name = item.strip()
            if not name:
                continue
            lowered = name.lower()
            if option == "no-binary":
                if lowered == ":all:":
                    self.no_binary_all = True
                elif lowered == ":none:":
                    self.no_binary_all = False
                    self.no_binary.clear()
                else:
                    key = str(canonicalize_name(name))
                    self.no_binary.add(key)
                    self.no_build.discard(key)
            else:
                if lowered == ":all:":
                    self.no_build_all = True
                elif lowered == ":none:":
                    self.no_build_all = False
                    self.no_build.clear()
                else:
                    key = str(canonicalize_name(name))
                    self.no_build.add(key)
                    self.no_binary.discard(key)


def _string_values(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def _apply_uv_policy(table: dict[str, object], origin: str, state: _PolicyState) -> None:
    before = state.signature()
    if table.get("no-binary") is True:
        state.no_binary_all = True
    for name in _string_values(table.get("no-binary-package")):
        state.no_binary.add(str(canonicalize_name(name)))
    if table.get("no-build") is True:
        state.no_build_all = True
    for name in _string_values(table.get("no-build-package")):
        state.no_build.add(str(canonicalize_name(name)))
    if state.signature() != before:
        state.add_origin(origin)


def _apply_pip_policy(table: dict[str, object], origin: str, state: _PolicyState) -> None:
    before = state.signature()
    for key, value in table.items():
        if key == "no-binary":
            for item in _string_values(value):
                state.set_option("no-binary", item)
        elif key == "only-binary":
            for item in _string_values(value):
                state.set_option("only-binary", item)
        elif key == "no-build" and value is True:
            state.no_build_all = True
    if state.signature() != before:
        state.add_origin(origin)


def _read_policy_tomls(directory: Path, *, uv_lock: bool, state: _PolicyState) -> None:
    pyproject = directory / "pyproject.toml"
    if pyproject.exists():
        data = _load_toml(pyproject)
        tool = data.get("tool")
        table = tool.get("uv") if isinstance(tool, dict) else None
        if isinstance(table, dict):
            if uv_lock:
                _apply_uv_policy(table, "pyproject.toml [tool.uv]", state)
            else:
                pip = table.get("pip")
                if isinstance(pip, dict):
                    _apply_pip_policy(pip, "pyproject.toml [tool.uv.pip]", state)
    uv_toml = directory / "uv.toml"
    if uv_toml.exists():
        data = _load_toml(uv_toml)
        if uv_lock:
            _apply_uv_policy(data, "uv.toml", state)
        else:
            pip = data.get("pip")
            if isinstance(pip, dict):
                _apply_pip_policy(pip, "uv.toml [pip]", state)


def build_policy(path: Path) -> BuildPolicy:
    """Read the no-binary and no-build settings that apply to a lockfile.

    uv.lock reads ``[tool.uv]`` in pyproject.toml and the top level of uv.toml.
    pylock and requirements read ``[tool.uv.pip]`` / ``[pip]``. Requirements files
    add their own ``--no-binary`` / ``--only-binary`` options, including included
    files, in file order. poetry.lock has no equivalent settings, so the policy
    is empty unless the CLI adds one. Precedence is handled by BuildPolicy itself:
    an explicit package beats the opposite ``:all:`` setting.
    """
    path = Path(path)
    state = _PolicyState()
    format_name = detect_format(path)
    if format_name != "poetry.lock":
        _read_policy_tomls(path.parent, uv_lock=format_name == "uv.lock", state=state)
    if format_name == "requirements":
        _read_requirements_policy(path, state, [])
    return state.build()


def _load_toml(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise LockfileError(f"{path}: invalid TOML: {exc}") from exc
    return data


def _last_segment(value: str) -> str:
    text = value.strip()
    if "://" in text or text.startswith("file:"):
        text = unquote(urlsplit(text).path)
    text = text.replace("\\", "/").rstrip("/")
    return text.rsplit("/", 1)[-1]


def _strip_extras(name: str) -> str:
    return name.split("[", 1)[0]


def _file_url_to_path(value: str) -> str:
    split = urlsplit(value)
    path = unquote(split.path)
    if split.netloc and split.netloc not in {"", "localhost"}:
        path = f"//{split.netloc}{path}"
    if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return path


def _parse_git(value: str) -> tuple[str, str | None, str | None]:
    """Split a git reference into location, revision and subdirectory."""

    text = value[4:] if value.lower().startswith("git+") else value
    base, _, fragment = text.partition("#")
    split = urlsplit(base)
    query = parse_qs(split.query)
    subdirectory = query.get("subdirectory", [None])[0]
    slash = split.path.rfind("/")
    at = split.path.rfind("@")
    revision: str | None = None
    if at > slash:
        revision = split.path[at + 1 :] or None
        path = split.path[:at]
    else:
        path = split.path
    location = urlunsplit((split.scheme, split.netloc, path, "", ""))
    if subdirectory is None and fragment:
        fragment_query = parse_qs(fragment)
        subdirectory = fragment_query.get("subdirectory", [None])[0]
    if fragment and "=" not in fragment:
        revision = fragment
    if revision is None:
        revision = query.get("rev", [None])[0]
    return location, revision, subdirectory


def _parse_url_reference(value: str) -> tuple[str, str | None]:
    """Split an archive URL into a location without subdirectory and that subdirectory."""

    base, _, fragment = value.partition("#")
    split = urlsplit(base)
    subdirectory = None
    kept: list[tuple[str, str]] = []
    for key, item in parse_qsl(split.query, keep_blank_values=True):
        if key == "subdirectory":
            subdirectory = item
        else:
            kept.append((key, item))
    if subdirectory is None and fragment:
        for key, item in parse_qsl(fragment, keep_blank_values=True):
            if key == "subdirectory":
                subdirectory = item
    location = urlunsplit((split.scheme, split.netloc, split.path, urlencode(kept, doseq=True), ""))
    return location, subdirectory


def _direct_from_reference(value: str) -> DirectSource | None:
    text = value.strip()
    lowered = text.lower()
    if lowered.startswith(("git+", "hg+", "svn+", "bzr+")):
        if not lowered.startswith("git+"):
            return None
        location, revision, subdirectory = _parse_git(text)
        return DirectSource("git", location, revision, subdirectory)
    if lowered.startswith("file:"):
        return DirectSource("path", _file_url_to_path(text))
    if lowered.startswith(("http://", "https://", "ftp://")):
        location, subdirectory = _parse_url_reference(text)
        return DirectSource("url", location, subdirectory=subdirectory)
    if _looks_like_local_path(text):
        return DirectSource("path", text)
    return None


def _egg_name(reference: str) -> str | None:
    if "#" not in reference:
        return None
    values = parse_qs(reference.split("#", 1)[1]).get("egg")
    if not values:
        return None
    return _strip_extras(values[0])


def _reference_name(reference: str) -> str:
    egg = _egg_name(reference)
    if egg:
        return egg
    raw = reference.split("#", 1)[0]
    if raw.lower().startswith("git+"):
        raw = _parse_git(raw)[0]
    if "://" in raw or raw.startswith("file:"):
        path = unquote(urlsplit(raw).path)
    else:
        path = raw
    path = path.replace("\\", "/").rstrip("/")
    name = path.rsplit("/", 1)[-1]
    if name.endswith(".git"):
        name = name[:-4]
    if name in {"", ".", ".."} and "://" not in raw:
        return Path(raw).resolve().name
    return name or raw or reference


def _looks_like_local_path(value: str) -> bool:
    lowered = value.lower()
    if lowered.startswith(("http://", "https://", "ftp://", "git://")):
        return False
    if lowered.startswith(("git+", "hg+", "svn+", "bzr+")):
        return False
    if lowered.startswith(("file://", "./", "../", "/", "~/", ".\\", "..\\")):
        return True
    if re.match(r"^[A-Za-z]:[\\/]", value):
        return True
    return "/" in value or "\\" in value


def _looks_like_reference(value: str) -> bool:
    lowered = value.lower()
    if lowered.startswith(
        ("http://", "https://", "ftp://", "file://", "git://", "git+", "hg+", "svn+", "bzr+")
    ):
        return True
    return _looks_like_local_path(value)


def _classify_reference(value: str) -> str:
    lowered = value.lower()
    if lowered.startswith(("git+", "hg+", "svn+", "bzr+")):
        return "git"
    if _looks_like_local_path(value):
        return "path"
    return "url"


def _keep_marker(marker: str | None, env: dict[str, str] | None) -> bool:
    if not marker or env is None:
        return True
    if re.search(r"\b(extra|group)\b", marker):
        return True
    try:
        return bool(Marker(marker).evaluate(environment=env))
    except Exception:
        return True


def _uv_source(package: dict[str, object]) -> str:
    source = package.get("source")
    if not isinstance(source, dict):
        return "registry"
    for key, kind in _UV_SOURCES.items():
        if key in source:
            return kind
    return "registry"


def _uv_direct(package: dict[str, object]) -> DirectSource | None:
    source = package.get("source")
    if not isinstance(source, dict):
        return None
    git = source.get("git")
    if isinstance(git, str):
        location, revision, subdirectory = _parse_git(git)
        return DirectSource("git", location, revision, subdirectory)
    for key in ("path", "directory", "editable"):
        value = source.get(key)
        if isinstance(value, str):
            if value.replace("\\", "/").rstrip("/") == ".":
                return None
            return DirectSource("path", value)
    url = source.get("url")
    if isinstance(url, str):
        location, subdirectory = _parse_url_reference(url)
        return DirectSource("url", location, subdirectory=subdirectory)
    return None


def _uv_is_root(package: dict[str, object]) -> bool:
    source = package.get("source")
    if not isinstance(source, dict):
        return False
    if "editable" in source or "virtual" in source:
        return True
    for key in ("path", "directory"):
        if key in source and str(source[key]).replace("\\", "/").rstrip("/") == ".":
            return True
    return False


def _uv_artifact(entry: dict[str, object]) -> Artifact | None:
    url = entry.get("url")
    if isinstance(url, str):
        return Artifact(filename=_last_segment(url), url=url)
    path = entry.get("path")
    if isinstance(path, str):
        return Artifact(filename=_last_segment(path), url=None)
    filename = entry.get("filename")
    if isinstance(filename, str):
        return Artifact(filename=filename, url=None)
    return None


def _uv_pin(package: dict[str, object], path: Path) -> Pin:
    source = _uv_source(package)
    name = str(package.get("name", ""))
    version = package.get("version")
    wheels: tuple[Artifact, ...] | None = None
    sdist: Artifact | None = None
    if source == "registry":
        raw_wheels = package.get("wheels")
        artifacts: list[Artifact] = []
        if isinstance(raw_wheels, list):
            for entry in raw_wheels:
                if isinstance(entry, dict):
                    artifact = _uv_artifact(entry)
                    if artifact is not None:
                        artifacts.append(artifact)
        wheels = tuple(artifacts)
        raw_sdist = package.get("sdist")
        if isinstance(raw_sdist, dict):
            sdist = _uv_artifact(raw_sdist)
    marker = package.get("marker")
    return Pin(
        name=name,
        version=str(version) if version is not None else None,
        source=source,
        wheels=wheels,
        sdist=sdist,
        marker=str(marker) if marker is not None else None,
        lockfile=str(path),
        direct=_uv_direct(package),
    )


def _uv_dependency_lists(package: dict[str, object]) -> list[list[object]]:
    lists: list[list[object]] = []
    dependencies = package.get("dependencies")
    if isinstance(dependencies, list):
        lists.append(dependencies)
    for key in ("optional-dependencies", "dev-dependencies"):
        groups = package.get(key)
        if isinstance(groups, list):
            lists.append(groups)
        elif isinstance(groups, dict):
            for group in groups.values():
                if isinstance(group, list):
                    lists.append(group)
    return lists


def _uv_source_key(source: object) -> object:
    if isinstance(source, dict):
        for key in _UV_SOURCES:
            if key in source:
                return _UV_SOURCES[key]
    return source


def _uv_source_matches(package_source: object, edge_source: object) -> bool:
    if isinstance(edge_source, dict):
        return package_source == edge_source
    return _uv_source_key(package_source) == edge_source


def _load_uv(path: Path, env: dict[str, str] | None) -> list[Pin]:
    data = _load_toml(path)
    if "package" not in data:
        if not data:
            return []
        raise LockfileError(f"{path}: missing the [[package]] table")
    raw_packages = data["package"]
    if not isinstance(raw_packages, list):
        raise LockfileError(f"{path}: the package entry must be an array of tables")
    packages = [package for package in raw_packages if isinstance(package, dict)]
    pins = [_uv_pin(package, path) for package in packages]
    if env is None:
        return pins

    index: dict[str, list[int]] = {}
    for position, package in enumerate(packages):
        name = str(package.get("name", ""))
        index.setdefault(str(canonicalize_name(name)), []).append(position)

    roots = [position for position, package in enumerate(packages) if _uv_is_root(package)]
    if not roots:
        return pins

    def targets(edge: dict[str, object]) -> list[int]:
        name = edge.get("name")
        if not isinstance(name, str):
            return []
        candidates = index.get(str(canonicalize_name(name)), [])
        version = edge.get("version")
        if version is not None:
            candidates = [i for i in candidates if packages[i].get("version") == version]
        source = edge.get("source")
        if source is not None:
            candidates = [
                i for i in candidates if _uv_source_matches(packages[i].get("source"), source)
            ]
        return candidates

    reachable: set[int] = set()
    pending = list(roots)
    while pending:
        position = pending.pop()
        if position in reachable:
            continue
        reachable.add(position)
        package = packages[position]
        for dependency_list in _uv_dependency_lists(package):
            for edge in dependency_list:
                if not isinstance(edge, dict):
                    continue
                marker = edge.get("marker")
                if isinstance(marker, str) and not _keep_marker(marker, env):
                    continue
                pending.extend(targets(edge))

    return [pin for position, pin in enumerate(pins) if position in reachable]


def _pylock_source(package: dict[str, object]) -> str:
    # PEP 751 puts vcs, directory and archive tables directly on the package.
    if isinstance(package.get("vcs"), dict):
        return "git"
    directory = package.get("directory")
    if isinstance(directory, dict):
        return "editable" if directory.get("editable") else "path"
    if isinstance(package.get("archive"), dict):
        return "url"
    return "registry"


def _optional_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _pylock_direct(package: dict[str, object]) -> DirectSource | None:
    vcs = package.get("vcs")
    if isinstance(vcs, dict):
        if str(vcs.get("type", "")).lower() != "git":
            return None
        url = vcs.get("url")
        if not isinstance(url, str):
            return None
        location = url[4:] if url.lower().startswith("git+") else url
        revision = _optional_text(vcs.get("commit-id")) or _optional_text(
            vcs.get("requested-revision")
        )
        return DirectSource(
            "git",
            location,
            revision,
            _optional_text(vcs.get("subdirectory")),
        )
    directory = package.get("directory")
    if isinstance(directory, dict):
        path = directory.get("path")
        if not isinstance(path, str):
            return None
        if directory.get("editable") and path.replace("\\", "/").rstrip("/") == ".":
            return None
        return DirectSource(
            "path",
            path,
            subdirectory=_optional_text(directory.get("subdirectory")),
        )
    archive = package.get("archive")
    if isinstance(archive, dict):
        subdirectory = _optional_text(archive.get("subdirectory"))
        url = archive.get("url")
        if isinstance(url, str):
            location, embedded = _parse_url_reference(url)
            return DirectSource("url", location, subdirectory=subdirectory or embedded)
        path = archive.get("path")
        if isinstance(path, str):
            return DirectSource("path", path, subdirectory=subdirectory)
    return None


def _pylock_artifact(entry: dict[str, object]) -> Artifact | None:
    url = entry.get("url")
    path = entry.get("path")
    name = entry.get("name")
    filename = str(name) if isinstance(name, str) else None
    if filename is None:
        reference = url if isinstance(url, str) else path
        if not isinstance(reference, str):
            return None
        filename = _last_segment(reference)
    return Artifact(filename=filename, url=str(url) if isinstance(url, str) else None)


def _load_pylock(path: Path, env: dict[str, str] | None) -> list[Pin]:
    data = _load_toml(path)
    lock_version = data.get("lock-version")
    if not isinstance(lock_version, str) or not lock_version.startswith("1."):
        raise LockfileError(f"{path}: unsupported lock-version {lock_version!r}; expected 1.x")
    raw_packages = data.get("packages", [])
    if not isinstance(raw_packages, list):
        raise LockfileError(f"{path}: the packages entry must be an array of tables")

    pins: list[Pin] = []
    for raw_package in raw_packages:
        if not isinstance(raw_package, dict):
            continue
        marker = raw_package.get("marker")
        marker_text = str(marker) if marker is not None else None
        if not _keep_marker(marker_text, env):
            continue
        source = _pylock_source(raw_package)
        version = raw_package.get("version")
        wheels: tuple[Artifact, ...] | None = None
        raw_wheels = raw_package.get("wheels")
        if isinstance(raw_wheels, list):
            artifacts: list[Artifact] = []
            for entry in raw_wheels:
                if isinstance(entry, dict):
                    artifact = _pylock_artifact(entry)
                    if artifact is not None:
                        artifacts.append(artifact)
            wheels = tuple(artifacts)
        elif source == "registry":
            wheels = ()
        sdist = None
        raw_sdist = raw_package.get("sdist")
        if isinstance(raw_sdist, dict):
            sdist = _pylock_artifact(raw_sdist)
        pins.append(
            Pin(
                name=str(raw_package.get("name", "")),
                version=str(version) if version is not None else None,
                source=source,
                wheels=wheels,
                sdist=sdist,
                marker=marker_text,
                lockfile=str(path),
                direct=_pylock_direct(raw_package),
            )
        )
    return pins


def _poetry_lock_supported(value: object) -> bool:
    """Return whether *value* is a Poetry lock-version this reader understands."""

    if not isinstance(value, str):
        return False
    try:
        version = Version(value)
    except InvalidVersion:
        return False
    return version.major in {1, 2}


def poetry_constraint_to_specifiers(value: str) -> str | None:
    """Convert a Poetry version constraint to a PEP 440 specifier string.

    Handles already-valid PEP 440, ``*`` (no constraint), caret (``^1.2``),
    tilde (``~1.2``), and a bare version (which Poetry treats as caret).
    Comma-separated clauses are AND-ed. Unions with ``||`` are not converted.
    """

    text = value.strip()
    if not text or text == "*":
        return None
    if "||" in text:
        return None
    parts: list[str] = []
    for raw_clause in text.split(","):
        clause = raw_clause.strip()
        if not clause or clause == "*":
            continue
        converted = _poetry_clause_to_specifier(clause)
        if converted is None:
            return None
        parts.append(converted)
    if not parts:
        return None
    combined = ",".join(parts)
    try:
        SpecifierSet(combined)
    except InvalidSpecifier:
        return None
    return combined


def _poetry_clause_to_specifier(clause: str) -> str | None:
    text = clause.strip()
    if text.startswith("^"):
        return _poetry_caret(text[1:].strip())
    if text.startswith("~") and not text.startswith("~="):
        return _poetry_tilde(text[1:].strip())
    if text.startswith("=") and not text.startswith("==") and not text.startswith("==="):
        version = text[1:].strip()
        if not version:
            return None
        return f"=={version}"
    for prefix in ("===", "==", "!=", "<=", ">=", "~=", "<", ">"):
        if text.startswith(prefix):
            try:
                SpecifierSet(text)
            except InvalidSpecifier:
                return None
            return text
    if re.match(r"^\d", text):
        return _poetry_caret(text)
    return None


def _poetry_caret(version: str) -> str | None:
    try:
        parsed = Version(version)
    except InvalidVersion:
        return None
    if parsed.epoch != 0:
        return None
    release = parsed.release + (0, 0, 0)
    major, minor, patch = release[0], release[1], release[2]
    if major > 0:
        upper = f"{major + 1}.0.0"
    elif minor > 0:
        upper = f"0.{minor + 1}.0"
    else:
        upper = f"0.0.{patch + 1}"
    return f">={version},<{upper}"


def _poetry_tilde(version: str) -> str | None:
    match = re.match(r"^(\d+)(?:\.(\d+))?(?:\.\d+)?", version)
    if not match:
        return None
    try:
        Version(version)
    except InvalidVersion:
        return None
    major = int(match.group(1))
    if match.group(2) is None:
        return f">={version},<{major + 1}.0.0"
    minor = int(match.group(2))
    return f">={version},<{major}.{minor + 1}.0"


def _poetry_requires_python(data: dict[str, object]) -> str | None:
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        return None
    value = metadata.get("python-versions")
    if not isinstance(value, str):
        return None
    return poetry_constraint_to_specifiers(value)


def _poetry_python_applies(constraint: object, env: dict[str, str] | None) -> bool:
    if not isinstance(constraint, str) or env is None:
        return True
    spec = poetry_constraint_to_specifiers(constraint)
    if spec is None:
        return True
    version = env.get("python_full_version") or env.get("python_version")
    if not version:
        return True
    try:
        return SpecifierSet(spec).contains(version, prereleases=True)
    except InvalidSpecifier:
        return True


def _poetry_raw_markers(package: dict[str, object]) -> object:
    """Return the marker field Poetry wrote for this package.

    Poetry 1.1 and 2.x use ``markers`` (a string, or a 2.1 table of per-group
    markers). Poetry 1.0 writes a singular ``marker`` string instead.
    """
    if "markers" in package:
        return package["markers"]
    return package.get("marker")


def _poetry_keep_markers(markers: object, env: dict[str, str] | None) -> bool:
    """Keep a package if any of its (possibly per-group) markers apply."""

    if env is None:
        return True
    if markers is None:
        return True
    if isinstance(markers, str):
        if markers.strip() in {"", "*"}:
            return True
        return _keep_marker(markers, env)
    if isinstance(markers, dict):
        if not markers:
            return True
        texts = [value for value in markers.values() if isinstance(value, str)]
        if not texts:
            return True
        return any(value.strip() in {"", "*"} or _keep_marker(value, env) for value in texts)
    return True


def _poetry_source(package: dict[str, object]) -> str:
    source = package.get("source")
    if not isinstance(source, dict):
        return "registry"
    kind = source.get("type")
    if not isinstance(kind, str):
        return "registry"
    lowered = kind.lower()
    if lowered in {"legacy", "pypi"}:
        return "registry"
    if lowered == "directory":
        return "editable" if package.get("develop") else "path"
    if lowered == "file":
        return "path"
    if lowered == "git":
        return "git"
    if lowered == "url":
        return "url"
    return lowered


def _poetry_direct(package: dict[str, object]) -> DirectSource | None:
    source = package.get("source")
    if not isinstance(source, dict):
        return None
    kind = source.get("type")
    url = source.get("url")
    if not isinstance(kind, str) or not isinstance(url, str) or not url:
        return None
    lowered = kind.lower()
    subdirectory = _optional_text(source.get("subdirectory"))
    if lowered == "git":
        revision = _optional_text(source.get("resolved_reference")) or _optional_text(
            source.get("reference")
        )
        location = url[4:] if url.lower().startswith("git+") else url
        return DirectSource("git", location, revision, subdirectory)
    if lowered == "directory":
        if package.get("develop") and url.replace("\\", "/").rstrip("/") == ".":
            return None
        return DirectSource("path", url, subdirectory=subdirectory)
    if lowered == "file":
        return DirectSource("path", url, subdirectory=subdirectory)
    if lowered == "url":
        location, embedded = _parse_url_reference(url)
        return DirectSource("url", location, subdirectory=subdirectory or embedded)
    return None


def _poetry_metadata_files(metadata: dict[str, object], name: str) -> list[object] | None:
    files = metadata.get("files")
    if not isinstance(files, dict):
        return None
    if name in files and isinstance(files[name], list):
        return files[name]
    key = str(canonicalize_name(name))
    for raw_name, value in files.items():
        if str(canonicalize_name(str(raw_name))) == key and isinstance(value, list):
            return value
    return None


def _poetry_file_entries(
    package: dict[str, object], metadata: dict[str, object]
) -> list[dict[str, object]] | None:
    raw_files = package.get("files")
    if raw_files is None:
        raw_files = _poetry_metadata_files(metadata, str(package.get("name", "")))
    if raw_files is None:
        return None
    if not isinstance(raw_files, list):
        return None
    return [entry for entry in raw_files if isinstance(entry, dict)]


def _poetry_artifacts(
    files: list[dict[str, object]], *, source_url: str | None
) -> tuple[tuple[Artifact, ...], Artifact | None]:
    wheels: list[Artifact] = []
    sdist: Artifact | None = None
    for entry in files:
        filename = entry.get("file")
        if not isinstance(filename, str) or not filename:
            continue
        url = None
        if source_url is not None and _last_segment(source_url) == filename:
            url = source_url
        artifact = Artifact(filename=filename, url=url)
        if filename.lower().endswith(".whl"):
            wheels.append(artifact)
        elif sdist is None:
            sdist = artifact
    return tuple(wheels), sdist


def _load_poetry(path: Path, env: dict[str, str] | None) -> list[Pin]:
    data = _load_toml(path)
    metadata = data.get("metadata")
    if not isinstance(metadata, dict):
        raise LockfileError(f"{path}: missing the [metadata] table")
    lock_version = metadata.get("lock-version")
    if not _poetry_lock_supported(lock_version):
        raise LockfileError(
            f"{path}: unsupported lock-version {lock_version!r}; expected 1.x or 2.x"
        )
    raw_packages = data.get("package", [])
    if raw_packages is None:
        raw_packages = []
    if not isinstance(raw_packages, list):
        raise LockfileError(f"{path}: the package entry must be an array of tables")

    pins: list[Pin] = []
    for raw_package in raw_packages:
        if not isinstance(raw_package, dict):
            continue
        if not _poetry_keep_markers(_poetry_raw_markers(raw_package), env):
            continue
        if not _poetry_python_applies(raw_package.get("python-versions"), env):
            continue
        name = str(raw_package.get("name", ""))
        version = raw_package.get("version")
        source = _poetry_source(raw_package)
        files = _poetry_file_entries(raw_package, metadata)
        source_table = raw_package.get("source")
        source_url: str | None = None
        if (
            source == "url"
            and isinstance(source_table, dict)
            and isinstance(source_table.get("url"), str)
        ):
            source_url = str(source_table["url"])
        wheels: tuple[Artifact, ...] | None = None
        sdist: Artifact | None = None
        if files:
            wheels, sdist = _poetry_artifacts(files, source_url=source_url)
        marker_text: str | None = None
        markers = _poetry_raw_markers(raw_package)
        if isinstance(markers, str) and markers.strip() not in {"", "*"}:
            marker_text = markers
        elif isinstance(markers, dict):
            values = [
                value
                for value in markers.values()
                if isinstance(value, str) and value.strip() not in {"", "*"}
            ]
            if len(values) == 1:
                marker_text = values[0]
        pins.append(
            Pin(
                name=name,
                version=str(version) if version is not None else None,
                source=source,
                wheels=wheels,
                sdist=sdist,
                marker=marker_text,
                lockfile=str(path),
                direct=_poetry_direct(raw_package),
            )
        )
    return pins


def _strip_comment(text: str) -> str:
    for index, character in enumerate(text):
        if character == "#" and (index == 0 or text[index - 1].isspace()):
            return text[:index]
    return text


def _logical_lines(path: Path) -> list[tuple[int, str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LockfileError(f"{path}: cannot read file: {exc}") from exc
    lines: list[tuple[int, str]] = []
    buffer = ""
    start: int | None = None
    for number, physical in enumerate(text.splitlines(), 1):
        line = physical.rstrip()
        if start is None:
            start = number
        if line.endswith("\\"):
            buffer += line[:-1] + " "
            continue
        buffer += line
        lines.append((start, buffer))
        buffer = ""
        start = None
    if start is not None:
        lines.append((start, buffer))
    return lines


def _strip_trailing_options(text: str) -> str:
    tokens = text.split()
    for index, token in enumerate(tokens):
        if index == 0:
            continue
        if token.split("=", 1)[0] in _OPTION_NAMES:
            return " ".join(tokens[:index])
    return text


def _include_target(text: str) -> str | None:
    tokens = text.split(maxsplit=1)
    first = tokens[0]
    if first in {"-r", "--requirement"}:
        if len(tokens) < 2 or not tokens[1].strip():
            raise LockfileError("requirement include is missing a filename")
        return tokens[1].strip().strip("\"'")
    if first.startswith("--requirement="):
        return first.split("=", 1)[1].strip("\"'")
    if first.startswith("-r") and first != "-r":
        return first[2:].strip("\"'")
    return None


def _ignored_option(text: str) -> bool:
    first = text.split()[0]
    name = first.split("=", 1)[0]
    if name in _OPTION_NAMES:
        return True
    return first.startswith(("-c", "-i", "-f")) and len(first) > 2


def _requirements_options(text: str) -> list[tuple[str, str]]:
    """Read whole-line --no-binary / --only-binary options from one line."""
    tokens = text.split()
    if not tokens:
        return []
    first = tokens[0].split("=", 1)[0]
    if first not in {"--no-binary", "--only-binary"}:
        return []
    options: list[tuple[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.startswith("--no-binary="):
            options.append(("no-binary", token.split("=", 1)[1]))
            index += 1
        elif token.startswith("--only-binary="):
            options.append(("only-binary", token.split("=", 1)[1]))
            index += 1
        elif token == "--no-binary":
            if index + 1 < len(tokens):
                options.append(("no-binary", tokens[index + 1]))
            index += 2
        elif token == "--only-binary":
            if index + 1 < len(tokens):
                options.append(("only-binary", tokens[index + 1]))
            index += 2
        else:
            index += 1
    return options


def _read_requirements_policy(path: Path, state: _PolicyState, stack: list[Path]) -> None:
    resolved = path.resolve()
    if resolved in stack:
        raise LockfileError(f"{path}: recursive -r include")
    stack.append(resolved)
    try:
        for _, logical in _logical_lines(path):
            text = _strip_comment(logical).strip()
            if not text:
                continue
            include = _include_target(text)
            if include is not None:
                _read_requirements_policy(path.parent / include, state, stack)
                continue
            options = _requirements_options(text)
            if options:
                for option, value in options:
                    state.set_option(option, value)
                state.add_origin(path.name)
    finally:
        stack.pop()


def _editable_value(text: str) -> str | None:
    tokens = text.split(maxsplit=1)
    first = tokens[0]
    if first in {"-e", "--editable"}:
        return tokens[1].strip() if len(tokens) > 1 else ""
    if first.startswith("--editable="):
        return first.split("=", 1)[1]
    if first.startswith("-e") and first != "-e":
        return first[2:].lstrip("=")
    return None


def _try_reference(text: str) -> tuple[bool, str | None, str | None, str | None]:
    match = _NAME_AT_URL.match(text)
    if match:
        return True, match.group("name"), match.group("url"), match.group("marker")
    reference, marker = text, None
    if ";" in text:
        reference, marker = text.split(";", 1)
        reference = reference.strip()
        marker = marker.strip() or None
    if _looks_like_reference(reference):
        return True, _reference_name(reference), reference, marker
    return False, None, None, None


def _parse_requirement_line(
    text: str, path: Path, line: int, env: dict[str, str] | None
) -> Pin | None:
    editable = _editable_value(text)
    if editable is not None:
        if not editable:
            raise LockfileError(f"{path}:{line}: editable requirement needs a path")
        return Pin(
            name=_reference_name(editable),
            version=None,
            source="editable",
            lockfile=str(path),
            line=line,
            direct=_direct_from_reference(editable),
        )

    handled, name, reference, marker = _try_reference(text)
    if handled:
        if not _keep_marker(marker, env):
            return None
        value = reference or text
        return Pin(
            name=name or _reference_name(value),
            version=None,
            source=_classify_reference(value),
            marker=marker,
            lockfile=str(path),
            line=line,
            direct=_direct_from_reference(value),
        )

    try:
        requirement = Requirement(text)
    except InvalidRequirement as exc:
        raise LockfileError(f"{path}:{line}: cannot parse requirement {text!r}: {exc}") from exc

    marker_text = str(requirement.marker) if requirement.marker is not None else None
    if not _keep_marker(marker_text, env):
        return None
    specifiers = list(requirement.specifier)
    version: str | None = None
    specifier: str | None = str(requirement.specifier)
    if (
        len(specifiers) == 1
        and specifiers[0].operator in {"==", "==="}
        and "*" not in specifiers[0].version
    ):
        version = specifiers[0].version
        specifier = None
    return Pin(
        name=requirement.name,
        version=version,
        specifier=specifier,
        marker=marker_text,
        lockfile=str(path),
        line=line,
    )


def _load_requirements(path: Path, env: dict[str, str] | None, stack: list[Path]) -> list[Pin]:
    resolved = path.resolve()
    if resolved in stack:
        raise LockfileError(f"{path}: recursive -r include")
    stack.append(resolved)
    try:
        pins: list[Pin] = []
        for line_number, logical in _logical_lines(path):
            text = _strip_comment(logical).strip()
            if not text:
                continue
            text = _strip_trailing_options(text)
            if not text:
                continue
            include = _include_target(text)
            if include is not None:
                pins.extend(_load_requirements(path.parent / include, env, stack))
                continue
            if _ignored_option(text):
                continue
            pin = _parse_requirement_line(text, path, line_number, env)
            if pin is not None:
                pins.append(pin)
        return pins
    finally:
        stack.pop()
