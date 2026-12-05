"""Tests for finding setup.py branches a normal build never runs."""

from __future__ import annotations

import ast
import textwrap

import pytest

from canibuild.reach import dead_statements

# Trimmed from pygame 2.6.1's setup.py.
PYGAME = textwrap.dedent(
    """
    import glob, os, sys

    def consume_arg(name):
        if name in sys.argv:
            sys.argv.remove(name)
            return True
        return False

    if len(sys.argv) == 1 and sys.stdout.isatty():
        sys.argv.append('install')

    compile_cython = False
    cython_only = False
    if consume_arg('cython'):
        compile_cython = True

    if consume_arg('cython_only'):
        compile_cython = True
        cython_only = True

    if any(x in ["build_ext", "build", "sdist", "bdist_wheel", "install"] for x in sys.argv) and (
        not glob.glob(os.path.join("src_c", "_sdl2", "audio.c"))
        or not glob.glob(os.path.join("src_c", "pypm.c"))
    ):
        compile_cython = True

    if compile_cython:
        from Cython.Build.Dependencies import create_extension_list

    if "bdist_msi" in sys.argv:
        import msilib
    """
)
GENERATED = frozenset({"setup.py", "src_c/_sdl2/audio.c", "src_c/pypm.c"})


def dead_lines(source: str, paths: frozenset[str] | None = None) -> list[int]:
    tree = ast.parse(source)
    dead = dead_statements(tree, paths, {"setup.py": source})
    return sorted(
        node.lineno for node in ast.walk(tree) if id(node) in dead and hasattr(node, "lineno")
    )


def import_lines(source: str, paths: frozenset[str] | None = None) -> list[str]:
    tree = ast.parse(source)
    dead = dead_statements(tree, paths, {"setup.py": source})
    skipped = {id(child) for node in ast.walk(tree) if id(node) in dead for child in ast.walk(node)}
    return [
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom)) and id(node) not in skipped
    ]


def test_pygame_cython_and_msilib_branches_are_dead_when_c_is_generated() -> None:
    imports = import_lines(PYGAME, GENERATED)

    assert imports == ["import glob, os, sys"]


def test_pygame_cython_branch_runs_when_generated_c_is_missing() -> None:
    # A git checkout has no generated C, so the build really imports Cython.
    imports = import_lines(PYGAME, frozenset({"setup.py", "src_c/pypm.c"}))

    assert "from Cython.Build.Dependencies import create_extension_list" in imports
    assert "import msilib" not in imports


def test_unknown_file_listing_keeps_the_branch() -> None:
    assert "from Cython.Build.Dependencies import create_extension_list" in import_lines(
        PYGAME, None
    )


@pytest.mark.parametrize(
    "condition",
    [
        '"bdist_wheel" in sys.argv',
        '"egg_info" in sys.argv',
        '"sdist" in sys.argv',
        'sys.argv[1] == "build_ext"',
        '"cython" not in sys.argv',
        'not ("cython" in sys.argv)',
        "some_function()",
        'os.environ.get("BUILD_CYTHON")',
        '"cython" in sys.argv or os.environ.get("X")',
    ],
)
def test_conditions_a_build_may_meet_keep_their_branch(condition: str) -> None:
    source = f"import os, sys\nif {condition}:\n    import Cython\n"

    assert dead_lines(source, frozenset({"setup.py"})) == []


@pytest.mark.parametrize(
    "condition",
    [
        '"bdist_msi" in sys.argv',
        '"cython" in sys.argv and os.environ.get("X")',
        'sys.argv[1] == "cython"',
        'sys.argv[1] in ("cython", "docs")',
        '"--cython" in sys.argv',
        'any(arg in sys.argv for arg in ["cython", "cython_only"])',
        'os.path.exists("missing.txt")',
        'glob.glob("gen/*.pyx")',
    ],
)
def test_conditions_a_build_never_meets_make_the_branch_dead(condition: str) -> None:
    source = f"import glob, os, sys\nif {condition}:\n    import Cython\n"

    assert dead_lines(source, frozenset({"setup.py"})) == [3]


def test_else_branch_of_a_dead_condition_runs() -> None:
    source = 'import sys\nif "cython" in sys.argv:\n    import Cython\nelse:\n    import numpy\n'

    assert import_lines(source, frozenset()) == ["import sys", "import numpy"]


def test_code_that_adds_unknown_arguments_disables_argv_reasoning() -> None:
    source = (
        "import os, sys\nsys.argv.extend(os.environ.get('ARGS', '').split())\n"
        'if "cython" in sys.argv:\n    import Cython\n'
    )

    assert dead_lines(source, frozenset()) == []


def test_literal_arguments_added_to_argv_count_as_present() -> None:
    source = 'import sys\nsys.argv.append("cython")\nif "cython" in sys.argv:\n    import Cython\n'

    assert dead_lines(source, frozenset()) == []


def test_flag_set_in_a_loop_or_try_is_unknown() -> None:
    source = textwrap.dedent(
        """
        import sys
        flag = False
        for arg in sys.argv:
            if arg == "x":
                flag = True
        try:
            other = False
            import thing
            other = True
        except ImportError:
            pass
        if flag:
            import a
        if other:
            import b
        """
    )

    assert dead_lines(source, frozenset()) == []


def test_flag_changed_through_global_is_unknown() -> None:
    source = textwrap.dedent(
        """
        import sys
        enabled = False
        def enable():
            global enabled
            enabled = True
        enable()
        if enabled:
            import Cython
        """
    )

    assert dead_lines(source, frozenset()) == []


def test_helper_that_returns_true_outside_the_argv_check_is_not_trusted() -> None:
    source = textwrap.dedent(
        """
        import sys
        def wants(name):
            if name in sys.argv:
                return True
            return True
        if wants("cython"):
            import Cython
        """
    )

    assert dead_lines(source, frozenset()) == []
