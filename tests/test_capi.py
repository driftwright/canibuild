"""Tests for the static C API checks."""

from __future__ import annotations

from collections.abc import Callable

from canibuild.capi import check_c_api
from canibuild.sdist import SdistInfo, inspect_sdist

Builder = Callable[[dict[str, str]], tuple[bytes, str]]


def make_info(build_sdist: Builder, files: dict[str, str]) -> SdistInfo:
    archive = {f"demo-1.0/{path}": text for path, text in files.items()}
    data, filename = build_sdist(archive)
    return inspect_sdist(data, filename)


def removed(info: SdistInfo, python: tuple[int, int] = (3, 15)) -> list:
    return check_c_api(info, python=python, free_threaded=False)


def limited(info: SdistInfo, python: tuple[int, int], free_threaded: bool = True) -> list:
    return check_c_api(info, python=python, free_threaded=free_threaded)


def test_unguarded_removed_api_is_flagged_for_315(build_sdist: Builder) -> None:
    info = make_info(
        build_sdist,
        {"src/ext.c": "PyObject *o = PyWeakref_GetObject(ref);\n"},
    )

    hits = removed(info)

    assert len(hits) == 1
    assert hits[0].rule == "c-api-removed"
    assert "PyWeakref_GetObject" in hits[0].message
    assert hits[0].evidence == ("src/ext.c:1: PyObject *o = PyWeakref_GetObject(ref);",)


def test_removed_api_is_not_flagged_for_314(build_sdist: Builder) -> None:
    info = make_info(build_sdist, {"src/ext.c": "PyWeakref_GetObject(ref);\n"})

    assert removed(info, python=(3, 14)) == []


def test_interpreter_state_get_is_flagged_from_313(build_sdist: Builder) -> None:
    info = make_info(
        build_sdist,
        {"psycopg/utils.c": "istate = _PyInterpreterState_Get();\n"},
    )

    hits = removed(info, python=(3, 13))

    assert len(hits) == 1
    assert hits[0].rule == "c-api-removed"
    assert "_PyInterpreterState_Get" in hits[0].message
    assert "Python 3.13" in hits[0].message
    assert "PyInterpreterState_Get" in hits[0].message
    assert hits[0].evidence[0].startswith("psycopg/utils.c:1:")
    assert removed(info, python=(3, 12)) == []
    assert len(removed(info, python=(3, 14))) == 1
    assert len(removed(info, python=(3, 15))) == 1


def test_interpreter_state_get_macro_is_not_flagged(build_sdist: Builder) -> None:
    info = make_info(build_sdist, {"src/ext.c": "istate = _PyInterpreterState_GET();\n"})

    assert removed(info, python=(3, 13)) == []
    assert removed(info, python=(3, 15)) == []


def test_interpreter_state_get_is_not_flagged_when_version_guarded(
    build_sdist: Builder,
) -> None:
    source = "#if PY_VERSION_HEX < 0x030D0000\n_PyInterpreterState_Get();\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info, python=(3, 13)) == []


def test_interpreter_state_get_behind_a_live_python_38_guard_is_flagged(
    build_sdist: Builder,
) -> None:
    # psycopg2-binary 2.9.9: the call is under #if PY_VERSION_HEX >= 0x03080000,
    # which is taken on every 3.13+ build.
    source = (
        "#if PY_VERSION_HEX >= 0x03080000\n"
        "return _PyInterpreterState_Get() == PyInterpreterState_Main();\n"
        "#endif\n"
    )
    info = make_info(build_sdist, {"psycopg/utils.c": source})

    hits = removed(info, python=(3, 13))
    assert len(hits) == 1
    assert "_PyInterpreterState_Get" in hits[0].message
    assert len(removed(info, python=(3, 14))) == 1
    assert removed(info, python=(3, 12)) == []


def test_version_hex_guard_that_varies_within_a_minor_is_not_flagged(
    build_sdist: Builder,
) -> None:
    # 0x030D00A1 is 3.13.0a1; some 3.13 builds are below it, some are not.
    source = "#if PY_VERSION_HEX < 0x030D00A1\n_PyInterpreterState_Get();\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info, python=(3, 13)) == []


def test_removed_api_in_a_live_elif_version_hex_branch_is_flagged(
    build_sdist: Builder,
) -> None:
    source = (
        "#if PY_VERSION_HEX < 0x03080000\n"
        "old();\n"
        "#elif PY_VERSION_HEX >= 0x03080000\n"
        "return _PyInterpreterState_Get();\n"
        "#endif\n"
    )
    info = make_info(build_sdist, {"src/ext.c": source})

    assert len(removed(info, python=(3, 13))) == 1
    assert len(removed(info, python=(3, 14))) == 1
    assert removed(info, python=(3, 12)) == []


def test_removed_api_in_a_dead_elif_version_hex_branch_is_not_flagged(
    build_sdist: Builder,
) -> None:
    source = (
        "#if PY_VERSION_HEX < 0x03080000\n"
        "old();\n"
        "#elif PY_VERSION_HEX < 0x030D0000\n"
        "_PyInterpreterState_Get();\n"
        "#endif\n"
    )
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info, python=(3, 13)) == []
    assert removed(info, python=(3, 15)) == []


def test_removed_api_behind_a_live_minor_version_guard_is_flagged(
    build_sdist: Builder,
) -> None:
    source = "#if PY_MINOR_VERSION >= 8\n_PyInterpreterState_Get();\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    hits = removed(info, python=(3, 13))
    assert len(hits) == 1
    assert "_PyInterpreterState_Get" in hits[0].message
    assert len(removed(info, python=(3, 14))) == 1
    assert removed(info, python=(3, 12)) == []


def test_removed_api_behind_a_dead_minor_version_guard_is_not_flagged(
    build_sdist: Builder,
) -> None:
    source = "#if PY_MINOR_VERSION < 13\n_PyInterpreterState_Get();\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info, python=(3, 13)) == []
    assert removed(info, python=(3, 15)) == []


def test_removed_api_in_else_of_a_dead_minor_version_guard_is_flagged(
    build_sdist: Builder,
) -> None:
    source = "#if PY_MINOR_VERSION < 8\nold();\n#else\n_PyInterpreterState_Get();\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert len(removed(info, python=(3, 13))) == 1


def test_removed_api_behind_major_and_minor_guard_is_flagged(
    build_sdist: Builder,
) -> None:
    source = (
        "#if PY_MAJOR_VERSION == 3 && PY_MINOR_VERSION >= 8\n_PyInterpreterState_Get();\n#endif\n"
    )
    info = make_info(build_sdist, {"src/ext.c": source})

    assert len(removed(info, python=(3, 13))) == 1
    assert removed(info, python=(3, 12)) == []


def test_unknown_elif_condition_is_not_flagged(build_sdist: Builder) -> None:
    source = (
        "#if PY_VERSION_HEX < 0x03080000\n"
        "old();\n"
        "#elif defined(SOMETHING_CUSTOM)\n"
        "_PyInterpreterState_Get();\n"
        "#endif\n"
    )
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info, python=(3, 13)) == []
    assert removed(info, python=(3, 15)) == []


def test_removed_api_is_not_flagged_when_version_guarded(build_sdist: Builder) -> None:
    source = "#if PY_VERSION_HEX < 0x030F0000\nPyWeakref_GetObject(ref);\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info) == []


def test_removed_api_in_comments_and_strings_is_not_flagged(build_sdist: Builder) -> None:
    source = (
        "/* PyWeakref_GetObject(ref); */\n"
        "// PyWeakref_GetObject(ref);\n"
        'const char *text = "PyWeakref_GetObject(ref)";\n'
    )
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info) == []


def test_removed_api_defined_by_the_project_is_not_flagged(build_sdist: Builder) -> None:
    source = "#define PyWeakref_GetObject(ref) PyWeakref_GetRef(ref)\nPyWeakref_GetObject(ref);\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info) == []


def test_removed_api_in_an_else_branch_of_a_version_guard_is_not_flagged(
    build_sdist: Builder,
) -> None:
    source = "#if PY_VERSION_HEX >= 0x030F0000\n#else\nPyWeakref_GetObject(ref);\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert removed(info) == []


def test_removed_api_in_a_cpp_file_is_flagged(build_sdist: Builder) -> None:
    info = make_info(build_sdist, {"src/ext.cpp": "PyWeakref_GetObject(ref);\n"})

    hits = removed(info)

    assert [hit.rule for hit in hits] == ["c-api-removed"]
    assert hits[0].evidence[0].startswith("src/ext.cpp:1:")


def test_setup_cfg_limited_api_is_flagged_for_free_threaded_313_and_314(
    build_sdist: Builder,
) -> None:
    info = make_info(
        build_sdist,
        {"setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n"},
    )

    for python in ((3, 13), (3, 14)):
        hits = limited(info, python)
        assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
        assert hits[0].message == (
            "builds with the limited C API (py_limited_api=cp39 in setup.cfg), "
            "which free-threaded Python 3.13 and 3.14 can't compile"
        )
        assert hits[0].evidence[0].startswith("setup.cfg:2:")


def test_setup_cfg_limited_api_is_not_flagged_for_regular_314_or_315t(
    build_sdist: Builder,
) -> None:
    info = make_info(
        build_sdist,
        {"setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n"},
    )

    assert limited(info, (3, 14), free_threaded=False) == []
    assert limited(info, (3, 15), free_threaded=True) == []


def test_setup_py_options_dict_limited_api_is_flagged(build_sdist: Builder) -> None:
    setup_py = (
        "from setuptools import setup\n"
        "setup(name='demo', options={'bdist_wheel': {'py_limited_api': 'cp39'}})\n"
    )
    info = make_info(build_sdist, {"setup.py": setup_py})

    hits = limited(info, (3, 13))

    assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
    assert "py_limited_api=cp39 in setup.py" in hits[0].message
    assert hits[0].evidence[0].startswith("setup.py:2:")


def test_setup_py_options_with_a_non_literal_value_is_not_flagged(
    build_sdist: Builder,
) -> None:
    setup_py = (
        "from setuptools import setup\n"
        "value = 'cp39'\n"
        "setup(name='demo', options={'bdist_wheel': {'py_limited_api': value}})\n"
    )
    info = make_info(build_sdist, {"setup.py": setup_py})

    assert limited(info, (3, 13)) == []


def test_define_macros_limited_api_is_flagged(build_sdist: Builder) -> None:
    setup_py = (
        "from setuptools import Extension, setup\n"
        "setup(ext_modules=[Extension('demo', ['demo.c'], "
        "define_macros=[('Py_LIMITED_API', '0x03090000')])])\n"
    )
    info = make_info(build_sdist, {"setup.py": setup_py})

    hits = limited(info, (3, 14))

    assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
    assert "Py_LIMITED_API in define_macros" in hits[0].message
    assert hits[0].evidence[0].startswith("setup.py:2:")


def test_c_source_limited_api_define_is_flagged_when_unguarded(
    build_sdist: Builder,
) -> None:
    info = make_info(
        build_sdist,
        {"src/ext.c": "#define Py_LIMITED_API 0x03090000\n"},
    )

    hits = limited(info, (3, 13))

    assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
    assert "Py_LIMITED_API in src/ext.c" in hits[0].message
    assert hits[0].evidence[0].startswith("src/ext.c:1:")


def test_c_source_limited_api_define_is_not_flagged_within_gil_guard(
    build_sdist: Builder,
) -> None:
    source = "#ifndef Py_GIL_DISABLED\n#define Py_LIMITED_API 0x03090000\n#endif\n"
    info = make_info(build_sdist, {"src/ext.c": source})

    assert limited(info, (3, 13)) == []


def test_removed_api_hits_are_one_per_symbol_with_three_locations(
    build_sdist: Builder,
) -> None:
    source = "".join(f"PyWeakref_GetObject(ref{i});\n" for i in range(4))
    info = make_info(build_sdist, {"src/ext.c": source, "src/other.c": source})

    hits = removed(info)

    assert len(hits) == 1
    assert len(hits[0].evidence) == 3


def test_removed_api_behind_a_version_macro_is_not_flagged(build_sdist: Builder) -> None:
    # dbus-python 1.5.1 wraps its version checks in a macro like this one.
    header = (
        "#define DBUSPY_PY_VERSION_AT_LEAST(x, y, z, w) \\\n"
        "    ((PY_MAJOR_VERSION > (x)) || (PY_VERSION_HEX >= 0x030d00c0))\n"
    )
    source = (
        '#include "internal.h"\n'
        "#if !DBUSPY_PY_VERSION_AT_LEAST(3, 13, 0, 0xc0)\n"
        "PyWeakref_GetObject(ref);\n"
        "#endif\n"
    )
    info = make_info(build_sdist, {"src/internal.h": header, "src/ext.c": source})

    assert removed(info) == []


def test_removed_api_shim_in_another_header_is_not_flagged(build_sdist: Builder) -> None:
    header = "#define PyWeakref_GetObject(ref) my_weakref_get(ref)\n"
    source = '#include "compat.h"\nPyWeakref_GetObject(ref);\n'
    info = make_info(build_sdist, {"src/compat.h": header, "src/ext.c": source})

    assert removed(info) == []


def test_removed_api_in_tests_directory_is_not_flagged(build_sdist: Builder) -> None:
    info = make_info(build_sdist, {"tests/capi/ext.c": "PyWeakref_GetObject(ref);\n"})

    assert removed(info) == []


def test_limited_api_define_behind_cython_switch_is_not_flagged(build_sdist: Builder) -> None:
    source = "#if CYTHON_LIMITED_API\n#define Py_LIMITED_API 0x030B0000\n#endif\n"
    info = make_info(build_sdist, {"src/mod.c": source})

    assert limited(info, python=(3, 14)) == []


def test_header_that_no_source_includes_is_not_flagged(build_sdist: Builder) -> None:
    # cffi ships _cffi_include.h for the modules it generates; cffi itself doesn't use it.
    header = "#ifndef Py_DEBUG\n#define Py_LIMITED_API\n#endif\nPyWeakref_GetObject(ref);\n"
    info = make_info(
        build_sdist,
        {"src/backend.c": '#include "Python.h"\nint x;\n', "src/pkg/_include.h": header},
    )

    assert limited(info, python=(3, 14)) == []
    assert removed(info) == []


def test_header_included_by_a_source_is_checked(build_sdist: Builder) -> None:
    info = make_info(
        build_sdist,
        {
            "src/ext.c": "#include <wrap.h>\n",
            "include/wrap.h": '#include "inner.h"\n',
            "include/inner.h": "PyWeakref_GetObject(ref);\n",
        },
    )

    [hit] = removed(info)
    assert hit.evidence == ("include/inner.h:1: PyWeakref_GetObject(ref);",)


def test_c_templates_in_a_pure_setuptools_project_are_not_flagged(build_sdist: Builder) -> None:
    pyproject = (
        '[build-system]\nrequires = ["setuptools>=77"]\n'
        'build-backend = "setuptools.build_meta"\n[project]\nname = "demo"\n'
    )
    files = {"pyproject.toml": pyproject, "pkg/module/source/qtlib.c": "PyWeakref_GetObject(r);\n"}

    assert removed(make_info(build_sdist, files)) == []

    files["pyproject.toml"] += (
        '[tool.setuptools]\next-modules = [{name = "m", sources = ["m.c"]}]\n'
    )
    assert len(removed(make_info(build_sdist, files))) == 1


def test_removed_api_in_swig_optional_code_is_not_flagged(build_sdist: Builder) -> None:
    # sentencepiece 0.2.0's SWIG wrapper; it builds on Python 3.15.
    source = (
        "#if PY_VERSION_HEX>=0x03000000\n#define SWIG_PYTHON_SLOW_GETSET_THIS\n#endif\n"
        "#ifdef SWIGPYTHON_BUILTIN\n# ifdef PyWeakref_CheckProxy\n"
        "  pyobj = PyWeakref_GET_OBJECT(pyobj);\n# endif\n#else\n"
        "#if !defined(SWIG_PYTHON_SLOW_GETSET_THIS)\n"
        "  PyObject *wobj = PyWeakref_GET_OBJECT(pyobj);\n#endif\n#endif\n"
    )
    info = make_info(build_sdist, {"src/wrap.cxx": source})

    assert removed(info) == []


def test_removed_api_under_a_macro_the_build_defines_is_flagged(build_sdist: Builder) -> None:
    source = "#ifdef WITH_WEAKREFS\nPyWeakref_GetObject(ref);\n#endif\n"
    setup_py = (
        "from setuptools import Extension, setup\n"
        'setup(ext_modules=[Extension("m", ["m.c"], define_macros=[("WITH_WEAKREFS", 1)])])\n'
    )
    optional = make_info(build_sdist, {"m.c": source})
    enabled = make_info(build_sdist, {"m.c": source, "setup.py": setup_py})

    assert removed(optional) == []
    assert len(removed(enabled)) == 1


def test_limited_api_define_behind_an_unset_switch_is_not_flagged(build_sdist: Builder) -> None:
    source = "#ifdef USE_STABLE_ABI\n#define Py_LIMITED_API 0x03080000\n#endif\n"

    assert limited(make_info(build_sdist, {"src/mod.c": source}), python=(3, 14)) == []


def test_removed_type_is_cited_ahead_of_a_later_call(build_sdist: Builder) -> None:
    # typed-ast 1.4.1 on 3.15 fails first on PyArena, not PyImport_ImportModuleNoBlock.
    files = {
        "ast27/Include/asdl.h": "asdl_seq *asdl_seq_new(Py_ssize_t size, PyArena *arena);\n",
        "ast27/Include/compile.h": (
            "PyAPI_FUNC(PyFutureFeatures *) PyFuture_FromAST(struct _mod *, const char *);\n"
        ),
        "ast27/Custom/typed_ast.c": ('#include "asdl.h"\nint parse(PyArena *arena);\n'),
        "ast27/Parser/tokenizer.c": (
            '#include "asdl.h"\n#include "compile.h"\nio = PyImport_ImportModuleNoBlock("io");\n'
        ),
    }
    info = make_info(build_sdist, files)

    hits = removed(info, python=(3, 15))
    assert len(hits) == 1
    assert hits[0].rule == "c-api-removed"
    assert "uses PyArena" in hits[0].message
    assert "Python 3.10" in hits[0].message
    assert "also uses PyFutureFeatures" in hits[0].message
    assert "also calls PyImport_ImportModuleNoBlock" in hits[0].message
    assert hits[0].evidence[0].startswith("ast27/Include/asdl.h:")

    hits_312 = removed(info, python=(3, 12))
    assert len(hits_312) == 1
    assert "uses PyArena" in hits_312[0].message
    assert "PyFutureFeatures" not in hits_312[0].message
    assert "PyImport_ImportModuleNoBlock" not in hits_312[0].message
    assert removed(info, python=(3, 9)) == []


def test_vendored_pyarena_typedef_is_not_flagged(build_sdist: Builder) -> None:
    # typed-ast 1.5.4 vendors PyArena and fails first on PyFutureFeatures.
    files = {
        "ast27/Include/pycore_pyarena.h": "typedef struct _arena PyArena;\n",
        "ast27/Include/pyarena.h": '#include "pycore_pyarena.h"\n',
        "ast27/Include/asdl.h": (
            '#include "pyarena.h"\nasdl_seq *asdl_seq_new(Py_ssize_t size, PyArena *arena);\n'
        ),
        "ast27/Include/compile.h": (
            "PyAPI_FUNC(PyFutureFeatures *) PyFuture_FromAST(struct _mod *, const char *);\n"
        ),
        "ast27/Parser/tokenizer.c": (
            '#include "asdl.h"\n#include "compile.h"\nio = PyImport_ImportModuleNoBlock("io");\n'
        ),
    }
    info = make_info(build_sdist, files)

    hits = removed(info, python=(3, 15))
    assert len(hits) == 1
    assert "uses PyFutureFeatures" in hits[0].message
    assert "Python 3.13" in hits[0].message
    assert "PyArena" not in hits[0].message
    assert "also calls PyImport_ImportModuleNoBlock" in hits[0].message
    assert hits[0].evidence[0].startswith("ast27/Include/compile.h:")
    assert removed(info, python=(3, 12)) == []


_TREE_SITTER_SETUP = (
    "from setuptools import Extension, setup\n"
    "from sysconfig import get_config_var\n"
    "from wheel.bdist_wheel import bdist_wheel\n"
    "macros = [('PY_SSIZE_T_CLEAN', None)]\n"
    "if limited_api := not get_config_var('Py_GIL_DISABLED'):\n"
    "    macros.append(('Py_LIMITED_API', '0x030A0000'))\n"
    "class BdistWheel(bdist_wheel):\n"
    "    def get_tag(self):\n"
    "        python, abi, platform = super().get_tag()\n"
    "        if python.startswith('cp'):\n"
    "            python, abi = 'cp310', 'abi3'\n"
    "        return python, abi, platform\n"
    "setup(\n"
    "    ext_modules=[Extension('_binding', ['binding.c'], define_macros=macros, "
    "py_limited_api=limited_api)],\n"
    "    cmdclass={'bdist_wheel': BdistWheel},\n"
    ")\n"
)


def test_forced_abi3_tag_is_flagged_when_limited_api_is_skipped(build_sdist: Builder) -> None:
    info = make_info(build_sdist, {"setup.py": _TREE_SITTER_SETUP, "binding.c": "int x;\n"})

    hits = limited(info, (3, 14))
    assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
    assert "tags the built wheel as abi3" in hits[0].message
    assert "get_tag" in hits[0].message
    assert hits[0].evidence[0].startswith("setup.py:")
    assert "abi3" in hits[0].evidence[0]
    # A hard-coded abi3 tag is also unusable on 3.15t (PEP 803 needs abi3t).
    hits_315t = limited(info, (3, 15))
    assert [hit.rule for hit in hits_315t] == ["free-threading-limited-api"]
    assert "tags the built wheel as abi3" in hits_315t[0].message
    assert limited(info, (3, 14), free_threaded=False) == []
    assert limited(info, (3, 15), free_threaded=False) == []


def test_forced_abi3_tag_is_not_flagged_when_get_tag_checks_gil(build_sdist: Builder) -> None:
    setup = _TREE_SITTER_SETUP.replace(
        "if python.startswith('cp'):",
        "if python.startswith('cp') and not get_config_var('Py_GIL_DISABLED'):",
    )
    info = make_info(build_sdist, {"setup.py": setup, "binding.c": "int x;\n"})

    assert limited(info, (3, 14)) == []


def test_unguarded_limited_api_is_preferred_over_a_forced_abi3_tag(build_sdist: Builder) -> None:
    # tree-sitter 0.23-era: always sets Py_LIMITED_API, and also force-tags abi3.
    setup = (
        "from setuptools import Extension, setup\n"
        "from wheel.bdist_wheel import bdist_wheel\n"
        "class BdistWheel(bdist_wheel):\n"
        "    def get_tag(self):\n"
        "        python, abi, platform = super().get_tag()\n"
        "        if python.startswith('cp'):\n"
        "            python, abi = 'cp39', 'abi3'\n"
        "        return python, abi, platform\n"
        "setup(\n"
        "    ext_modules=[Extension('_binding', ['binding.c'], "
        "define_macros=[('Py_LIMITED_API', '0x03090000')], py_limited_api=True)],\n"
        "    cmdclass={'bdist_wheel': BdistWheel},\n"
        ")\n"
    )
    info = make_info(build_sdist, {"setup.py": setup, "binding.c": "int x;\n"})

    hits = limited(info, (3, 14))
    assert [hit.rule for hit in hits] == ["free-threading-limited-api"]
    assert "builds with the limited C API" in hits[0].message
    assert "tags the built wheel" not in hits[0].message
