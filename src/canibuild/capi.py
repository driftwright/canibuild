"""Static checks for C API use that fails on new Python versions."""

from __future__ import annotations

import ast
import configparser
import re
from dataclasses import dataclass

from .sdist import SdistInfo


@dataclass(frozen=True)
class RemovedApi:
    """A C API that no longer compiles on Python ``since`` and later."""

    since: tuple[int, int]
    replacement: str
    phrase: str = "removed"
    # "call" is a function-like use (name followed by '('). "type" is a type name
    # such as PyArena, which fails as "unknown type name" before later calls do.
    form: str = "call"


# Removed in Python 3.15:
# https://docs.python.org/3.15/whatsnew/3.15.html#removed-c-apis
# (gh-133612, gh-133644, gh-138886)
_PY315 = (3, 15)
REMOVED_APIS: dict[str, RemovedApi] = {
    "PyUnicode_AsDecodedObject": RemovedApi(_PY315, "PyCodec_Decode"),
    "PyUnicode_AsDecodedUnicode": RemovedApi(_PY315, "PyCodec_Decode"),
    "PyUnicode_AsEncodedObject": RemovedApi(_PY315, "PyCodec_Encode"),
    "PyUnicode_AsEncodedUnicode": RemovedApi(_PY315, "PyCodec_Encode"),
    "PyImport_ImportModuleNoBlock": RemovedApi(_PY315, "PyImport_ImportModule"),
    "PyWeakref_GetObject": RemovedApi(_PY315, "PyWeakref_GetRef"),
    "PyWeakref_GET_OBJECT": RemovedApi(_PY315, "PyWeakref_GetRef"),
    "PySys_ResetWarnOptions": RemovedApi(_PY315, "clear sys.warnoptions"),
    "Py_GetExecPrefix": RemovedApi(_PY315, 'PyConfig_Get("exec_prefix")'),
    "Py_GetPath": RemovedApi(_PY315, 'PyConfig_Get("path")'),
    "Py_GetPrefix": RemovedApi(_PY315, 'PyConfig_Get("prefix")'),
    "Py_GetProgramFullPath": RemovedApi(_PY315, 'PyConfig_Get("program_name")'),
    "Py_GetProgramName": RemovedApi(_PY315, 'PyConfig_Get("program_name")'),
    "Py_GetPythonHome": RemovedApi(_PY315, 'PyConfig_Get("home")'),
    # The 3.8 compatibility alias _PyInterpreterState_Get was removed in 3.13
    # when the remaining private _PyInterpreterState_* APIs moved to the
    # internal C API (https://github.com/python/cpython/issues/106320,
    # PRs https://github.com/python/cpython/pull/106321 and
    # https://github.com/python/cpython/pull/106335). The public replacement
    # is PyInterpreterState_Get (bpo-39947). This is the call form only; the
    # _PyInterpreterState_GET macro is a different name and is not listed.
    "_PyInterpreterState_Get": RemovedApi(
        (3, 13),
        "PyInterpreterState_Get",
        phrase="removed from the public C API",
    ),
    # pyarena.h left the public headers in 3.10 (bpo-43244 / gh-87410). typed-ast
    # 1.4.1 still uses the PyArena type and fails first with "unknown type name
    # 'PyArena'". 1.5.x vendors a typedef, which the provided-type check skips.
    "PyArena": RemovedApi(
        (3, 10),
        "a local typedef or the internal C API",
        phrase="removed from the public C API",
        form="type",
    ),
    # PyFutureFeatures moved to the internal C API and was renamed
    # _PyFutureFeatures in 3.13 (gh-117411). typed-ast 1.5.4 fails first with
    # "unknown type name 'PyFutureFeatures'" on 3.13+.
    "PyFutureFeatures": RemovedApi(
        (3, 13),
        "_PyFutureFeatures",
        phrase="removed from the public C API",
        form="type",
    ),
}

REMOVED_GUARDS = (
    "PY_VERSION_HEX",
    "PY_MINOR_VERSION",
    "PY_MAJOR_VERSION",
    "Py_LIMITED_API",
    "CYTHON_",
    "PYPY_VERSION",
)
LIMITED_API_GUARDS = ("Py_GIL_DISABLED", "PY_VERSION_HEX", "CYTHON_")
# Sources under these directories are usually not compiled into the wheel.
UNBUILT_DIRECTORIES = {
    "test",
    "tests",
    "testing",
    "doc",
    "docs",
    "demo",
    "demos",
    "example",
    "examples",
    "benchmarks",
}
HEADER_SUFFIXES = (".h", ".hpp")
_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*[<"]([^>"]+)[>"]', re.M)
_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)((?:[^\n]*\\\n)*[^\n]*)", re.M)
# typedef struct _arena PyArena;
_TYPEDEF_SIMPLE = re.compile(r"typedef\s+[^;{}]*\b([A-Za-z_][A-Za-z0-9_]*)\s*;")
# typedef struct { ... } PyArena;
_TYPEDEF_BRACED = re.compile(
    r"typedef\s+(?:struct|union|enum)\s*\{[^{}]*\}\s*([A-Za-z_][A-Za-z0-9_]*)\s*;",
    re.S,
)

# CPython 3.13 and 3.14 Include/Python.h has:
# #if defined(Py_LIMITED_API) && defined(Py_GIL_DISABLED)
# #  error "The limited API is not currently supported in the free-threaded build"
# (gh-111506). setuptools bdist_wheel also rejects py_limited_api together with
# Py_GIL_DISABLED on 3.14 and older. Python 3.15 added abi3t (PEP 803), so 3.15t
# is not limited by this.
FREETHREADING_LIMITED = {(3, 13), (3, 14)}
LIMITED_API_OPTIONS = ("py_limited_api", "py-limited-api")


@dataclass(frozen=True)
class CHit:
    rule: str
    message: str
    evidence: tuple[str, ...]


def _strip_comments_and_strings(text: str) -> str:
    """Blank C comments and literals, keeping offsets and line numbers."""
    chars = list(text)
    index = 0
    state = "normal"
    while index < len(text):
        char = text[index]
        if state == "normal":
            if char == "/" and index + 1 < len(text) and text[index + 1] == "*":
                chars[index] = chars[index + 1] = " "
                index += 2
                state = "block"
            elif char == "/" and index + 1 < len(text) and text[index + 1] == "/":
                chars[index] = chars[index + 1] = " "
                index += 2
                state = "line"
            elif char == '"':
                chars[index] = " "
                index += 1
                state = "string"
            elif char == "'":
                chars[index] = " "
                index += 1
                state = "char"
            else:
                index += 1
        elif state == "line":
            if char == "\n":
                state = "normal"
            else:
                chars[index] = " "
            index += 1
        elif state == "block":
            if char == "*" and index + 1 < len(text) and text[index + 1] == "/":
                chars[index] = chars[index + 1] = " "
                index += 2
                state = "normal"
            else:
                if char != "\n":
                    chars[index] = " "
                index += 1
        else:
            quote = '"' if state == "string" else "'"
            if char == "\\":
                chars[index] = " "
                if index + 1 < len(text):
                    if text[index + 1] != "\n":
                        chars[index + 1] = " "
                    index += 2
                else:
                    index += 1
            elif char == quote:
                chars[index] = " "
                index += 1
                state = "normal"
            elif char == "\n":
                state = "normal"
                index += 1
            else:
                chars[index] = " "
                index += 1
    return "".join(chars)


def _lines_with_guards(text: str) -> list[tuple[int, str, tuple[str, ...]]]:
    """Return each line with the preprocessor conditions enclosing it."""
    stack: list[str] = []
    rejected: list[list[str]] = []
    result: list[tuple[int, str, tuple[str, ...]]] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        directive = stripped[1:].lstrip() if stripped.startswith("#") else ""
        keyword = directive.split(None, 1)[0] if directive else ""
        condition = directive[len(keyword) :].strip() if keyword else ""
        if keyword in {"if", "ifdef", "ifndef"}:
            stack.append(f"{keyword} {condition}")
            rejected.append([f"{keyword} {condition}" if keyword != "if" else condition])
        elif keyword == "elif" and stack:
            parts = [f"not ({prev})" for prev in rejected[-1]] + [f"({condition})"]
            stack[-1] = "elif " + " and ".join(parts)
            rejected[-1].append(condition)
        elif keyword == "else" and stack:
            if rejected[-1]:
                stack[-1] = "else " + " and ".join(f"not ({prev})" for prev in rejected[-1])
            else:
                stack[-1] += " #else"
        elif keyword == "endif" and stack:
            stack.pop()
            rejected.pop()
        result.append((lineno, stripped, tuple(stack)))
    return result


def _is_guarded(guards: tuple[str, ...], words: tuple[str, ...]) -> bool:
    return any(word in guard for guard in guards for word in words)


# PY_VERSION_HEX is (major << 24) | (minor << 16) | (micro << 8) | release.
# A (3, 13) target covers every 3.13 build: [0x030D0000, 0x030E0000).
_HEX_COMPARE = re.compile(r"^PY_VERSION_HEX\s*(==|!=|<=|>=|<|>)\s*(0x[0-9a-fA-F]+)$")
_INT_COMPARE = re.compile(r"^(PY_MAJOR_VERSION|PY_MINOR_VERSION)\s*(==|!=|<=|>=|<|>)\s*(\d+)$")
_AND_SPLIT = re.compile(r"\s+and\s+")
_C_AND_SPLIT = re.compile(r"\s*&&\s*|\s+and\s+")
_OR_MARKERS = re.compile(r"\|\||\bor\b")
_BRANCH_PREFIX = re.compile(r"^(?:if|elif|else|ifdef|ifndef)\s+")


def _hex_minor_range(python: tuple[int, int]) -> tuple[int, int]:
    start = (python[0] << 24) | (python[1] << 16)
    end = (python[0] << 24) | ((python[1] + 1) << 16)
    return start, end


def _cmp_on_range(op: str, bound: int, start: int, end: int) -> bool | None:
    """Whether ``hex op bound`` holds for every value in ``[start, end)``.

    None if it is true for some builds of this minor and false for others.
    """
    last = end - 1
    if op == ">=":
        if start >= bound:
            return True
        if end <= bound:
            return False
        return None
    if op == ">":
        if start > bound:
            return True
        if last <= bound:
            return False
        return None
    if op == "<":
        if end <= bound:
            return True
        if start >= bound:
            return False
        return None
    if op == "<=":
        if last <= bound:
            return True
        if start > bound:
            return False
        return None
    if op == "==":
        if bound < start or bound >= end:
            return False
        if start == bound and end == bound + 1:
            return True
        return None
    if op == "!=":
        if bound < start or bound >= end:
            return True
        if start == bound and end == bound + 1:
            return False
        return None
    return None


def _cmp_int(op: str, actual: int, bound: int) -> bool | None:
    if op == ">=":
        return actual >= bound
    if op == ">":
        return actual > bound
    if op == "<":
        return actual < bound
    if op == "<=":
        return actual <= bound
    if op == "==":
        return actual == bound
    if op == "!=":
        return actual != bound
    return None


def _unwrap_parens(text: str) -> str:
    text = text.strip()
    while text.startswith("(") and text.endswith(")"):
        depth = 0
        balanced = True
        for index, char in enumerate(text):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0 and index != len(text) - 1:
                    balanced = False
                    break
        if not balanced or depth != 0:
            break
        text = text[1:-1].strip()
    return text


def _simple_compare(expr: str, python: tuple[int, int]) -> bool | None:
    expr = _unwrap_parens(expr)
    match = _HEX_COMPARE.fullmatch(expr)
    if match is not None:
        start, end = _hex_minor_range(python)
        return _cmp_on_range(match.group(1), int(match.group(2), 16), start, end)
    match = _INT_COMPARE.fullmatch(expr)
    if match is not None:
        actual = python[0] if match.group(1) == "PY_MAJOR_VERSION" else python[1]
        return _cmp_int(match.group(2), actual, int(match.group(3)))
    return None


def _condition_holds(expr: str, python: tuple[int, int]) -> bool | None:
    expr = _unwrap_parens(expr)
    if _OR_MARKERS.search(expr):
        return None
    parts = [_unwrap_parens(part) for part in _C_AND_SPLIT.split(expr) if part.strip()]
    if not parts:
        return None
    results = [_simple_compare(part, python) for part in parts]
    if any(result is False for result in results):
        return False
    if any(result is None for result in results):
        return None
    return True


def _term_holds(term: str, python: tuple[int, int]) -> bool | None:
    term = term.strip()
    inverted = False
    if term.startswith("not "):
        inverted = True
        term = term[4:].strip()
    holds = _condition_holds(term, python)
    if holds is None:
        return None
    return (not holds) if inverted else holds


def _branch_holds(guard: str, python: tuple[int, int]) -> bool | None:
    """True if this preprocessor branch is taken on every build of ``python``."""
    text = guard.strip()
    inverted = text.endswith("#else")
    if inverted:
        text = text[: -len("#else")].strip()
    if text.startswith(("ifdef ", "ifndef ")):
        return None
    text = _BRANCH_PREFIX.sub("", text, count=1).strip()
    parts = [_unwrap_parens(part) for part in _AND_SPLIT.split(text) if part.strip()]
    if not parts:
        return None
    results = [_term_holds(part, python) for part in parts]
    if any(result is False for result in results):
        holds = False
    elif any(result is None for result in results):
        holds = None
    else:
        holds = True
    if holds is None:
        return None
    return (not holds) if inverted else holds


def _version_hex_holds(guard: str, python: tuple[int, int]) -> bool | None:
    """True if this ``#if PY_VERSION_HEX`` branch is taken on every build of ``python``."""
    return _branch_holds(guard, python)


def _skip_version_or_other_guard(
    guards: tuple[str, ...], words: tuple[str, ...], python: tuple[int, int]
) -> bool:
    """True when the call should not be reported, because a guard hides it.

    A simple ``#if`` / ``#elif`` / ``#else`` version comparison is reported when
    it holds for the whole target minor (for example ``PY_VERSION_HEX >=
    0x03080000`` or ``PY_MINOR_VERSION >= 8`` on 3.13). Any other version
    check, or one that cannot be decided, is left alone.
    """
    version_tokens = ("PY_VERSION_HEX", "PY_MINOR_VERSION", "PY_MAJOR_VERSION")
    for guard in guards:
        if any(token in guard for token in version_tokens):
            if _branch_holds(guard, python) is True:
                continue
            return True
        if any(word in guard for word in words):
            return True
    return False


def _source_line(text: str, lineno: int) -> str:
    lines = text.splitlines()
    if 1 <= lineno <= len(lines):
        return lines[lineno - 1].strip()[:120]
    return ""


def _provided_typedefs(text: str) -> set[str]:
    """Type names the sdist declares itself, such as a vendored PyArena typedef."""
    names = {match.group(1) for match in _TYPEDEF_SIMPLE.finditer(text)}
    names.update(match.group(1) for match in _TYPEDEF_BRACED.finditer(text))
    return names


def _symbol_in_line(symbol: str, form: str, line: str) -> bool:
    escaped = re.escape(symbol)
    if form == "type":
        return bool(re.search(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", line))
    return bool(re.search(rf"(?<![A-Za-z0-9_]){escaped}\s*\(", line))


def _api_clause(symbol: str, api: RemovedApi, path: str | None = None) -> str:
    verb = "uses" if api.form == "type" else "calls"
    major, minor = api.since
    head = f"{path} {verb}" if path is not None else f"{verb}"
    return f"{head} {symbol}, which Python {major}.{minor} {api.phrase} (use {api.replacement})"


def _built_sources(info: SdistInfo) -> list[tuple[str, str, str]]:
    """Return (path, text, stripped text) for sources that are likely compiled.

    A header counts only when a compiled source includes it, directly or through
    other headers; cffi, for example, ships a header for the modules it generates.
    """
    candidates: dict[str, tuple[str, str]] = {}
    for path in sorted(info.c_sources):
        parts = path.lower().split("/")[:-1]
        if any(part in UNBUILT_DIRECTORIES for part in parts):
            continue
        text = info.c_sources[path]
        candidates[path] = (text, _strip_comments_and_strings(text))
    included: set[str] = set()
    pending = [path for path in candidates if not path.lower().endswith(HEADER_SUFFIXES)]
    seen = set(pending)
    while pending:
        text = candidates[pending.pop()][0]
        for name in _INCLUDE.findall(text):
            base = name.rsplit("/", 1)[-1]
            included.add(base)
            for path in candidates:
                if path not in seen and path.rsplit("/", 1)[-1] == base:
                    seen.add(path)
                    pending.append(path)
    return [
        (path, text, stripped)
        for path, (text, stripped) in candidates.items()
        if not path.lower().endswith(HEADER_SUFFIXES) or path.rsplit("/", 1)[-1] in included
    ]


_OPT_IN = re.compile(r"(?:ifdef\s+(\w+)|if\s+defined\s*\(?\s*(\w+)\s*\)?)")


def _opt_in(guard: str, defined: set[str], scripts: str) -> bool:
    """True for an #ifdef X branch where nothing in the sdist defines X.

    SWIG's wrappers keep code for `swig -builtin` under #ifdef SWIGPYTHON_BUILTIN,
    which a default build never compiles.
    """
    match = _OPT_IN.fullmatch(guard.strip())
    if match is None:
        return False
    name = match.group(1) or match.group(2)
    if name.startswith(("Py", "PY", "_Py")):
        return False  # set by Python's own headers, the same in every build
    return name not in defined and name not in scripts


def _apis_for(python: tuple[int, int]) -> dict[str, RemovedApi]:
    return {name: api for name, api in REMOVED_APIS.items() if python >= api.since}


def _removed_api_hits(info: SdistInfo, python: tuple[int, int]) -> list[CHit]:
    apis = _apis_for(python)
    if not apis:
        return []
    locations: dict[str, list[tuple[str, int, str]]] = {}
    sources = _built_sources(info)
    # Symbols the package defines itself (compat shims), and macros that wrap a
    # version check, such as #define MY_PY_AT_LEAST(x, y) (PY_VERSION_HEX >= ...).
    provided: set[str] = set()
    guard_names = list(REMOVED_GUARDS)
    defined: set[str] = set()
    # Look at every source here, built or not: a missed shim would be a false alarm.
    for text in info.c_sources.values():
        stripped = _strip_comments_and_strings(text)
        lines = _lines_with_guards(stripped)
        for match in _DEFINE.finditer(stripped):
            name, body = match.group(1), match.group(2)
            defined.add(name)
            lineno = stripped.count("\n", 0, match.start()) + 1
            if name in apis:
                provided.add(name)
            elif any(word in body for word in REMOVED_GUARDS) or _is_guarded(
                lines[lineno - 1][2], REMOVED_GUARDS
            ):
                # A version check in a macro, or a macro only defined on some versions;
                # SWIG defines SWIG_PYTHON_SLOW_GETSET_THIS under #if PY_VERSION_HEX.
                guard_names.append(name)
        for name in _provided_typedefs(stripped):
            if name in apis:
                provided.add(name)
    guard_words = tuple(guard_names)
    # Macros the build might set: defined in a source, or named in a build script.
    scripts = "\n".join(info.files.values())
    for path, text, stripped in sources:
        for lineno, line, guards in _lines_with_guards(stripped):
            if _skip_version_or_other_guard(guards, guard_words, python):
                continue
            if any(_opt_in(guard, defined, scripts) for guard in guards):
                continue
            for symbol, api in apis.items():
                if symbol in provided:
                    continue
                if not _symbol_in_line(symbol, api.form, line):
                    continue
                evidence = f"{path}:{lineno}: {_source_line(text, lineno)}"
                locations.setdefault(symbol, []).append((path, lineno, evidence))
    if not locations:
        return []

    # Prefer types in headers: those are the first compiler errors (unknown type
    # name) when a later call such as PyImport_ImportModuleNoBlock is also present.
    # Use the best location of each symbol, not the first time we saw it, so a
    # PyArena use in a .c file does not hide the asdl.h type that actually fails first.
    def best_location(symbol: str) -> tuple[str, int, str]:
        return min(
            locations[symbol],
            key=lambda item: (
                0 if item[0].lower().endswith(HEADER_SUFFIXES) else 1,
                item[0].lower(),
                item[1],
            ),
        )

    def sort_key(symbol: str) -> tuple[int, int, str, int, str]:
        path, lineno, _ = best_location(symbol)
        api = apis[symbol]
        return (
            0 if api.form == "type" else 1,
            0 if path.lower().endswith(HEADER_SUFFIXES) else 1,
            path.lower(),
            lineno,
            symbol,
        )

    ordered = sorted(locations, key=sort_key)
    lead = ordered[0]
    lead_path = best_location(lead)[0]
    message = _api_clause(lead, apis[lead], lead_path)
    for symbol in ordered[1:]:
        message += f"; also {_api_clause(symbol, apis[symbol])}"
    message += (
        "; the extension won't compile with current compilers, or won't import with older ones"
    )
    if len(ordered) == 1:
        ranked = sorted(
            locations[lead],
            key=lambda item: (
                0 if item[0].lower().endswith(HEADER_SUFFIXES) else 1,
                item[0].lower(),
                item[1],
            ),
        )
        evidence_items = tuple(item[2] for item in ranked[:3])
    else:
        evidence_items = tuple(best_location(symbol)[2] for symbol in ordered[:3])
    return [CHit(rule="c-api-removed", message=message, evidence=evidence_items)]


def _call_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _literal_string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _setup_cfg_limited_api(text: str) -> tuple[str, int, str] | None:
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if not parser.has_section("bdist_wheel"):
        return None
    for option in LIMITED_API_OPTIONS:
        if not parser.has_option("bdist_wheel", option):
            continue
        value = parser.get("bdist_wheel", option).strip()
        if not re.fullmatch(r"cp\d+", value, re.I):
            continue
        line = 1
        pattern = re.compile(r"^\s*py[-_]limited[-_]api\s*[:=]", re.I)
        for lineno, source in enumerate(text.splitlines(), 1):
            if pattern.match(source):
                line = lineno
                break
        return value, line, option
    return None


def _setup_py_options_limited_api(text: str) -> list[tuple[str, int]]:
    try:
        tree = ast.parse(text, filename="setup.py")
    except SyntaxError:
        return []
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _call_name(node.func) != "setup":
            continue
        for keyword in node.keywords:
            if keyword.arg != "options" or not isinstance(keyword.value, ast.Dict):
                continue
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=False):
                if _literal_string(key) != "bdist_wheel" or not isinstance(value, ast.Dict):
                    continue
                for inner_key, inner_value in zip(value.keys, value.values, strict=False):
                    if _literal_string(inner_key) not in LIMITED_API_OPTIONS:
                        continue
                    literal = _literal_string(inner_value)
                    if literal is not None:
                        found.append((literal, inner_value.lineno))
    return found


def _module_level_extension_calls(tree: ast.AST) -> list[ast.Call]:
    calls: list[ast.Call] = []

    def walk(node: ast.AST) -> None:
        if isinstance(node, ast.Call) and _call_name(node.func) == "Extension":
            calls.append(node)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            walk(child)

    walk(tree)
    return calls


def _setup_py_define_macros(text: str) -> list[int]:
    try:
        tree = ast.parse(text, filename="setup.py")
    except SyntaxError:
        return []
    found: list[int] = []
    for call in _module_level_extension_calls(tree):
        for keyword in call.keywords:
            if keyword.arg != "define_macros" or not isinstance(
                keyword.value, (ast.List, ast.Tuple)
            ):
                continue
            for element in keyword.value.elts:
                if not isinstance(element, (ast.List, ast.Tuple)) or not element.elts:
                    continue
                if _literal_string(element.elts[0]) == "Py_LIMITED_API":
                    found.append(element.lineno)
    return found


def _cmdclass_bdist_wheel(tree: ast.AST) -> str | None:
    """Return the class name bound to cmdclass['bdist_wheel'], if it's a Name."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _call_name(node.func) != "setup":
            continue
        for keyword in node.keywords:
            if keyword.arg != "cmdclass" or not isinstance(keyword.value, ast.Dict):
                continue
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=False):
                if _literal_string(key) == "bdist_wheel" and isinstance(value, ast.Name):
                    return value.id
    return None


def _mentions_gil_disabled(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and child.value == "Py_GIL_DISABLED":
            return True
        if isinstance(child, ast.Name) and child.id == "Py_GIL_DISABLED":
            return True
    return False


def _abi3_tag_lines(function: ast.AST) -> list[int]:
    """Line numbers of a literal 'abi3' used as a wheel tag in get_tag()."""
    lines: list[int] = []
    for child in ast.walk(function):
        values: list[ast.AST] = []
        if isinstance(child, ast.Assign):
            values.append(child.value)
        elif isinstance(child, ast.AnnAssign) and child.value is not None:
            values.append(child.value)
        elif isinstance(child, ast.Return) and child.value is not None:
            values.append(child.value)
        for value in values:
            candidates = value.elts if isinstance(value, ast.Tuple) else [value]
            for element in candidates:
                if isinstance(element, ast.Constant) and element.value == "abi3":
                    lines.append(element.lineno)
    return lines


def _setup_py_has_extension(text: str) -> bool:
    try:
        tree = ast.parse(text, filename="setup.py")
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.Call) and _call_name(node.func) == "Extension"
        for node in ast.walk(tree)
    )


def _setup_py_forced_abi3_tag(text: str) -> list[int]:
    """Lines where bdist_wheel.get_tag() hard-codes the abi3 tag.

    tree-sitter 0.25-era setup.py files skip Py_LIMITED_API when
    Py_GIL_DISABLED is set, so the extension compiles, but get_tag() still
    returns ('cp310', 'abi3', ...). The wheel then will not install on
    free-threaded 3.13 or 3.14. A get_tag() that mentions Py_GIL_DISABLED is
    left alone, so a tag that is skipped on the free-threaded build is not
    flagged.
    """
    try:
        tree = ast.parse(text, filename="setup.py")
    except SyntaxError:
        return []
    wanted = _cmdclass_bdist_wheel(tree)
    if wanted is None:
        return []
    found: list[int] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if wanted is not None and node.name != wanted:
            continue
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if item.name != "get_tag":
                continue
            if _mentions_gil_disabled(item):
                continue
            found.extend(_abi3_tag_lines(item))
    return found


def _limited_api_c_hits(info: SdistInfo) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    pattern = re.compile(r"^\s*#\s*define\s+Py_LIMITED_API\b")
    defined = {
        match.group(1)
        for text in info.c_sources.values()
        for match in _DEFINE.finditer(_strip_comments_and_strings(text))
    }
    scripts = "\n".join(info.files.values())
    for path, text, stripped in _built_sources(info):
        for lineno, line, guards in _lines_with_guards(stripped):
            if not pattern.match(line):
                continue
            if _is_guarded(guards, LIMITED_API_GUARDS):
                continue
            if any(_opt_in(guard, defined, scripts) for guard in guards):
                continue
            where = f"Py_LIMITED_API in {path}"
            found.append((where, f"{path}:{lineno}: {_source_line(text, lineno)}"))
    return found


def _free_threading_hit(info: SdistInfo, python: tuple[int, int]) -> CHit | None:
    # 3.13 and 3.14 reject the limited API on free-threaded builds. 3.15 added
    # abi3t, so the limited API can compile there, but a hard-coded abi3 tag
    # still will not install on 3.15t.
    limited_rejected = python in FREETHREADING_LIMITED
    if not limited_rejected and python != (3, 15):
        return None
    where: list[str] = []
    evidence: list[str] = []

    setup_cfg = info.files.get("setup.cfg")
    if setup_cfg is not None:
        result = _setup_cfg_limited_api(setup_cfg)
        if result is not None:
            value, line, option = result
            where.append(f"{option}={value} in setup.cfg")
            evidence.append(f"setup.cfg:{line}: {_source_line(setup_cfg, line)}")

    setup_py = info.setup_py
    if setup_py is not None:
        for value, line in _setup_py_options_limited_api(setup_py):
            where.append(f"py_limited_api={value} in setup.py")
            evidence.append(f"setup.py:{line}: {_source_line(setup_py, line)}")
        for line in _setup_py_define_macros(setup_py):
            where.append("Py_LIMITED_API in define_macros in setup.py")
            evidence.append(f"setup.py:{line}: {_source_line(setup_py, line)}")

    for description, location in _limited_api_c_hits(info):
        where.append(description)
        evidence.append(location)

    if limited_rejected and where:
        return CHit(
            rule="free-threading-limited-api",
            message=(
                f"builds with the limited C API ({', '.join(where)}), which free-threaded "
                "Python 3.13 and 3.14 can't compile"
            ),
            evidence=tuple(evidence),
        )

    setup_py = info.setup_py
    if setup_py is None:
        return None
    if not (info.has_native_sources or _setup_py_has_extension(setup_py)):
        return None
    tag_lines = _setup_py_forced_abi3_tag(setup_py)
    if not tag_lines:
        return None
    line = tag_lines[0]
    return CHit(
        rule="free-threading-limited-api",
        message=(
            "tags the built wheel as abi3 (bdist_wheel.get_tag in setup.py) even "
            "on the free-threaded build, so the wheel is not installable on "
            "free-threaded Python 3.13, 3.14, or 3.15 (3.15t needs abi3t)"
        ),
        evidence=(f"setup.py:{line}: {_source_line(setup_py, line)}",),
    )


_PURE_BACKENDS = ("flit_core.buildapi",)
_SETUPTOOLS_BACKENDS = ("setuptools.build_meta", "setuptools.build_meta:__legacy__")


def _builds_extensions(info: SdistInfo) -> bool:
    """False when the sdist clearly builds a pure-Python wheel.

    sip, for example, ships C templates for the modules it generates but declares no
    extensions of its own: setuptools with no setup.py and no ext-modules.
    """
    if info.build_backend in _PURE_BACKENDS:
        return False
    if info.build_backend not in _SETUPTOOLS_BACKENDS or info.setup_py is not None:
        return True
    tool = (info.pyproject or {}).get("tool")
    setuptools_table = tool.get("setuptools") if isinstance(tool, dict) else None
    if isinstance(setuptools_table, dict) and "ext-modules" in setuptools_table:
        return True
    setup_cfg = info.files.get("setup.cfg", "")
    return "ext_modules" in setup_cfg


def check_c_api(info: SdistInfo, *, python: tuple[int, int], free_threaded: bool) -> list[CHit]:
    """Return C API findings for one sdist."""
    hits: list[CHit] = []
    if not _builds_extensions(info):
        return hits
    hits.extend(_removed_api_hits(info, python))
    if free_threaded:
        hit = _free_threading_hit(info, python)
        if hit is not None:
            hits.append(hit)
    return hits
