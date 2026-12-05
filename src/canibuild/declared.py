"""Exact pins declared by a package already in the input.

This is not a resolver: only ``==`` / ``===`` requirements are followed, and only
one level from packages the lockfile or requirements file already lists.
"""

from __future__ import annotations

import ast
import configparser
import io
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .sdist import MAX_FILE_SIZE, SdistInfo


@dataclass(frozen=True)
class ExactPin:
    """One declared dependency whose version is pinned exactly."""

    name: str
    version: str
    requirement: str

    @property
    def key(self) -> str:
        return str(canonicalize_name(self.name))


def _parse_requirement(text: str) -> Requirement | None:
    try:
        return Requirement(text)
    except InvalidRequirement:
        return None


def _exact_version(requirement: Requirement) -> str | None:
    if requirement.url:
        return None
    versions: set[str] = set()
    for specifier in requirement.specifier:
        if specifier.operator == "===":
            version = specifier.version
        elif specifier.operator == "==":
            if specifier.version.endswith(".*"):
                return None
            try:
                version = str(Version(specifier.version))
            except InvalidVersion:
                return None
        else:
            return None
        if "+" in version:
            return None
        versions.add(version)
    if len(versions) != 1:
        return None
    return next(iter(versions))


def exact_pin(text: str, marker_env: Mapping[str, str] | None = None) -> ExactPin | None:
    """Return the pin when *text* is an exact version pin that applies here."""

    requirement = _parse_requirement(text)
    if requirement is None:
        return None
    if requirement.marker is not None:
        environment = dict(marker_env) if marker_env is not None else {}
        try:
            if not requirement.marker.evaluate(environment):
                return None
        except (TypeError, ValueError, KeyError):
            return None
    version = _exact_version(requirement)
    if version is None:
        return None
    return ExactPin(name=requirement.name, version=version, requirement=text.strip())


def exact_pins(
    requirements: Sequence[str], marker_env: Mapping[str, str] | None = None
) -> tuple[ExactPin, ...]:
    """Return the exact pins in *requirements*, in order, skipping the rest."""

    found: list[ExactPin] = []
    seen: set[tuple[str, str]] = set()
    for text in requirements:
        pin = exact_pin(text, marker_env)
        if pin is None or (pin.key, pin.version) in seen:
            continue
        seen.add((pin.key, pin.version))
        found.append(pin)
    return tuple(found)


def _metadata_requires(text: str) -> tuple[str, ...] | None:
    items: list[str] = []
    found = False
    for line in text.splitlines():
        if line.lower().startswith("requires-dist:"):
            found = True
            value = line.split(":", 1)[1].strip()
            if value:
                items.append(value)
    if not found:
        return None
    return tuple(items)


def _project_dependencies(pyproject: dict[str, object]) -> tuple[str, ...] | None:
    project = pyproject.get("project")
    if not isinstance(project, dict):
        return None
    dependencies = project.get("dependencies")
    if not isinstance(dependencies, list):
        return None
    return tuple(str(item) for item in dependencies)


def _setup_cfg_install_requires(text: str) -> tuple[str, ...] | None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if not parser.has_option("options", "install_requires"):
        return None
    value = parser.get("options", "install_requires")
    items = tuple(item.strip() for item in re.split(r"[;\n]", value) if item.strip())
    return items


def _string_sequence(node: ast.expr) -> tuple[str, ...] | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for element in node.elts:
            if not (isinstance(element, ast.Constant) and isinstance(element.value, str)):
                return None
            values.append(element.value)
        return tuple(values)
    return None


def _bind_strings(node: ast.AST, names: dict[str, tuple[str, ...]]) -> None:
    if isinstance(node, ast.Assign):
        values = _string_sequence(node.value)
        if values is None:
            return
        for target in node.targets:
            if isinstance(target, ast.Name):
                names[target.id] = values
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
        values = _string_sequence(node.value)
        if values is not None:
            names[node.target.id] = values


class _InstallRequires(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: dict[str, tuple[str, ...]] = {}
        self.values: tuple[str, ...] | None = None

    def visit_Assign(self, node: ast.Assign) -> None:
        _bind_strings(node, self.names)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        _bind_strings(node, self.names)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else (node.func.attr if isinstance(node.func, ast.Attribute) else None)
        )
        if name == "setup":
            for keyword in node.keywords:
                if keyword.arg != "install_requires":
                    continue
                values = _string_sequence(keyword.value)
                if values is None and isinstance(keyword.value, ast.Name):
                    values = self.names.get(keyword.value.id)
                if values is not None:
                    self.values = values
        self.generic_visit(node)


def _setup_py_install_requires(text: str) -> tuple[str, ...] | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    collector = _InstallRequires()
    collector.visit(tree)
    return collector.values


def from_sdist(info: SdistInfo) -> tuple[str, ...]:
    """Return declared install requirements from metadata already in *info*."""

    for filename in ("PKG-INFO", "METADATA"):
        text = info.files.get(filename)
        if text is not None:
            parsed = _metadata_requires(text)
            if parsed is not None:
                return parsed
    if info.pyproject is not None:
        parsed = _project_dependencies(info.pyproject)
        if parsed is not None:
            return parsed
    setup_cfg = info.files.get("setup.cfg")
    if setup_cfg is not None:
        parsed = _setup_cfg_install_requires(setup_cfg)
        if parsed is not None:
            return parsed
    setup_py = info.setup_py
    if setup_py is not None:
        parsed = _setup_py_install_requires(setup_py)
        if parsed is not None:
            return parsed
    return ()


def _wheel_metadata(data: bytes) -> str | None:
    """Return the wheel's METADATA text, or None when it cannot be read."""

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError, ValueError):
        return None
    try:
        names: list[str] = []
        for item in archive.infolist():
            path = item.filename.replace("\\", "/")
            parts = [part for part in path.split("/") if part]
            if ".." in parts or len(parts) != 2:
                continue
            if parts[0].endswith(".dist-info") and parts[1] == "METADATA":
                if item.file_size > MAX_FILE_SIZE:
                    return None
                names.append(item.filename)
        if not names:
            return None
        try:
            return archive.read(names[0]).decode("utf-8", errors="replace")
        except (KeyError, OSError, RuntimeError, ValueError, UnicodeDecodeError):
            return None
    finally:
        archive.close()


def from_wheel(data: bytes) -> tuple[str, ...] | None:
    """Return Requires-Dist from a wheel's METADATA, or None if it is missing."""

    text = _wheel_metadata(data)
    if text is None:
        return None
    return _metadata_requires(text)
