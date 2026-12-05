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


GEN = frozenset({"setup.py", "src/gen.c", "src/other.c", "build_tools/helper.py"})


@pytest.mark.parametrize(
    "prelude, exists",
    [
        (
            "HERE = os.path.dirname(os.path.abspath(__file__))",
            'os.path.exists(os.path.join(HERE, "src", "gen.c"))',
        ),
        (
            "HERE = os.path.abspath(os.path.dirname(__file__))",
            'os.path.isfile(os.path.join(HERE, "src/gen.c"))',
        ),
        (
            "HERE = os.path.dirname(os.path.realpath(__file__))",
            'os.path.isdir(os.path.join(HERE, "src"))',
        ),
        ("ROOT = Path(__file__).resolve().parent", '(ROOT / "src" / "gen.c").exists()'),
        ("SRC = Path(__file__).parent / 'src'", "SRC.is_dir()"),
        ("SRC = os.path.join(os.getcwd(), 'src')", 'os.path.exists(os.path.join(SRC, "gen.c"))'),
    ],
)
def test_here_relative_paths_are_resolved(prelude: str, exists: str) -> None:
    source = (
        f"import glob, os, sys\nfrom pathlib import Path\n{prelude}\n"
        f"if not {exists}:\n    import Cython\n"
    )

    assert dead_lines(source, GEN) == [5]
    assert dead_lines(source, frozenset({"setup.py"})) == []


def test_here_relative_glob_is_resolved() -> None:
    source = (
        "import glob, os\nHERE = os.path.dirname(__file__)\n"
        'if not glob.glob(os.path.join(HERE, "src", "*.c")):\n    import Cython\n'
    )

    assert dead_lines(source, GEN) == [4]
    assert dead_lines(source, frozenset({"setup.py", "src/a.pyx"})) == []


def test_file_in_a_subdirectory_resolves_from_its_own_directory() -> None:
    source = (
        "import os\nHERE = os.path.dirname(__file__)\n"
        'if not os.path.exists(os.path.join(HERE, "..", "src", "gen.c")):\n    import Cython\n'
    )
    tree = ast.parse(source)

    dead = dead_statements(tree, GEN, {"build_tools/helper.py": source}, "build_tools/helper.py")

    assert [node.lineno for node in ast.walk(tree) if id(node) in dead] == [4]


@pytest.mark.parametrize(
    "condition",
    [
        'os.path.join(HERE, "..", "..", "gen.c")',  # outside the sdist
        "os.path.join(HERE, name)",  # unknown part
        'os.path.join(ELSEWHERE, "gen.c")',  # unknown base
    ],
)
def test_unresolvable_paths_keep_the_branch(condition: str) -> None:
    source = (
        "import os\nHERE = os.path.dirname(__file__)\nname = input()\n"
        f"if os.path.exists({condition}):\n    import Cython\n"
    )

    assert dead_lines(source, GEN) == []


def test_base_reassigned_in_an_unknown_branch_is_unknown() -> None:
    source = (
        "import os\nHERE = os.path.dirname(__file__)\n"
        'if os.environ.get("X"):\n    HERE = os.environ["X"]\n'
        'if os.path.exists(os.path.join(HERE, "missing.c")):\n    import Cython\n'
    )

    assert dead_lines(source, GEN) == []


# Trimmed from uvloop 0.22.1 and asyncpg 0.29.0: a flag starts false, a loop over
# Extension.sources sets it only when a .pyx file has no matching .c, and the
# Cython import sits behind that flag inside build_ext.finalize_options.
CYTHONIZE_LOOP = textwrap.dedent(
    """
    import os
    from setuptools import setup, Extension

    class build_ext:
        def finalize_options(self):
            need_cythonize = self.cython_always
            for extension in self.distribution.ext_modules:
                for i, sfile in enumerate(extension.sources):
                    if sfile.endswith('.pyx'):
                        prefix, ext = os.path.splitext(sfile)
                        cfile = prefix + '.c'
                        if os.path.exists(cfile) and not self.cython_always:
                            extension.sources[i] = cfile
                        else:
                            need_cythonize = True
            if need_cythonize:
                import pkg_resources

    setup(ext_modules=[Extension("pkg.loop", sources=["pkg/loop.pyx"])])
    """
)

ASYNC_PG_LOOP = textwrap.dedent(
    """
    import os
    import setuptools

    class build_ext:
        def initialize_options(self):
            if os.environ.get("ASYNCPG_DEBUG"):
                self.cython_always = True
            else:
                self.cython_always = False

        def finalize_options(self):
            if not self.cython_always:
                self.cython_always = bool(os.environ.get("ASYNCPG_BUILD_CYTHON_ALWAYS"))
            need_cythonize = self.cython_always
            for extension in self.distribution.ext_modules:
                for i, sfile in enumerate(extension.sources):
                    if sfile.endswith('.pyx'):
                        prefix, ext = os.path.splitext(sfile)
                        cfile = prefix + '.c'
                        if os.path.exists(cfile) and not self.cython_always:
                            extension.sources[i] = cfile
                        else:
                            need_cythonize = True
            if need_cythonize:
                import pkg_resources

    setuptools.setup(
        ext_modules=[
            setuptools.extension.Extension(
                "pkg.pgproto", ["pkg/pgproto.pyx"]
            ),
            setuptools.extension.Extension(
                "pkg.protocol",
                ["pkg/record.c", "pkg/protocol.pyx"],
            ),
        ]
    )
    """
)


def test_cythonize_loop_is_dead_when_generated_c_is_shipped() -> None:
    paths = frozenset({"setup.py", "pkg/loop.pyx", "pkg/loop.c"})

    assert "import pkg_resources" not in import_lines(CYTHONIZE_LOOP, paths)


def test_cythonize_loop_runs_when_generated_c_is_missing() -> None:
    paths = frozenset({"setup.py", "pkg/loop.pyx"})

    assert "import pkg_resources" in import_lines(CYTHONIZE_LOOP, paths)


def test_cythonize_loop_is_unknown_without_a_file_list() -> None:
    assert "import pkg_resources" in import_lines(CYTHONIZE_LOOP, None)


def test_asyncpg_style_loop_is_dead_when_every_pyx_has_c() -> None:
    paths = frozenset(
        {
            "setup.py",
            "pkg/pgproto.pyx",
            "pkg/pgproto.c",
            "pkg/protocol.pyx",
            "pkg/protocol.c",
            "pkg/record.c",
        }
    )

    assert "import pkg_resources" not in import_lines(ASYNC_PG_LOOP, paths)


def test_asyncpg_style_loop_runs_when_one_c_file_is_missing() -> None:
    paths = frozenset(
        {"setup.py", "pkg/pgproto.pyx", "pkg/pgproto.c", "pkg/protocol.pyx", "pkg/record.c"}
    )

    assert "import pkg_resources" in import_lines(ASYNC_PG_LOOP, paths)


def test_sources_from_an_unknown_variable_keep_the_import() -> None:
    source = textwrap.dedent(
        """
        import os
        from setuptools import setup, Extension

        class build_ext:
            def finalize_options(self):
                need_cythonize = False
                for sfile in extra_sources:
                    if sfile.endswith(".pyx"):
                        prefix, ext = os.path.splitext(sfile)
                        if not os.path.exists(prefix + ".c"):
                            need_cythonize = True
                if need_cythonize:
                    import pkg_resources

        setup(ext_modules=[Extension("pkg.loop", sources=["pkg/loop.pyx"])])
        """
    )

    assert "import pkg_resources" in import_lines(
        source, frozenset({"setup.py", "pkg/loop.pyx", "pkg/loop.c"})
    )
