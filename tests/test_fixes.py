"""Tests for the fix snippets."""

from __future__ import annotations

from canibuild.fixes import fixes_for
from canibuild.model import Finding, Severity


def finding(**changes: object) -> Finding:
    values: dict[str, object] = {
        "package": "flatdict",
        "version": "4.0.1",
        "severity": Severity.ERROR,
        "rule": "pkg-resources",
        "message": "setup.py imports pkg_resources",
        "build_constraint": "setuptools<82",
    }
    values.update(changes)
    return Finding(**values)  # type: ignore[arg-type]


def snippets(result: tuple, tool: str) -> list[str]:
    return [fix.snippet for fix in result if fix.tool == tool]


def test_uv_constraint_snippets() -> None:
    result = fixes_for(finding(), upgrade_to=None, tools=["uv"])

    assert [fix.summary for fix in result] == [
        "Constrain setuptools in flatdict's build (pyproject.toml)",
        "Or constrain it for every build (pyproject.toml)",
    ]
    assert snippets(result, "uv") == [
        '[tool.uv.extra-build-dependencies]\nflatdict = ["setuptools<82"]',
        '[tool.uv]\nbuild-constraint-dependencies = ["setuptools<82"]',
    ]


def test_uv_pip_constraint_snippet() -> None:
    result = fixes_for(finding(), upgrade_to=None, tools=["uv pip"])

    assert result[0].summary == "Pass a build constraints file"
    assert result[0].snippet == (
        "echo 'setuptools<82' > build-constraints.txt\n"
        "uv pip install -b build-constraints.txt -r requirements.txt"
    )


def test_pip_constraint_snippets() -> None:
    result = fixes_for(finding(), upgrade_to=None, tools=["pip"])

    assert [fix.summary for fix in result] == [
        "Pass a build constraints file (pip 25.3+)",
        "pip older than 25.3: use PIP_CONSTRAINT (ignored for builds since pip 26.2)",
    ]
    assert snippets(result, "pip") == [
        "echo 'setuptools<82' > build-constraints.txt\n"
        "pip install --build-constraint build-constraints.txt -r requirements.txt",
        "echo 'setuptools<82' > build-constraints.txt\n"
        "PIP_CONSTRAINT=build-constraints.txt pip install -r requirements.txt",
    ]


def test_poetry_constraint_snippet() -> None:
    result = fixes_for(finding(), upgrade_to=None, tools=["poetry"])

    assert result[0].summary == (
        "Constrain setuptools in flatdict's build (Poetry 2.3+, pyproject.toml), then poetry lock"
    )
    assert result[0].snippet == (
        '[tool.poetry.build-constraints]\nflatdict = { setuptools = "<82" }'
    )


def test_upgrade_fix_comes_first_and_deduplicates_lines() -> None:
    result = fixes_for(
        finding(rule="no-installable-file", build_constraint=None),
        upgrade_to="4.1.0",
        tools=["uv", "pip", "uv pip", "poetry"],
    )

    assert result[0].tool == "any"
    assert result[0].summary == (
        "Upgrade flatdict to 4.1.0, the first newer release with a wheel for this target"
    )
    assert result[0].snippet.splitlines() == [
        "uv lock --upgrade-package 'flatdict>=4.1.0'",
        "flatdict>=4.1.0  # in requirements",
        "poetry add 'flatdict>=4.1.0'",
    ]


def test_missing_requirement_fixes() -> None:
    missing = finding(
        rule="missing-build-requires",
        build_constraint=None,
        missing_requirement="numpy",
    )

    uv = fixes_for(missing, upgrade_to=None, tools=["uv"])
    assert uv[0].summary == "Add numpy to flatdict's build (pyproject.toml)"
    assert uv[0].snippet == ('[tool.uv.extra-build-dependencies]\nflatdict = ["numpy"]')

    pip = fixes_for(missing, upgrade_to=None, tools=["pip"])
    assert pip[0].snippet == (
        "pip install numpy && pip install --no-build-isolation flatdict==4.0.1"
    )

    uv_pip = fixes_for(missing, upgrade_to=None, tools=["uv pip"])
    assert uv_pip[0].snippet == (
        "uv pip install numpy && uv pip install --no-build-isolation flatdict==4.0.1"
    )

    poetry = fixes_for(missing, upgrade_to=None, tools=["poetry"])
    assert poetry == ()


def test_no_build_fix_allows_building_from_source() -> None:
    result = fixes_for(
        finding(rule="no-build", build_constraint=None),
        upgrade_to="4.1.0",
        tools=["uv"],
    )

    assert result[0].summary.startswith("Upgrade flatdict to 4.1.0,")
    assert result[1].tool == "any"
    assert result[1].summary == "Allow building flatdict from source"
    assert result[1].snippet == "remove flatdict from no-build / --only-binary"
    assert len(result) == 2


def test_no_build_does_not_emit_build_constraint_fixes() -> None:
    result = fixes_for(
        finding(rule="no-build", build_constraint="setuptools<82"),
        upgrade_to=None,
        tools=["uv", "pip", "poetry"],
    )

    assert [fix.tool for fix in result] == ["any"]


def test_fixes_are_limited_to_the_requested_tools() -> None:
    result = fixes_for(finding(), upgrade_to=None, tools=["poetry"])

    assert {fix.tool for fix in result} == {"poetry"}


def test_pip_snippets_name_the_lockfile_being_checked() -> None:
    finding = Finding(
        package="flatdict",
        version="4.0.1",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="m",
        build_constraint="setuptools<82",
    )

    fixes = fixes_for(finding, upgrade_to=None, tools=("pip", "uv pip"), lockfile="pylock.toml")

    assert all(fix.snippet.endswith("-r pylock.toml") for fix in fixes)


def test_c_api_removed_fix_names_the_symbol() -> None:
    removed = finding(
        rule="c-api-removed",
        build_constraint=None,
        message="src/ext.c calls PyWeakref_GetObject, which Python 3.15 removed",
    )

    result = fixes_for(removed, upgrade_to=None, tools=["pip"])

    assert len(result) == 1
    assert result[0].tool == "any"
    assert result[0].summary == (
        "Use a Python version before 3.15 for this package, or a release "
        "that no longer calls PyWeakref_GetObject"
    )
    assert result[0].snippet == ""


def test_free_threading_limited_api_fix() -> None:
    limited = finding(
        rule="free-threading-limited-api",
        build_constraint=None,
    )

    result = fixes_for(limited, upgrade_to=None, tools=["uv"])

    assert len(result) == 1
    assert result[0].tool == "any"
    assert result[0].summary == (
        "Use the regular (GIL) build of Python for this package, or "
        "Python 3.15t, where the limited API works"
    )
    assert result[0].snippet == ""


def test_upgrade_fix_for_a_declared_pin_does_not_edit_requirements() -> None:
    result = fixes_for(
        finding(via="xmlmerge==1.1.4", package="pandas", version="1.3.4"),
        upgrade_to="2.1.1",
        tools=["pip", "uv pip"],
    )

    assert result[0].tool == "any"
    assert result[0].summary == (
        "pandas 2.1.1 would install cleanly, but xmlmerge==1.1.4 pins pandas==1.3.4"
    )
    assert result[0].snippet == ""
    assert all("pandas>=" not in fix.snippet for fix in result)


def test_c_api_removed_fix_uses_the_cited_version_and_verb() -> None:
    removed = finding(
        rule="c-api-removed",
        build_constraint=None,
        message=(
            "ast27/Include/asdl.h uses PyArena, which Python 3.10 removed from the "
            "public C API (use a local typedef or the internal C API)"
        ),
    )

    result = fixes_for(removed, upgrade_to=None, tools=["pip"])

    assert len(result) == 1
    assert result[0].summary == (
        "Use a Python version before 3.10 for this package, or a release "
        "that no longer uses PyArena"
    )


def test_free_threading_abi3_tag_fix() -> None:
    limited = finding(
        rule="free-threading-limited-api",
        build_constraint=None,
        message=(
            "tags the built wheel as abi3 (bdist_wheel.get_tag in setup.py) even "
            "on the free-threaded build, so the wheel is not installable on "
            "free-threaded Python 3.13, 3.14, or 3.15 (3.15t needs abi3t)"
        ),
    )

    result = fixes_for(limited, upgrade_to=None, tools=["uv"])

    assert len(result) == 1
    assert "hard-code an abi3 wheel tag" in result[0].summary
    assert "3.15t, where the limited API works" not in result[0].summary
