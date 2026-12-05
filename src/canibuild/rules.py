"""Build rules for inspecting source distributions without running them."""

from __future__ import annotations

import ast
import configparser
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

from .capi import check_c_api
from .model import Finding, Severity
from .reach import dead_statements
from .sdist import SdistInfo

LEGACY_REQUIRES = ["setuptools>=40.8.0"]
LEGACY_BACKEND = "setuptools.build_meta:__legacy__"
# setuptools 60.0.0 made the vendored distutils the default
# (https://setuptools.pypa.io/en/latest/deprecated/distutils-legacy.html,
# changelog #2896). On Python 3.12+ the stdlib copy is gone, so an isolated
# build with an older pin cannot `import distutils`.
SETUPTOOLS_PROVIDES_DISTUTILS = Version("60")
IMPORT_EXCEPTIONS = {
    "ImportError",
    "ModuleNotFoundError",
    "Exception",
    "BaseException",
}
EXCLUDED_MODULES = {
    "setuptools",
    "distutils",
    "pkg_resources",
    "_distutils_hack",
    "__future__",
}
PROVIDED_BY: dict[str, set[str]] = {
    "numpy": {"numpy", "oldest-supported-numpy"},
    "cython": {"cython"},
    "pybind11": {"pybind11"},
    "setuptools_scm": {"setuptools-scm"},
    "cffi": {"cffi"},
    "torch": {"torch"},
    "skbuild": {"scikit-build"},
    "pkgconfig": {"pkgconfig"},
    "wheel": {"wheel"},
    "mypy": {"mypy"},
    "setuptools_rust": {"setuptools-rust"},
    "versioneer": {"versioneer"},
    "packaging": {"packaging"},
    "toml": {"toml"},
    "yaml": {"pyyaml"},
    "jinja2": {"jinja2"},
}

# First version of each tool that works without importing pkg_resources.
BUILD_TOOLS_NEEDING_PKG_RESOURCES = {
    "setuptools-scm": Version("6.3.0"),
    "pbr": Version("7.0.0"),
}
DEFERRED_SUFFIX = " (inside a function; fails if that code runs during the build)"
EXCEPT_SUFFIX = " (inside an except block; fails if that code runs during the build)"


@dataclass(frozen=True)
class RemovedApi:
    module: str | None
    attr: str | None
    removed_in: Version
    rule: str
    name: str
    # False when setuptools disabled the API but the import still succeeds
    # (setuptools 84 still ships setuptools.command.test).
    breaks_install: bool = True


REMOVED_SETUPTOOLS_APIS: list[RemovedApi] = [
    RemovedApi(
        "setuptools.command.easy_install",
        None,
        Version("80.3.0"),
        "setuptools-easy-install",
        "setuptools.command.easy_install",
    ),
    RemovedApi(
        "setuptools.package_index",
        None,
        Version("80.3.0"),
        "setuptools-easy-install",
        "setuptools.package_index",
    ),
    RemovedApi(
        "setuptools.command.test",
        None,
        Version("72.0.0"),
        "setuptools-test-command",
        "setuptools.command.test",
        breaks_install=False,
    ),
    RemovedApi(
        "setuptools.dep_util",
        None,
        Version("70.0.0"),
        "setuptools-dep-util",
        "setuptools.dep_util",
    ),
    RemovedApi(
        None,
        "use_2to3",
        Version("58.0.0"),
        "setuptools-use-2to3",
        "use_2to3",
    ),
]


@dataclass(frozen=True)
class BuildEnv:
    requires: list[str]
    backend: str
    runs_setup_py: bool
    setuptools: Version | None


@dataclass(frozen=True)
class _Import:
    module: str
    lineno: int
    guarded: bool
    deferred: bool
    file: str
    display: str
    deferred_where: str | None = None


def _deferred_suffix(item: _Import) -> str:
    if not item.deferred:
        return ""
    if item.deferred_where == "except":
        return EXCEPT_SUFFIX
    return DEFERRED_SUFFIX


@dataclass(frozen=True)
class _SetupCall:
    file: str
    lineno: int
    keywords: frozenset[str]


@dataclass(frozen=True)
class _SetupRequires:
    file: str
    lineno: int
    values: tuple[str, ...]
    display: str


def _parse_requirement(text: str) -> Requirement | None:
    try:
        return Requirement(text)
    except InvalidRequirement:
        return None


def _marker_allows(text: str, python: tuple[int, int]) -> bool:
    requirement = _parse_requirement(text)
    if requirement is None or requirement.marker is None:
        return True
    try:
        return requirement.marker.evaluate({"python_version": f"{python[0]}.{python[1]}"})
    except Exception:
        return True


def _effective_requires(info: SdistInfo, python: tuple[int, int]) -> list[str]:
    raw = LEGACY_REQUIRES if info.build_requires is None else info.build_requires
    return [item for item in raw if _marker_allows(item, python)]


def _specifiers(requires: Sequence[str], name: str) -> list[Any]:
    result = []
    for item in requires:
        requirement = _parse_requirement(item)
        if requirement is None:
            continue
        if canonicalize_name(requirement.name) == name:
            result.append(requirement.specifier)
    return result


def _has_requirement(requires: Sequence[str], name: str) -> bool:
    return bool(_specifiers(requires, name))


def _newest(candidates: Sequence[Version]) -> Version | None:
    stable = [version for version in candidates if not version.is_prerelease]
    if stable:
        return max(stable)
    return max(candidates) if candidates else None


def _selected_version(
    requires: Sequence[str], name: str, versions: Sequence[Version]
) -> Version | None:
    specs = _specifiers(requires, name)
    if not specs:
        return None
    candidates = [
        version
        for version in versions
        if not version.is_prerelease and all(specifier.contains(version) for specifier in specs)
    ]
    return _newest(candidates)


def _setuptools_provides_distutils(env: BuildEnv) -> bool:
    if env.setuptools is not None:
        return env.setuptools >= SETUPTOOLS_PROVIDES_DISTUTILS
    specs = _specifiers(env.requires, "setuptools")
    if not specs:
        return False
    return all(spec.contains(SETUPTOOLS_PROVIDES_DISTUTILS) for spec in specs)


def _version_for(requirement: Requirement, versions: Sequence[Version]) -> Version | None:
    candidates = [
        version
        for version in versions
        if not version.is_prerelease and requirement.specifier.contains(version)
    ]
    return _newest(candidates)


def _build_env(
    info: SdistInfo, setuptools_versions: Sequence[Version], python: tuple[int, int]
) -> BuildEnv:
    requires = _effective_requires(info, python)
    backend = info.build_backend or LEGACY_BACKEND
    has_setuptools = _has_requirement(requires, "setuptools")
    setuptools = (
        _selected_version(requires, "setuptools", setuptools_versions) if has_setuptools else None
    )
    return BuildEnv(
        requires=requires,
        backend=backend,
        runs_setup_py=backend.startswith("setuptools") and info.setup_py is not None,
        setuptools=setuptools,
    )


def build_env(
    info: SdistInfo,
    setuptools_versions: Sequence[Version],
    python: tuple[int, int] | None = None,
) -> BuildEnv:
    """Return the build environment a fresh isolated build would create."""

    if python is None:
        python = (sys.version_info[0], sys.version_info[1])
    return _build_env(info, setuptools_versions, python)


def _handler_catches_import(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names: set[str] = set()

    def collect(node: ast.AST) -> None:
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Tuple):
            for element in node.elts:
                collect(element)

    collect(handler.type)
    return bool(names & IMPORT_EXCEPTIONS)


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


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


def _string_sequence_display(text: str, node: ast.expr, values: tuple[str, ...]) -> str:
    segment = ast.get_source_segment(text, node)
    if segment is not None and "\n" not in segment:
        return " ".join(segment.split())
    if isinstance(node, (ast.List, ast.Tuple)):
        opening, closing = ("[", "]") if isinstance(node, ast.List) else ("(", ")")
        parts = [ast.get_source_segment(text, element) for element in node.elts]
        if all(part is not None for part in parts):
            return opening + ", ".join(part for part in parts if part is not None) + closing
    if segment is not None:
        return " ".join(segment.split())
    return repr(list(values))


def _string_sequence_lineno(node: ast.expr, fallback: int) -> int:
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        return node.elts[0].lineno
    return getattr(node, "lineno", fallback)


class _Collector(ast.NodeVisitor):
    def __init__(self, filename: str, text: str = "", dead: set[int] | None = None) -> None:
        self.filename = filename
        self.text = text
        # Statements a normal build never runs, such as `if "bdist_msi" in sys.argv:`.
        self.dead = dead or set()
        self.guarded = 0
        self.deferred = 0
        self.deferred_in_except = 0
        self.imports: list[_Import] = []
        self.setup_calls: list[_SetupCall] = []
        self.setup_requires: list[_SetupRequires] = []

    def _add(self, module: str, lineno: int, display: str) -> None:
        if not module:
            return
        if self.deferred > 0:
            deferred_where = "function"
        elif self.deferred_in_except > 0:
            deferred_where = "except"
        else:
            deferred_where = None
        self.imports.append(
            _Import(
                module=module,
                lineno=lineno,
                guarded=self.guarded > 0,
                deferred=deferred_where is not None,
                file=self.filename,
                display=display,
                deferred_where=deferred_where,
            )
        )

    def visit(self, node: ast.AST) -> None:
        if id(node) in self.dead:
            return
        super().visit(node)

    def _visit_deferred(self, node: ast.AST) -> None:
        self.deferred += 1
        self.generic_visit(node)
        self.deferred -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_deferred(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_deferred(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self._visit_deferred(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._visit_deferred(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            display = f"import {alias.name}"
            if alias.asname:
                display += f" as {alias.asname}"
            self._add(alias.name, node.lineno, display)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level:
            self.generic_visit(node)
            return
        names = ", ".join(
            alias.name + (f" as {alias.asname}" if alias.asname else "") for alias in node.names
        )
        module = node.module or ""
        display = f"from {module} import {names}"
        self._add(module, node.lineno, display)
        for alias in node.names:
            if alias.name != "*":
                self._add(f"{module}.{alias.name}", node.lineno, display)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = _call_name(node.func)
        if name == "__import__" and node.args:
            argument = node.args[0]
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                self._add(
                    argument.value,
                    node.lineno,
                    f'__import__("{argument.value}")',
                )
        elif name == "import_module" and isinstance(node.func, ast.Attribute):
            value = node.func.value
            if isinstance(value, ast.Name) and value.id == "importlib" and node.args:
                argument = node.args[0]
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    self._add(
                        argument.value,
                        node.lineno,
                        f'importlib.import_module("{argument.value}")',
                    )
        if name == "setup":
            keywords = frozenset(
                keyword.arg for keyword in node.keywords if keyword.arg is not None
            )
            self.setup_calls.append(
                _SetupCall(file=self.filename, lineno=node.lineno, keywords=keywords)
            )
            for keyword in node.keywords:
                if keyword.arg != "setup_requires":
                    continue
                values = _string_sequence(keyword.value)
                if values is None:
                    continue
                display = "setup_requires=" + _string_sequence_display(
                    self.text, keyword.value, values
                )
                lineno = _string_sequence_lineno(keyword.value, node.lineno)
                self.setup_requires.append(
                    _SetupRequires(
                        file=self.filename,
                        lineno=lineno,
                        values=values,
                        display=display,
                    )
                )
        self.generic_visit(node)

    def _visit_try(self, node: ast.Try) -> None:
        guarded = any(_handler_catches_import(handler) for handler in node.handlers)
        if guarded:
            self.guarded += 1
        for statement in node.body:
            self.visit(statement)
        if guarded:
            self.guarded -= 1
        for handler in node.handlers:
            self.deferred_in_except += 1
            self.visit(handler)
            self.deferred_in_except -= 1
        for statement in node.orelse:
            self.visit(statement)
        for statement in node.finalbody:
            self.visit(statement)

    def visit_Try(self, node: ast.Try) -> None:
        self._visit_try(node)

    def visit_TryStar(self, node: Any) -> None:
        self._visit_try(node)


def _local_file(module: str, files: dict[str, str]) -> str | None:
    path = module.replace(".", "/")
    if not path:
        return None
    for candidate in (
        f"{path}.py",
        f"{path}/__init__.py",
        f"src/{path}.py",
        f"src/{path}/__init__.py",
    ):
        if candidate in files:
            return candidate
    return None


_PATH_PASSTHROUGH = {"abspath", "normpath", "realpath", "resolve", "absolute", "str", "Path"}


def _path_text(node: ast.expr, names: dict[str, str]) -> str | None:
    """A path expression as a relative directory of the sdist ("" is its root).

    Handles string literals, names bound to such paths earlier in the file, os.path.join,
    "/" on Paths, abspath-like wrappers, and the script's own directory (``__file__``,
    os.getcwd()). Anything else is None.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value.strip("/").replace("\\", "/")
    if isinstance(node, ast.Name):
        return "__file__" if node.id == "__file__" else names.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = [_path_text(node.left, names), _path_text(node.right, names)]
        return None if None in parts else "/".join(p for p in parts if p)
    if isinstance(node, ast.Attribute) and node.attr == "parent":
        inner = _path_text(node.value, names)
        return "" if inner == "__file__" else None
    if not isinstance(node, ast.Call):
        return None
    func = ast.unparse(node.func)
    last = func.rsplit(".", 1)[-1]
    if func in {"os.getcwd", "Path.cwd"}:
        return ""
    if last == "dirname" and len(node.args) == 1:
        inner = _path_text(node.args[0], names)
        return "" if inner == "__file__" else None
    if last in _PATH_PASSTHROUGH and len(node.args) <= 1:
        target = (
            node.args[0]
            if node.args
            else node.func.value
            if isinstance(node.func, ast.Attribute)
            else None
        )
        inner = _path_text(target, names) if target is not None else None
        return inner
    if last == "join":
        parts = [_path_text(argument, names) for argument in node.args]
        if None in parts or "__file__" in parts:
            return None
        return "/".join(p for p in parts if p)
    return None


def _sys_path_dirs(setup_py: str | None, files: dict[str, str]) -> list[str]:
    """Directories of the sdist that setup.py puts on sys.path.

    psutil, for example, runs sys.path.insert(0, os.path.join(HERE, "psutil")) and then
    imports _common; grpcio inserts abspath(PYTHON_STEM) with PYTHON_STEM =
    os.path.join("src", "python", "grpcio"). Only paths that resolve to a directory
    in the sdist count.
    """
    if setup_py is None:
        return []
    try:
        tree = ast.parse(setup_py)
    except SyntaxError:
        return []
    names: dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if isinstance(target, ast.Name):
                text = _path_text(statement.value, names)
                if text is not None and text != "__file__":
                    names[target.id] = text
    found: list[str] = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"insert", "append"}
            and ast.unparse(node.func.value) == "sys.path"
            and node.args
        ):
            continue
        candidates = [_path_text(node.args[-1], names)]
        if None in candidates:
            # Not a path worked out above: fall back to any literal naming a directory.
            for argument in ast.walk(node):
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    candidates.append(argument.value.strip("/").replace("\\", "/"))
        for directory in candidates:
            if directory and any(path.startswith(directory + "/") for path in files):
                found.append(directory)
    return found


def _is_local(module: str, files: dict[str, str]) -> bool:
    return (
        _local_file(module, files) is not None
        or _local_file(module.split(".")[0], files) is not None
    )


def _scan_file(
    filename: str,
    text: str,
    files: dict[str, str],
    depth: int,
    seen: set[str],
    imports: list[_Import],
    setup_calls: list[_SetupCall],
    setup_requires: list[_SetupRequires],
    paths: frozenset[str] | None = None,
) -> None:
    try:
        tree = ast.parse(text, filename=filename)
    except SyntaxError:
        if filename == "setup.py":
            raise
        return
    collector = _Collector(filename, text, dead=dead_statements(tree, paths, files, filename))
    collector.visit(tree)
    imports.extend(collector.imports)
    setup_calls.extend(collector.setup_calls)
    setup_requires.extend(collector.setup_requires)
    if depth >= 3:
        return
    for item in collector.imports:
        local = _local_file(item.module, files)
        if local is None or local in seen:
            continue
        seen.add(local)
        _scan_file(
            local,
            files[local],
            files,
            depth + 1,
            seen,
            imports,
            setup_calls,
            setup_requires,
            paths,
        )


def _evidence(item: _Import) -> str:
    return f"{item.file}:{item.lineno}: {item.display}"


def _matches(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(prefix + ".")


def _constraint_bound(version: Version) -> str:
    release = list(version.release)
    while release and release[-1] == 0:
        release.pop()
    if not release:
        return str(version)
    return ".".join(str(part) for part in release)


# setuptools 71+ puts its vendored copies on sys.path once it is imported, and the
# build backend imports it before setup.py runs, so these resolve in any setuptools build.
SETUPTOOLS_VENDORED = frozenset(
    {
        "autocommand",
        "backports",
        "importlib_metadata",
        "jaraco",
        "more_itertools",
        "packaging",
        "platformdirs",
        "tomli",
        "wheel",
        "zipp",
    }
)
SETUPTOOLS_VENDORS_FROM = Version("71.0.0")


def _provides(module: str, provided: set[str]) -> bool:
    if str(canonicalize_name(module)) in provided:
        return True
    names = PROVIDED_BY.get(module.lower(), set())
    return bool(names & provided)


def _provided_names(requires: Sequence[str]) -> set[str]:
    result: set[str] = set()
    for item in requires:
        requirement = _parse_requirement(item)
        if requirement is not None:
            result.add(str(canonicalize_name(requirement.name)))
    return result


def _matching_imports(imports: Sequence[_Import], module: str) -> list[_Import]:
    return [item for item in imports if not item.guarded and _matches(item.module, module)]


def _module_level_import(matches: Sequence[_Import]) -> _Import | None:
    for item in matches:
        if not item.deferred:
            return item
    return matches[0] if matches else None


def _removed_api_groups() -> list[tuple[str, list[RemovedApi]]]:
    grouped: dict[str, list[RemovedApi]] = {}
    order: list[str] = []
    for api in REMOVED_SETUPTOOLS_APIS:
        if api.rule not in grouped:
            grouped[api.rule] = []
            order.append(api.rule)
        grouped[api.rule].append(api)
    return [(rule, grouped[rule]) for rule in order]


def _setup_cfg_requires(text: str) -> tuple[tuple[str, ...], str] | None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if not parser.has_option("options", "setup_requires"):
        return None
    value = parser.get("options", "setup_requires")
    items = tuple(item.strip() for item in re.split(r"[;\n]", value) if item.strip())
    if not items:
        return None
    display = "setup.cfg: setup_requires = " + " ".join(value.split())
    return items, display


def _build_requires_evidence(info: SdistInfo) -> str:
    raw = info.build_requires if info.build_requires is not None else LEGACY_REQUIRES
    joined = ", ".join(f'"{item}"' for item in raw)
    return f"pyproject.toml: requires = [{joined}]"


def analyze(
    info: SdistInfo,
    *,
    package: str,
    version: str | None,
    python: tuple[int, int],
    setuptools_versions: Sequence[Version],
    numpy_versions: Sequence[Version] = (),
    tool_versions: Mapping[str, Sequence[Version]] | None = None,
    free_threaded: bool = False,
) -> list[Finding]:
    """Check one sdist and return findings ordered by severity then rule id."""

    env = _build_env(info, setuptools_versions, python)
    findings: list[Finding] = []
    imports: list[_Import] = []
    setup_calls: list[_SetupCall] = []
    setup_requires: list[_SetupRequires] = []

    def add(
        severity: Severity,
        rule: str,
        message: str,
        *,
        evidence: tuple[str, ...] = (),
        build_constraint: str | None = None,
        missing_requirement: str | None = None,
    ) -> None:
        findings.append(
            Finding(
                package=package,
                version=version,
                severity=severity,
                rule=rule,
                message=message,
                evidence=evidence,
                build_constraint=build_constraint,
                missing_requirement=missing_requirement,
            )
        )

    for hit in check_c_api(info, python=python, free_threaded=free_threaded):
        add(Severity.ERROR, hit.rule, hit.message, evidence=hit.evidence)

    if info.setup_py is not None:
        try:
            _scan_file(
                "setup.py",
                info.setup_py,
                info.files,
                0,
                {"setup.py"},
                imports,
                setup_calls,
                setup_requires,
                info.paths,
            )
        except SyntaxError as exc:
            if env.runs_setup_py:
                add(
                    Severity.WARNING,
                    "setup-py-unparsable",
                    "setup.py could not be parsed, so build problems cannot be checked",
                    evidence=(f"setup.py:{exc.lineno}: syntax error",),
                )
                return findings

    if env.runs_setup_py:
        pkg_resources = _module_level_import(_matching_imports(imports, "pkg_resources"))
        if (
            pkg_resources is not None
            and env.setuptools is not None
            and env.setuptools >= Version("82")
        ):
            message = (
                "setup.py imports pkg_resources, which setuptools 82 removed; "
                f"a fresh build gets setuptools {env.setuptools}"
            )
            message += _deferred_suffix(pkg_resources)
            add(
                Severity.WARNING if pkg_resources.deferred else Severity.ERROR,
                "pkg-resources",
                message,
                evidence=(_evidence(pkg_resources),),
                build_constraint="setuptools<82",
            )

        for rule, apis in _removed_api_groups():
            api_matches: list[tuple[_Import, RemovedApi]] = []
            for api in apis:
                if api.module is None:
                    continue
                api_matches.extend((item, api) for item in _matching_imports(imports, api.module))
            if not api_matches:
                continue
            chosen, api = next(
                ((item, api) for item, api in api_matches if not item.deferred), api_matches[0]
            )
            if env.setuptools is None or env.setuptools < api.removed_in:
                continue
            if api.breaks_install:
                message = (
                    f"setup.py imports {api.name}, which setuptools "
                    f"{api.removed_in} removed; a fresh build gets setuptools {env.setuptools}"
                )
            else:
                message = (
                    f"setup.py imports {api.name}, which setuptools "
                    f"{api.removed_in} disabled; a fresh build gets setuptools "
                    f"{env.setuptools} (the module still imports, so the install may succeed)"
                )
            message += _deferred_suffix(chosen)
            add(
                Severity.WARNING if (chosen.deferred or not api.breaks_install) else Severity.ERROR,
                rule,
                message,
                evidence=(_evidence(chosen),),
                build_constraint="setuptools<" + _constraint_bound(api.removed_in),
            )

        use_2to3 = [
            call for call in setup_calls if call.file == "setup.py" and "use_2to3" in call.keywords
        ]
        if use_2to3 and env.setuptools is not None and env.setuptools >= Version("58"):
            add(
                Severity.ERROR,
                "setuptools-use-2to3",
                "setup.py calls setup(use_2to3=...), which setuptools 58 removed; "
                f"a fresh build gets setuptools {env.setuptools}",
                evidence=(f"setup.py:{use_2to3[0].lineno}: setup(use_2to3=...)",),
                build_constraint="setuptools<58",
            )

    if info.setup_py is not None:
        chosen_numpy = _module_level_import(_matching_imports(imports, "numpy.distutils"))
        if chosen_numpy is not None:
            if python >= (3, 12):
                message = "numpy.distutils does not exist on Python 3.12+"
                message += _deferred_suffix(chosen_numpy)
                add(
                    Severity.WARNING if chosen_numpy.deferred else Severity.ERROR,
                    "numpy-distutils",
                    message,
                    evidence=(_evidence(chosen_numpy),),
                )
            else:
                numpy_specs = _specifiers(env.requires, "numpy")
                candidates = (
                    [
                        candidate
                        for candidate in numpy_versions
                        if all(specifier.contains(candidate) for specifier in numpy_specs)
                    ]
                    if numpy_specs
                    else numpy_versions
                )
                numpy_version = _newest(candidates)
                if numpy_version is not None and numpy_version >= Version("2"):
                    message = (
                        "setup.py imports numpy.distutils, which numpy 2 removed; "
                        f"a fresh build gets numpy {numpy_version}"
                    )
                    message += _deferred_suffix(chosen_numpy)
                    add(
                        Severity.WARNING if chosen_numpy.deferred else Severity.ERROR,
                        "numpy-distutils",
                        message,
                        evidence=(_evidence(chosen_numpy),),
                        build_constraint="numpy<2",
                    )

        chosen_distutils = _module_level_import(_matching_imports(imports, "distutils"))
        if python >= (3, 12) and not _setuptools_provides_distutils(env):
            needs_distutils = chosen_distutils is not None or env.runs_setup_py
            if needs_distutils:
                if env.setuptools is None and chosen_distutils is not None:
                    message = (
                        "setup.py imports distutils, which was removed in Python 3.12 "
                        "and setuptools is not in the build environment"
                    )
                elif env.setuptools is not None:
                    message = (
                        "the build pins setuptools "
                        f"{env.setuptools}, which is older than "
                        f"{SETUPTOOLS_PROVIDES_DISTUTILS}, so an isolated build on "
                        "Python 3.12+ cannot import distutils"
                    )
                else:
                    message = (
                        "the build requires a setuptools older than "
                        f"{SETUPTOOLS_PROVIDES_DISTUTILS}, so an isolated build on "
                        "Python 3.12+ cannot import distutils"
                    )
                if chosen_distutils is not None:
                    message += _deferred_suffix(chosen_distutils)
                evidence = (_evidence(chosen_distutils),) if chosen_distutils is not None else ()
                add(
                    Severity.WARNING
                    if chosen_distutils is not None and chosen_distutils.deferred
                    else Severity.ERROR,
                    "distutils",
                    message,
                    evidence=evidence,
                )

        provided = _provided_names(env.requires)
        path_dirs = _sys_path_dirs(info.setup_py, info.files)
        reported_modules: set[str] = set()
        for item in imports:
            if item.guarded or item.deferred or item.file != "setup.py":
                continue
            top = item.module.split(".")[0]
            key = top.lower()
            if key in reported_modules:
                continue
            if top in sys.stdlib_module_names or top in EXCLUDED_MODULES:
                continue
            if (
                _is_local(top, info.files)
                or any(
                    f"{directory}/{top}.py" in info.files
                    or f"{directory}/{top}/__init__.py" in info.files
                    for directory in path_dirs
                )
                or _provides(top, provided)
            ):
                continue
            if (
                top in SETUPTOOLS_VENDORED
                and env.setuptools is not None
                and env.setuptools >= SETUPTOOLS_VENDORS_FROM
            ):
                continue
            reported_modules.add(key)
            if key in PROVIDED_BY:
                missing = sorted(PROVIDED_BY[key])[0]
            else:
                missing = top
            add(
                Severity.ERROR if key in PROVIDED_BY else Severity.WARNING,
                "missing-build-requires",
                f"setup.py imports {top}, but the sdist doesn't list it in "
                "build-system.requires, so an isolated build can't import it",
                evidence=(_evidence(item),),
                missing_requirement=missing,
            )

    if env.setuptools is not None and env.setuptools >= Version("82"):
        reported_tools: set[str] = set()

        def check_tool(text: str, source: str, evidence: str) -> None:
            requirement = _parse_requirement(text)
            if requirement is None:
                return
            tool = str(canonicalize_name(requirement.name))
            fixed = BUILD_TOOLS_NEEDING_PKG_RESOURCES.get(tool)
            if fixed is None or tool in reported_tools:
                return
            versions = (tool_versions or {}).get(tool)
            if versions is None:
                return
            version = _version_for(requirement, versions)
            if version is None or version >= fixed:
                return
            reported_tools.add(tool)
            add(
                Severity.ERROR,
                "build-tool-needs-pkg-resources",
                f"{source} pins {tool} {requirement.specifier}, and "
                f"{tool} {version} imports pkg_resources, which setuptools 82 removed",
                evidence=(evidence,),
                build_constraint="setuptools<82",
            )

        for text in env.requires:
            check_tool(text, "build-system.requires", _build_requires_evidence(info))

        setup_backend = env.backend.startswith("setuptools")
        if setup_backend:
            for entry in setup_requires:
                for text in entry.values:
                    check_tool(
                        text,
                        "setup_requires",
                        f"{entry.file}:{entry.lineno}: {entry.display}",
                    )
            setup_cfg = info.files.get("setup.cfg")
            if setup_cfg is not None:
                parsed = _setup_cfg_requires(setup_cfg)
                if parsed is not None:
                    items, display = parsed
                    for text in items:
                        check_tool(text, "setup_requires", display)

    compiles = info.has_native_sources or any(
        call.file == "setup.py" and "ext_modules" in call.keywords for call in setup_calls
    )
    if compiles:
        add(
            Severity.INFO,
            "native-extension",
            "compiles native code: needs a compiler and Python headers on the build machine",
        )

    findings.sort(key=lambda finding: (-finding.severity.rank, finding.rule))
    return findings
