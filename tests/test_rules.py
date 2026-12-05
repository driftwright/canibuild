"""Tests for the build rules."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from packaging.version import Version

from canibuild.model import Severity
from canibuild.rules import BUILD_TOOLS_NEEDING_PKG_RESOURCES, analyze, build_env
from canibuild.sdist import MAX_FILES, SdistInfo, inspect_sdist

Builder = Callable[[dict[str, str]], tuple[bytes, str]]
SETUPTOOLS = [Version("84.2.1"), Version("81.0.0")]


def files(
    setup_py: str,
    *,
    pyproject: str | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    result = {"demo-1.0/setup.py": setup_py}
    if pyproject is not None:
        result["demo-1.0/pyproject.toml"] = pyproject
    for path, text in (extra or {}).items():
        result[f"demo-1.0/{path}"] = text
    return result


def inspect(
    build_sdist: Builder,
    setup_py: str,
    *,
    pyproject: str | None = None,
    extra: dict[str, str] | None = None,
) -> SdistInfo:
    data, filename = build_sdist(files(setup_py, pyproject=pyproject, extra=extra))
    return inspect_sdist(data, filename)


def findings(
    build_sdist: Builder,
    setup_py: str,
    *,
    pyproject: str | None = None,
    extra: dict[str, str] | None = None,
    python: tuple[int, int] = (3, 11),
    setuptools_versions: Sequence[Version] = SETUPTOOLS,
    numpy_versions: Sequence[Version] = (),
    tool_versions: dict[str, Sequence[Version]] | None = None,
    free_threaded: bool = False,
) -> list:
    return analyze(
        inspect(build_sdist, setup_py, pyproject=pyproject, extra=extra),
        package="demo",
        version="1.0",
        python=python,
        setuptools_versions=setuptools_versions,
        numpy_versions=numpy_versions,
        tool_versions=tool_versions,
        free_threaded=free_threaded,
    )


def by_rule(result: list, rule: str) -> list:
    return [finding for finding in result if finding.rule == rule]


def test_pkg_resources_is_found_when_setup_py_is_listed_late(build_sdist: Builder) -> None:
    """pandas 1.3.4 and 1.5.3 put setup.py after hundreds of .py files."""

    archive: dict[str, str] = {
        f"demo-1.0/pkg/mod_{index:04d}.py": f"value = {index}\n" for index in range(MAX_FILES + 50)
    }
    archive["demo-1.0/setup.cfg"] = "[metadata]\nname = demo\n"
    archive["demo-1.0/setup.py"] = (
        "from pkg_resources import parse_version\nfrom setuptools import setup\nsetup()\n"
    )
    info = inspect_sdist(*build_sdist(archive))
    result = analyze(
        info,
        package="demo",
        version="1.0",
        python=(3, 11),
        setuptools_versions=SETUPTOOLS,
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR


def test_flatdict_pkg_resources_is_an_error(build_sdist: Builder) -> None:

    result = findings(
        build_sdist,
        "import pkg_resources\nfrom setuptools import setup\nsetup()\n",
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    finding = matches[0]
    assert finding.severity is Severity.ERROR
    assert finding.build_constraint == "setuptools<82"
    assert finding.evidence == ("setup.py:1: import pkg_resources",)
    assert finding.message == (
        "setup.py imports pkg_resources, which setuptools 82 removed; "
        "a fresh build gets setuptools 84.2.1"
    )


def test_pkg_resources_is_fine_when_the_build_caps_setuptools(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import pkg_resources\n",
        pyproject='[build-system]\nrequires = ["setuptools<81"]\n'
        'build-backend = "setuptools.build_meta"\n',
        setuptools_versions=[Version("84.2.1"), Version("81.0.0"), Version("80.9.0")],
    )

    assert not by_rule(result, "pkg-resources")


def test_guarded_pkg_resources_is_ignored(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "try:\n    import pkg_resources\nexcept ImportError:\n    pkg_resources = None\n",
    )

    assert not by_rule(result, "pkg-resources")


def test_local_module_imports_are_followed(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import mypkg\nfrom setuptools import setup\nsetup()\n",
        extra={"mypkg/__init__.py": "import pkg_resources\n"},
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].evidence == ("mypkg/__init__.py:1: import pkg_resources",)


def test_non_setuptools_backend_has_no_setup_py_findings(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import pkg_resources\n",
        pyproject='[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n',
    )

    assert result == []


def test_numpy_distutils_on_python_312(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import numpy.distutils\n",
        python=(3, 12),
        numpy_versions=[Version("2.1.0"), Version("1.26.4")],
    )

    matches = by_rule(result, "numpy-distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].build_constraint is None
    assert matches[0].message == "numpy.distutils does not exist on Python 3.12+"


def test_numpy_distutils_on_python_311_caps_numpy(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import numpy.distutils\n",
        python=(3, 11),
        numpy_versions=[Version("2.1.0"), Version("1.26.4")],
    )

    matches = by_rule(result, "numpy-distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].build_constraint == "numpy<2"


def test_distutils_on_python_312_without_setuptools(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import distutils\n",
        pyproject='[build-system]\nrequires = ["flit_core>=3.2"]\n'
        'build-backend = "flit_core.buildapi"\n',
        python=(3, 12),
    )

    matches = by_rule(result, "distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR


def test_distutils_is_fine_with_setuptools(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import distutils\n", python=(3, 12))

    assert not by_rule(result, "distutils")


def test_old_setuptools_pin_cannot_import_distutils_on_python_312(
    build_sdist: Builder,
) -> None:
    # opencv-python 4.8.0.74 pins setuptools==59.2.0; the isolated build fails
    # with No module named 'distutils' even though setup.py does not import it.
    pyproject = '[build-system]\nrequires = ["setuptools==59.2.0", "scikit-build>=0.14.0"]\n'
    versions = [Version("59.2.0"), Version("60.0.0"), Version("84.2.1")]
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup()\n",
        pyproject=pyproject,
        python=(3, 12),
        setuptools_versions=versions,
    )

    matches = by_rule(result, "distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert "59.2.0" in matches[0].message
    assert "cannot import distutils" in matches[0].message

    # The stdlib still had distutils on 3.11, and setuptools 60 provides it on 3.12+.
    assert not by_rule(
        findings(
            build_sdist,
            "from setuptools import setup\nsetup()\n",
            pyproject=pyproject,
            python=(3, 11),
            setuptools_versions=versions,
        ),
        "distutils",
    )
    assert not by_rule(
        findings(
            build_sdist,
            "from setuptools import setup\nsetup()\n",
            pyproject=('[build-system]\nrequires = ["setuptools==60.0.0"]\n'),
            python=(3, 12),
            setuptools_versions=versions,
        ),
        "distutils",
    )


def test_missing_numpy_build_requirement(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import numpy\n")

    matches = by_rule(result, "missing-build-requires")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].message == (
        "setup.py imports numpy, but the sdist doesn't list it in "
        "build-system.requires, so an isolated build can't import it"
    )


def test_oldest_supported_numpy_provides_numpy(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import numpy\n",
        pyproject='[build-system]\nrequires = ["setuptools>=61", '
        '"oldest-supported-numpy"]\nbuild-backend = "setuptools.build_meta"\n',
    )

    assert not by_rule(result, "missing-build-requires")


def test_unknown_import_is_a_warning(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import some_unknown_package\n")

    matches = by_rule(result, "missing-build-requires")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING


def test_use_2to3_is_an_error(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(use_2to3=True)\n",
    )

    matches = by_rule(result, "setuptools-use-2to3")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].build_constraint == "setuptools<58"


def test_setuptools_test_command_is_a_warning(build_sdist: Builder) -> None:
    # setuptools 72 disabled the test command but still ships the module, so a
    # PEP 517 install of e.g. SQLAlchemy 1.4.50 still succeeds.
    result = findings(build_sdist, "from setuptools.command import test\n")

    matches = by_rule(result, "setuptools-test-command")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING
    assert matches[0].build_constraint == "setuptools<72"
    assert "disabled" in matches[0].message
    assert "still imports" in matches[0].message


def test_native_extension_is_info(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(ext_modules=[])\n",
    )

    matches = by_rule(result, "native-extension")
    assert len(matches) == 1
    assert matches[0].severity is Severity.INFO


def test_unparsable_setup_py_is_a_warning(build_sdist: Builder) -> None:
    result = findings(build_sdist, "def broken(\n")

    assert len(result) == 1
    assert result[0].rule == "setup-py-unparsable"
    assert result[0].severity is Severity.WARNING


def test_deferred_import_is_ignored_for_missing_requires(build_sdist: Builder) -> None:
    result = findings(build_sdist, "def build():\n    import numpy\n")

    assert not by_rule(result, "missing-build-requires")


def test_module_from_a_directory_setup_py_adds_to_sys_path_is_local(
    build_sdist: Builder,
) -> None:
    # psutil's setup.py does this to import psutil/_common.py.
    setup_py = (
        "import os, sys\nHERE = os.path.dirname(__file__)\n"
        'sys.path.insert(0, os.path.join(HERE, "psutil"))\n'
        "from _common import LINUX\nimport _missing\n"
    )
    result = findings(build_sdist, setup_py, extra={"psutil/_common.py": "LINUX = True\n"})

    assert [item.message.split(",")[0] for item in by_rule(result, "missing-build-requires")] == [
        "setup.py imports _missing"
    ]


def test_sys_path_directory_held_in_a_variable_is_followed(build_sdist: Builder) -> None:
    # grpcio: PYTHON_STEM = os.path.join("src", "python", "grpcio"), then
    # sys.path.insert(0, os.path.abspath(PYTHON_STEM)).
    setup_py = (
        "import os, sys\n"
        'PYTHON_STEM = os.path.join("src", "python", "pkg")\n'
        "sys.path.insert(0, os.path.abspath(PYTHON_STEM))\n"
        "import _patch\nimport _missing\n"
    )
    result = findings(build_sdist, setup_py, extra={"src/python/pkg/_patch.py": ""})

    assert [item.message.split(",")[0] for item in by_rule(result, "missing-build-requires")] == [
        "setup.py imports _missing"
    ]


def test_sys_path_directory_outside_the_sdist_is_not_followed(build_sdist: Builder) -> None:
    setup_py = (
        "import os, sys\nHERE = os.path.dirname(os.path.abspath(__file__))\n"
        'sys.path.insert(0, os.path.join(HERE, "..", "other"))\nimport _patch\n'
    )
    result = findings(build_sdist, setup_py, extra={"other/_patch.py": ""})

    assert len(by_rule(result, "missing-build-requires")) == 1


def test_class_body_import_is_ignored_for_missing_requires(build_sdist: Builder) -> None:
    result = findings(build_sdist, "class Build:\n    import numpy\n")

    assert not by_rule(result, "missing-build-requires")


def test_deferred_pkg_resources_is_a_warning(build_sdist: Builder) -> None:
    result = findings(build_sdist, "def build():\n    import pkg_resources\n")

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING
    assert matches[0].build_constraint == "setuptools<82"
    assert matches[0].message.endswith(
        " (inside a function; fails if that code runs during the build)"
    )


def test_except_block_pkg_resources_is_a_warning(build_sdist: Builder) -> None:
    """cryptography 38.0.1 imports pkg_resources only after setup() fails, for debug text."""

    result = findings(
        build_sdist,
        "from setuptools import setup\n"
        "try:\n"
        "    setup()\n"
        "except:\n"
        "    import pkg_resources\n"
        "    raise\n",
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING
    assert matches[0].build_constraint == "setuptools<82"
    assert matches[0].evidence == ("setup.py:5: import pkg_resources",)
    assert matches[0].message.endswith(
        " (inside an except block; fails if that code runs during the build)"
    )


def test_named_except_block_pkg_resources_is_a_warning(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\n"
        "try:\n"
        "    setup()\n"
        "except Exception:\n"
        "    import pkg_resources\n",
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING
    assert matches[0].message.endswith(
        " (inside an except block; fails if that code runs during the build)"
    )


def test_uvloop_style_pkg_resources_is_ignored_when_c_is_shipped(build_sdist: Builder) -> None:
    setup_py = (
        "import os\nfrom setuptools import setup, Extension\n"
        "class build_ext:\n"
        "    def finalize_options(self):\n"
        "        need_cythonize = self.cython_always\n"
        "        for extension in self.distribution.ext_modules:\n"
        "            for i, sfile in enumerate(extension.sources):\n"
        "                if sfile.endswith('.pyx'):\n"
        "                    prefix, ext = os.path.splitext(sfile)\n"
        "                    cfile = prefix + '.c'\n"
        "                    if os.path.exists(cfile) and not self.cython_always:\n"
        "                        extension.sources[i] = cfile\n"
        "                    else:\n"
        "                        need_cythonize = True\n"
        "        if need_cythonize:\n"
        "            import pkg_resources\n"
        'setup(ext_modules=[Extension("pkg.loop", sources=["pkg/loop.pyx"])])\n'
    )

    shipped = findings(
        build_sdist,
        setup_py,
        extra={"pkg/loop.pyx": "", "pkg/loop.c": "/* generated */\n"},
    )
    assert not by_rule(shipped, "pkg-resources")

    missing = findings(build_sdist, setup_py, extra={"pkg/loop.pyx": ""})
    matches = by_rule(missing, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING


def test_module_level_import_wins_over_deferred(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "import pkg_resources\n\ndef build():\n    import pkg_resources\n",
    )

    matches = by_rule(result, "pkg-resources")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].evidence == ("setup.py:1: import pkg_resources",)


def test_deferred_removed_setuptools_api_is_a_warning(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "def build():\n    from setuptools.command import test\n",
    )

    matches = by_rule(result, "setuptools-test-command")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING
    assert matches[0].message.endswith(
        " (inside a function; fails if that code runs during the build)"
    )


def test_deferred_numpy_distutils_is_a_warning(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "def build():\n    import numpy.distutils\n",
        python=(3, 12),
    )

    matches = by_rule(result, "numpy-distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING


def test_deferred_distutils_is_a_warning(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "def build():\n    import distutils\n",
        pyproject='[build-system]\nrequires = ["flit_core>=3.2"]\n'
        'build-backend = "flit_core.buildapi"\n',
        python=(3, 12),
    )

    matches = by_rule(result, "distutils")
    assert len(matches) == 1
    assert matches[0].severity is Severity.WARNING


def test_missing_numpy_sets_missing_requirement(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import numpy\n")

    matches = by_rule(result, "missing-build-requires")
    assert len(matches) == 1
    assert matches[0].missing_requirement == "numpy"


def test_cython_sets_missing_requirement(build_sdist: Builder) -> None:
    result = findings(build_sdist, "from Cython.Build import cythonize\n")

    matches = by_rule(result, "missing-build-requires")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].missing_requirement == "cython"
    assert matches[0].evidence == ("setup.py:1: from Cython.Build import cythonize",)


def test_yaml_sets_distribution_name(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import yaml\n")

    assert by_rule(result, "missing-build-requires")[0].missing_requirement == "pyyaml"


def test_unknown_import_sets_top_level_name(build_sdist: Builder) -> None:
    result = findings(build_sdist, "import some_unknown_package\n")

    assert (
        by_rule(result, "missing-build-requires")[0].missing_requirement == "some_unknown_package"
    )


JPROPERTIES_SETUP = (
    "from setuptools import setup\n"
    'setup(name="jproperties", use_scm_version=True, '
    'setup_requires=["setuptools_scm ~= 3.3"])\n'
)
SCM_VERSIONS = [Version("8.1.0"), Version("3.5.0"), Version("3.3.3")]


def test_old_setuptools_scm_in_setup_requires(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        JPROPERTIES_SETUP,
        tool_versions={"setuptools-scm": SCM_VERSIONS},
    )

    matches = by_rule(result, "build-tool-needs-pkg-resources")
    assert len(matches) == 1
    finding = matches[0]
    assert finding.severity is Severity.ERROR
    assert finding.build_constraint == "setuptools<82"
    assert finding.evidence == ('setup.py:2: setup_requires=["setuptools_scm ~= 3.3"]',)
    assert finding.message == (
        "setup_requires pins setuptools-scm ~=3.3, and setuptools-scm 3.5.0 "
        "imports pkg_resources, which setuptools 82 removed"
    )


def test_new_setuptools_scm_is_fine(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        'from setuptools import setup\nsetup(setup_requires=["setuptools_scm>=7"])\n',
        tool_versions={"setuptools-scm": SCM_VERSIONS},
    )

    assert not by_rule(result, "build-tool-needs-pkg-resources")


def test_setup_requires_evidence_uses_the_string_line(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\n"
        "\n"
        "setup(\n"
        '    name="demo",\n'
        "    setup_requires=[\n"
        '        "setuptools_scm ~= 3.3"\n'
        "    ],\n"
        ")\n",
        tool_versions={"setuptools-scm": SCM_VERSIONS},
    )

    matches = by_rule(result, "build-tool-needs-pkg-resources")
    assert len(matches) == 1
    assert matches[0].evidence == ('setup.py:6: setup_requires=["setuptools_scm ~= 3.3"]',)


def test_build_tool_without_versions_is_skipped(build_sdist: Builder) -> None:
    result = findings(build_sdist, JPROPERTIES_SETUP)

    assert not by_rule(result, "build-tool-needs-pkg-resources")


def test_pbr_in_setup_cfg_needs_pkg_resources(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup()\n",
        extra={"setup.cfg": "[options]\nsetup_requires =\n    pbr ~= 5.11\n"},
        tool_versions={"pbr": [Version("7.0.0"), Version("5.11.1")]},
    )

    matches = by_rule(result, "build-tool-needs-pkg-resources")
    assert len(matches) == 1
    finding = matches[0]
    assert finding.severity is Severity.ERROR
    assert finding.evidence == ("setup.cfg: setup_requires = pbr ~= 5.11",)
    assert finding.message == (
        "setup_requires pins pbr ~=5.11, and pbr 5.11.1 imports pkg_resources, "
        "which setuptools 82 removed"
    )


def test_build_system_requires_source_is_named(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup()\n",
        pyproject='[build-system]\nrequires = ["setuptools>=61", '
        '"setuptools-scm ~= 3.3"]\nbuild-backend = "setuptools.build_meta"\n',
        tool_versions={"setuptools-scm": SCM_VERSIONS},
    )

    matches = by_rule(result, "build-tool-needs-pkg-resources")
    assert len(matches) == 1
    assert matches[0].message.startswith("build-system.requires pins setuptools-scm ~=3.3")
    assert matches[0].evidence == (
        'pyproject.toml: requires = ["setuptools>=61", "setuptools-scm ~= 3.3"]',
    )


def test_build_tools_export_lists_fixed_versions() -> None:
    assert BUILD_TOOLS_NEEDING_PKG_RESOURCES["setuptools-scm"] == Version("6.3.0")
    assert BUILD_TOOLS_NEEDING_PKG_RESOURCES["pbr"] == Version("7.0.0")


def test_build_env_accepts_a_python_tuple(build_sdist: Builder) -> None:
    info = inspect(
        build_sdist,
        "from setuptools import setup\nsetup()\n",
        pyproject="[build-system]\nrequires = [\"setuptools>=61; python_version >= '3.12'\"]\n"
        'build-backend = "setuptools.build_meta"\n',
    )

    assert build_env(info, SETUPTOOLS, python=(3, 11)).setuptools is None
    assert build_env(info, SETUPTOOLS, python=(3, 12)).setuptools == Version("84.2.1")


def test_modules_setuptools_vendors_are_not_missing(build_sdist: Builder) -> None:
    # flash-attn 2.8.3 imports packaging and wheel before torch; only torch fails in a real build.
    setup_py = (
        "from setuptools import setup\n"
        "from packaging.version import parse\n"
        "from wheel.bdist_wheel import bdist_wheel\n"
        "import torch\n"
        "setup(name='demo')\n"
    )
    result = by_rule(findings(build_sdist, setup_py), "missing-build-requires")
    assert [finding.missing_requirement for finding in result] == ["torch"]


def test_vendored_modules_count_as_missing_with_old_setuptools(build_sdist: Builder) -> None:
    setup_py = "from setuptools import setup\nimport packaging\nsetup(name='demo')\n"
    pyproject = '[build-system]\nrequires = ["setuptools<70"]\n'
    result = findings(
        build_sdist,
        setup_py,
        pyproject=pyproject,
        setuptools_versions=[Version("69.5.1")],
    )
    assert [f.missing_requirement for f in by_rule(result, "missing-build-requires")] == [
        "packaging"
    ]


def test_free_threaded_is_passed_to_the_limited_api_check(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(name='demo')\n",
        extra={"setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n"},
        python=(3, 13),
        free_threaded=True,
    )

    matches = by_rule(result, "free-threading-limited-api")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].build_constraint is None
    assert matches[0].missing_requirement is None


def test_free_threaded_limited_api_is_not_reported_without_the_flag(
    build_sdist: Builder,
) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(name='demo')\n",
        extra={"setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n"},
        python=(3, 13),
    )

    assert not by_rule(result, "free-threading-limited-api")


def test_c_api_removed_is_reported_for_315(build_sdist: Builder) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(name='demo')\n",
        extra={"src/ext.c": "PyWeakref_GetObject(ref);\n"},
        python=(3, 15),
    )

    matches = by_rule(result, "c-api-removed")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert matches[0].evidence[0].startswith("src/ext.c:1:")


def test_c_api_removed_interpreter_state_is_reported_for_314(
    build_sdist: Builder,
) -> None:
    result = findings(
        build_sdist,
        "from setuptools import setup\nsetup(name='demo')\n",
        extra={"psycopg/utils.c": "_PyInterpreterState_Get();\n"},
        python=(3, 14),
        free_threaded=True,
    )

    matches = by_rule(result, "c-api-removed")
    assert len(matches) == 1
    assert matches[0].severity is Severity.ERROR
    assert "Python 3.13" in matches[0].message
    assert matches[0].evidence[0].startswith("psycopg/utils.c:1:")
    assert not by_rule(
        findings(
            build_sdist,
            "from setuptools import setup\nsetup(name='demo')\n",
            extra={"psycopg/utils.c": "_PyInterpreterState_Get();\n"},
            python=(3, 12),
        ),
        "c-api-removed",
    )


def test_command_only_imports_in_pygame_setup_py_are_not_reported(build_sdist: Builder) -> None:
    from test_reach import PYGAME

    generated = {"src_c/_sdl2/audio.c": "/* generated */\n", "src_c/pypm.c": "/* generated */\n"}

    assert not by_rule(findings(build_sdist, PYGAME, extra=generated), "missing-build-requires")

    missing_c = by_rule(
        findings(build_sdist, PYGAME, extra={"src_c/pypm.c": "/* generated */\n"}),
        "missing-build-requires",
    )
    assert [item.message.split(",")[0] for item in missing_c] == ["setup.py imports Cython"]


def test_pkg_resources_in_a_command_only_branch_is_not_reported(build_sdist: Builder) -> None:
    setup_py = 'import sys\nif "upload_docs" in sys.argv:\n    import pkg_resources\n'

    assert not by_rule(findings(build_sdist, setup_py), "pkg-resources")
