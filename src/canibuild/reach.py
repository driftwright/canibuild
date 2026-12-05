"""Find setup.py branches that a normal PEP 517 build never runs.

setup.py files often keep code for one-off commands behind checks such as
``if "bdist_msi" in sys.argv:`` or ``if consume_arg("cython"):``. setuptools'
build backend runs setup.py with ``egg_info``, ``dist_info``, ``bdist_wheel``,
``sdist`` or ``editable_wheel`` as the command (setuptools/build_meta.py), so a
branch that needs any other command on the command line is dead code for pip/uv.
Checks for files (``os.path.exists``, ``glob.glob``) are answered from the sdist's
file list, which is how pygame decides whether to run Cython. A loop over
``Extension(...).sources`` is stepped through when those paths are literals, so a
flag set only when a ``.pyx`` file has no matching ``.c`` (uvloop, asyncpg) stays
false when the sdist already ships the generated C. Method bodies are checked too,
because that loop usually lives in ``build_ext.finalize_options``.

Every condition evaluates to True, False or None (unknown). Only a branch whose
condition is certainly false is reported dead, so an unknown condition keeps the
imports inside it.
"""

from __future__ import annotations

import ast
import fnmatch
import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from .sdist import SKIP_DIRECTORIES

# Commands a build might put in sys.argv: the ones setuptools.build_meta passes,
# plus the commands they run or that older frontends used.
BUILD_COMMANDS = frozenset(
    {
        "egg_info",
        "dist_info",
        "bdist_wheel",
        "sdist",
        "editable_wheel",
        "build",
        "build_ext",
        "build_py",
        "build_clib",
        "build_scripts",
        "install",
        "install_lib",
        "develop",
        "bdist_egg",
        "--dist-dir",
        "--formats",
        "--output-dir",
        "--keep-egg-info",
        "--quiet",
        "-q",
    }
)
_GLOB_CHARS = re.compile(r"[*?\[]")

Value = bool | None


@dataclass(frozen=True)
class _Dir:
    """A variable holding a path inside the sdist, such as HERE = dirname(__file__)."""

    path: str  # relative to the sdist root; "" is the root


Binding = bool | None | _Dir

_DIRNAME = {"os.path.dirname", "path.dirname", "dirname"}
_SAME_PATH = {
    "os.path.abspath",
    "os.path.realpath",
    "os.path.normpath",
    "path.abspath",
    "path.realpath",
    "path.normpath",
    "abspath",
    "realpath",
    "normpath",
    "str",
    "os.fspath",
}
_JOIN = {"os.path.join", "path.join", "join"}
_PATH_TYPES = {"Path", "pathlib.Path", "PurePath", "pathlib.PurePath"}
_CWD = {"os.getcwd", "Path.cwd", "pathlib.Path.cwd"}
_PATH_METHODS = {"exists", "is_file", "is_dir"}
_SPLITEXT = {"os.path.splitext", "path.splitext", "splitext"}
# setuptools user options a pep517/pip/uv build does not pass; they default to False.
# Environment overrides of the same options (asyncpg's ASYNCPG_BUILD_CYTHON_ALWAYS)
# are treated the same way as ``--cython-always`` on sys.argv.
_DEFAULT_FALSE_OPTIONS = frozenset({"cython_always"})


def _is_sys_argv(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "argv"
        and isinstance(node.value, ast.Name)
        and node.value.id == "sys"
    )


def _string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _strings(node: ast.AST) -> list[str] | None:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        values = [_string(element) for element in node.elts]
        if all(value is not None for value in values):
            return [value for value in values if value is not None]
    return None


def _not(value: Value) -> Value:
    return None if value is None else not value


def _merge(first: dict[str, Binding], second: dict[str, Binding]) -> dict[str, Binding]:
    merged: dict[str, Binding] = {}
    for name in first.keys() | second.keys():
        a = first.get(name, None)
        b = second.get(name, None)
        if name in first and name in second and a == b:
            merged[name] = a
        else:
            merged[name] = None
    return merged


def _normalise(path: str) -> str | None:
    """Normalise a relative path; None if it is absolute or leaves the sdist."""
    path = path.replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return None
    normal = posixpath.normpath(path) if path else "."
    if normal == ".":
        return ""
    if normal == ".." or normal.startswith("../"):
        return None
    return normal


def _assigned_names(nodes: Iterable[ast.AST]) -> set[str]:
    names: set[str] = set()
    for node in nodes:
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                names.add(child.id)
    return names


def _is_extension_call(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id == "Extension"
    return isinstance(func, ast.Attribute) and func.attr == "Extension"


def _literal_strings(node: ast.AST) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple)):
        return None
    values: list[str] = []
    for element in node.elts:
        text = _string(element)
        if text is None:
            return None
        values.append(text)
    return values


def _literal_extension_sources(tree: ast.AST) -> tuple[str, ...] | None:
    """Source paths from module-level Extension() calls, or None if any are unknown."""
    found: list[str] = []
    complete = True

    def walk(node: ast.AST) -> None:
        nonlocal complete
        if isinstance(node, ast.Call) and _is_extension_call(node):
            sources_node: ast.AST | None = None
            for keyword in node.keywords:
                if keyword.arg == "sources":
                    sources_node = keyword.value
                    break
            if sources_node is None and len(node.args) >= 2:
                sources_node = node.args[1]
            if sources_node is None:
                complete = False
                return
            values = _literal_strings(sources_node)
            if values is None:
                complete = False
                return
            found.extend(values)
            return
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                continue
            # Class bodies are skipped too: Extension() calls live at module level.
            if isinstance(child, ast.ClassDef):
                continue
            walk(child)

    walk(tree)
    return None if not complete else tuple(found)


def _function_defs(tree: ast.AST) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    return [
        node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


class _Reach:
    def __init__(
        self,
        tree: ast.Module,
        paths: frozenset[str] | None,
        added: frozenset[str] | None,
        filename: str = "setup.py",
        extension_sources: tuple[str, ...] | None = None,
    ) -> None:
        self.paths = paths
        self.extension_sources = extension_sources
        # Where __file__ points, relative to the sdist root (the build's working directory).
        self.filename = filename
        # Strings the package's code may add to sys.argv; None if it adds unknown ones.
        self.argv_known = added is not None
        self.added = added or frozenset()
        self.dead: set[int] = set()
        self.argv_checks: dict[str, int] = {}
        # Names a function rebinds with `global` can change at any call.
        self.volatile = {
            name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Global, ast.Nonlocal))
            for name in node.names
        }

    # -- values ---------------------------------------------------------------

    def _argv_has(self, values: list[str]) -> Value:
        if not self.argv_known:
            return None
        if any(value in BUILD_COMMANDS or value in self.added for value in values):
            return None
        return False

    def _exists(self, pattern: str) -> Value:
        if self.paths is None:
            return None
        path = pattern.replace("\\", "/")
        while path.startswith("./"):
            path = path[2:]
        path = path.rstrip("/")
        if not path or path.startswith("/") or ".." in path.split("/"):
            return None
        first = path.split("/")[0]
        if first in SKIP_DIRECTORIES or first.endswith(".egg-info"):
            return None  # left out of directory listings, so absence proves nothing
        if _GLOB_CHARS.search(path):
            return any(fnmatch.fnmatchcase(item, path) for item in self.paths)
        if path in self.paths or any(item.startswith(path + "/") for item in self.paths):
            return True
        return False

    def _location(self, node: ast.AST, env: Mapping[str, Binding]) -> str | None:
        """The sdist-relative path an expression names, or None if unknown.

        Relative strings are relative to the build's working directory, the sdist root;
        __file__-based paths are relative to the file being read.
        """
        text = _string(node)
        if text is not None:
            return _normalise(text)
        if isinstance(node, ast.Name):
            if node.id == "__file__":
                return self.filename
            bound = env.get(node.id)
            return bound.path if isinstance(bound, _Dir) else None
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            inner = self._location(node.value, env)
            return None if inner is None else _normalise(posixpath.dirname(inner))
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            return self._joined([node.left, node.right], env)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left = self._location(node.left, env)
            right = _string(node.right)
            if left is not None and right is not None:
                return _normalise(left + right)
        if not isinstance(node, ast.Call) or node.keywords:
            return None
        name = ast.unparse(node.func)
        if name in _CWD and not node.args:
            return ""
        if name in _PATH_TYPES:
            if not node.args:
                return ""
            return self._joined(node.args, env)
        if name in _JOIN and node.args:
            return self._joined(node.args, env)
        if name in _DIRNAME and len(node.args) == 1:
            inner = self._location(node.args[0], env)
            return None if inner is None else _normalise(posixpath.dirname(inner))
        if name in _SAME_PATH and len(node.args) == 1:
            return self._location(node.args[0], env)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in {"resolve", "absolute"}
            and not node.args
        ):
            return self._location(node.func.value, env)
        return None

    def _joined(self, parts: list[ast.expr], env: Mapping[str, Binding]) -> str | None:
        # Literal parts are joined as written, so "HERE/../src" can resolve.
        locations = [
            _string(part) if _string(part) is not None else self._location(part, env)
            for part in parts
        ]
        if any(location is None for location in locations):
            return None
        return _normalise("/".join(location for location in locations if location))

    def _splitext(self, node: ast.AST, env: Mapping[str, Binding]) -> tuple[str, str] | None:
        if not isinstance(node, ast.Call) or node.keywords or len(node.args) != 1:
            return None
        if ast.unparse(node.func) not in _SPLITEXT:
            return None
        location = self._location(node.args[0], env)
        if location is None:
            return None
        prefix, ext = posixpath.splitext(location)
        return prefix, ext

    def _sources_iterable(self, node: ast.AST) -> list[str] | None:
        """Literal Extension sources if this iterates extension.sources or enumerate(...)."""
        if self.extension_sources is None:
            return None
        target = node
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "enumerate" and node.args:
            target = node.args[0]
        if isinstance(target, ast.Attribute) and target.attr == "sources":
            return list(self.extension_sources)
        return None

    def _is_ext_modules_iter(self, node: ast.AST) -> bool:
        return isinstance(node, ast.Attribute) and node.attr == "ext_modules"

    def _bind_source(
        self, target: ast.AST, source: str, iter_node: ast.AST, env: dict[str, Binding]
    ) -> bool:
        """Bind a for-loop target to one Extension source path. False if the target is unknown."""
        path = _Dir(source)
        if isinstance(iter_node, ast.Call) and ast.unparse(iter_node.func) == "enumerate":
            if not (isinstance(target, ast.Tuple) and len(target.elts) == 2):
                return False
            first, second = target.elts
            if not isinstance(first, ast.Name) or not isinstance(second, ast.Name):
                return False
            env[first.id] = None
            env[second.id] = path
            return True
        if isinstance(target, ast.Name):
            env[target.id] = path
            return True
        return False

    def _membership(self, node: ast.Compare) -> Value:
        if len(node.ops) != 1:
            return None
        op, left, right = node.ops[0], node.left, node.comparators[0]
        if isinstance(op, (ast.In, ast.NotIn)) and _is_sys_argv(right):
            value = _string(left)
            if value is None:
                return None
            found = self._argv_has([value])
            return found if isinstance(op, ast.In) else _not(found)
        # sys.argv[1] == "cmd" / sys.argv[1] in ("a", "b")
        if (
            isinstance(left, ast.Subscript)
            and _is_sys_argv(left.value)
            and isinstance(left.slice, ast.Constant)
            and left.slice.value != 0
        ):
            if isinstance(op, (ast.Eq, ast.NotEq)) and _string(right) is not None:
                found = self._argv_has([_string(right) or ""])
                return found if isinstance(op, ast.Eq) else _not(found)
            values = _strings(right)
            if isinstance(op, (ast.In, ast.NotIn)) and values is not None:
                found = self._argv_has(values)
                return found if isinstance(op, ast.In) else _not(found)
        return None

    def _any_over_argv(self, node: ast.Call) -> Value:
        # any(x in ["a", "b"] for x in sys.argv) / any(a in sys.argv for a in ["a", "b"])
        if len(node.args) != 1 or not isinstance(node.args[0], (ast.GeneratorExp, ast.ListComp)):
            return None
        generator = node.args[0]
        if len(generator.generators) != 1 or generator.generators[0].ifs:
            return None
        loop = generator.generators[0]
        element = generator.elt
        if not (
            isinstance(loop.target, ast.Name)
            and isinstance(element, ast.Compare)
            and len(element.ops) == 1
            and isinstance(element.ops[0], ast.In)
            and isinstance(element.left, ast.Name)
            and element.left.id == loop.target.id
        ):
            return None
        if _is_sys_argv(loop.iter):
            values = _strings(element.comparators[0])
        elif _is_sys_argv(element.comparators[0]):
            values = _strings(loop.iter)
        else:
            return None
        if values is None:
            return None
        return self._argv_has(values)

    def _call(self, node: ast.Call, env: Mapping[str, Binding]) -> Value:
        name = ast.unparse(node.func)
        if name == "any":
            return self._any_over_argv(node)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "endswith"
            and len(node.args) == 1
            and not node.keywords
        ):
            location = self._location(node.func.value, env)
            suffix = _string(node.args[0])
            if location is not None and suffix is not None:
                return location.endswith(suffix)
            return None
        if name in {
            "os.path.exists",
            "os.path.isfile",
            "os.path.isdir",
            "path.exists",
            "exists",
            "glob.glob",
            "glob",
        }:
            if len(node.args) != 1 or node.keywords:
                return None
            pattern = self._location(node.args[0], env)
            if pattern is None:
                return None
            return self._exists(pattern)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in _PATH_METHODS
            and not node.args
            and not node.keywords
        ):
            # Path(__file__).parent / "gen.c" .exists()
            location = self._location(node.func.value, env)
            return None if location is None else self._exists(location)
        if isinstance(node.func, ast.Name) and node.func.id in self.argv_checks:
            index = self.argv_checks[node.func.id]
            if len(node.args) > index and not node.keywords:
                value = _string(node.args[index])
                if value is not None:
                    return self._argv_has([value])
        return None

    def value(self, node: ast.AST, env: Mapping[str, Binding]) -> Value:
        if isinstance(node, ast.Constant):
            return bool(node.value)
        if isinstance(node, ast.Name):
            if node.id in self.volatile:
                return None
            bound = env.get(node.id)
            return True if isinstance(bound, _Dir) else bound
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr in _DEFAULT_FALSE_OPTIONS
        ):
            return False
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return _not(self.value(node.operand, env))
        if isinstance(node, ast.BoolOp):
            values = [self.value(item, env) for item in node.values]
            if isinstance(node.op, ast.And):
                if any(value is False for value in values):
                    return False
                return True if all(value is True for value in values) else None
            if any(value is True for value in values):
                return True
            return False if all(value is False for value in values) else None
        if isinstance(node, ast.Compare):
            return self._membership(node)
        if isinstance(node, ast.Call):
            return self._call(node, env)
        return None

    # -- statements -----------------------------------------------------------

    def _argv_check_param(self, node: ast.FunctionDef) -> int | None:
        """Index of the parameter a helper like pygame's consume_arg tests.

        The helper must look like ``if name in sys.argv: ...; return True`` followed
        by ``return False``: every return is a constant bool, and every ``return True``
        sits inside that ``if``.
        """
        params = [argument.arg for argument in node.args.args]
        returns = [item for item in ast.walk(node) if isinstance(item, ast.Return)]
        if not returns or not all(
            isinstance(item.value, ast.Constant) and isinstance(item.value.value, bool)
            for item in returns
        ):
            return None
        for statement in node.body:
            if not isinstance(statement, ast.If):
                continue
            test = statement.test
            if not (
                isinstance(test, ast.Compare)
                and len(test.ops) == 1
                and isinstance(test.ops[0], ast.In)
                and isinstance(test.left, ast.Name)
                and test.left.id in params
                and _is_sys_argv(test.comparators[0])
            ):
                continue
            inside = {id(child) for item in statement.body for child in ast.walk(item)}
            true_returns = [
                item
                for item in returns
                if isinstance(item.value, ast.Constant) and item.value.value is True
            ]
            if true_returns and all(id(item) in inside for item in true_returns):
                return params.index(test.left.id)
        return None

    def mark_dead(self, statements: list[ast.stmt]) -> None:
        for statement in statements:
            self.dead.add(id(statement))

    def walk(self, statements: list[ast.stmt], env: dict[str, Binding]) -> dict[str, Binding]:
        env = dict(env)
        for statement in statements:
            env = self.statement(statement, env)
        return env

    def statement(self, node: ast.stmt, env: dict[str, Binding]) -> dict[str, Binding]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            self.argv_checks.pop(node.name, None)
            if isinstance(node, ast.FunctionDef):
                index = self._argv_check_param(node)
                if index is not None:
                    self.argv_checks[node.name] = index
            env = dict(env)
            env[node.name] = None
            return env
        if isinstance(node, ast.Assign):
            env = dict(env)
            parts = self._splitext(node.value, env)
            if (
                parts is not None
                and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Tuple)
            ):
                elts = node.targets[0].elts
                unpacked = [elt.id for elt in elts if isinstance(elt, ast.Name)]
                if len(unpacked) == len(parts) == len(elts):
                    for name, part in zip(unpacked, parts, strict=True):
                        env[name] = _Dir(part)
                        self.argv_checks.pop(name, None)
                    return env
            value: Binding = self.value(node.value, env)
            if not isinstance(node.value, ast.Constant):
                location = self._location(node.value, env)
                if location is not None:
                    value = _Dir(location)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    env[target.id] = value
                    self.argv_checks.pop(target.id, None)
                else:
                    for name in _assigned_names([target]):
                        env[name] = None
            return env
        if isinstance(node, ast.If):
            condition = self.value(node.test, env)
            if condition is False:
                self.mark_dead(node.body)
                return self.walk(node.orelse, env)
            if condition is True:
                self.mark_dead(node.orelse)
                return self.walk(node.body, env)
            return _merge(self.walk(node.body, env), self.walk(node.orelse, env))
        if isinstance(node, ast.Try) or type(node).__name__ == "TryStar":
            # Any statement in the body may raise, so only the starting state is certain.
            branches = [self.walk(node.body, env)]  # type: ignore[attr-defined]
            for handler in node.handlers:  # type: ignore[attr-defined]
                branches.append(self.walk(handler.body, env))
            branches.append(self.walk(node.orelse, branches[0]))  # type: ignore[attr-defined]
            result = env
            for branch in branches:
                result = _merge(result, branch)
            return self.walk(node.finalbody, result)  # type: ignore[attr-defined]
        if isinstance(node, (ast.With, ast.AsyncWith)):
            return self.walk(node.body, env)
        if isinstance(node, (ast.For, ast.AsyncFor)):
            sources = self._sources_iterable(node.iter)
            if sources is not None:
                # Step through known Extension sources. In-loop branch marks
                # may differ per file, so only the environment after the last
                # iteration is kept; dead marks from the body are discarded.
                saved_dead = set(self.dead)
                current = dict(env)
                ok = True
                for source in sources:
                    self.dead = set(saved_dead)
                    iter_env = dict(current)
                    if not self._bind_source(node.target, source, node.iter, iter_env):
                        ok = False
                        break
                    current = self.walk(node.body, iter_env)
                self.dead = saved_dead
                if ok:
                    return current
            elif self._is_ext_modules_iter(node.iter):
                # Walk once so a nested loop over extension.sources can run;
                # do not wipe flags assigned in that inner loop.
                saved_dead = set(self.dead)
                current = self.walk(node.body, dict(env))
                self.dead = saved_dead
                return current
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            # The loop may run zero or more times.
            loop_env = dict(env)
            for name in _assigned_names(node.body + node.orelse) | _assigned_names([node]):
                loop_env[name] = None
            after = self.walk(node.body, loop_env)
            return _merge(env, self.walk(node.orelse, _merge(loop_env, after)))
        names = _assigned_names([node])
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names |= {(alias.asname or alias.name).split(".")[0] for alias in node.names}
        if names:
            env = dict(env)
            for name in names:
                env[name] = None
        return env


def _argv_additions(sources: Mapping[str, str]) -> frozenset[str] | None:
    """Strings any of the sources may add to sys.argv, or None if not all are literals.

    pygame's setup.py appends "install" when run with no arguments in a terminal.
    """
    added: set[str] = set()
    for text in sources.values():
        if "sys.argv" not in text:
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if not _is_sys_argv(node.func.value):
                    continue
                method = node.func.attr
                if method == "append" and len(node.args) == 1:
                    values = [_string(node.args[0])]
                elif method == "insert" and len(node.args) == 2:
                    values = [_string(node.args[1])]
                elif method == "extend" and len(node.args) == 1:
                    found = _strings(node.args[0])
                    values = list(found) if found is not None else [None]
                elif method in {"remove", "pop", "index", "count", "copy"}:
                    continue
                else:
                    return None
                if any(value is None for value in values):
                    return None
                added.update(value for value in values if value is not None)
            elif isinstance(node, ast.AugAssign) and _is_sys_argv(node.target):
                found = _strings(node.value)
                if found is None:
                    return None
                added.update(found)
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if _is_sys_argv(target) or (
                        isinstance(target, ast.Subscript) and _is_sys_argv(target.value)
                    ):
                        return None
    return frozenset(added)


def dead_statements(
    tree: ast.Module,
    paths: frozenset[str] | None,
    sources: Mapping[str, str],
    filename: str = "setup.py",
) -> set[int]:
    """Return ids of statements a normal build never runs.

    Module-level code is analysed first, then each function or method body,
    starting from the bindings left at the end of the module (so ``setup()``
    has already seen the ``Extension`` list).
    """
    reach = _Reach(
        tree,
        paths,
        _argv_additions(sources),
        filename,
        extension_sources=_literal_extension_sources(tree),
    )
    env = reach.walk(tree.body, {})
    for function in _function_defs(tree):
        reach.walk(function.body, dict(env))
    return reach.dead
