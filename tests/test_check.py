"""Tests for checking lockfile pins against a target."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from canibuild import sources as sources_module
from canibuild.check import check
from canibuild.model import BuildPolicy, Severity
from canibuild.pypi import FetchError, Index
from canibuild.target import Target
from conftest import make_tar_gz, make_zip

BASE = "https://example.test/pypi"
FILES = "https://files.test"


def file_record(
    filename: str,
    *,
    packagetype: str = "sdist",
    yanked: bool = False,
    requires_python: str | None = None,
) -> dict[str, object]:
    return {
        "filename": filename,
        "url": f"{FILES}/{filename}",
        "packagetype": packagetype,
        "yanked": yanked,
        "requires_python": requires_python,
    }


def release_response(releases: dict[str, list[dict[str, object]]]) -> bytes:
    return json.dumps({"releases": releases}).encode()


class FakeFetcher:
    def __init__(
        self,
        responses: dict[str, bytes],
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self.responses = responses
        self.errors = errors or {}
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url in self.errors:
            raise self.errors[url]
        try:
            return self.responses[url]
        except KeyError:
            raise FetchError(f"{url}: HTTP 404") from None


def index_for(
    responses: dict[str, bytes],
    errors: dict[str, Exception] | None = None,
) -> Index:
    return Index(fetch=FakeFetcher(responses, errors), base_url=BASE)


def write_lock(tmp_path: Path, text: str, name: str = "uv.lock") -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


def package(
    name: str,
    version: str,
    *,
    wheels: list[str] | None = None,
    sdist: str | None = None,
) -> str:
    lines = [
        "[[package]]",
        f'name = "{name}"',
        f'version = "{version}"',
        'source = { registry = "https://pypi.org/simple" }',
    ]
    if sdist is not None:
        lines.append(f'sdist = {{ url = "{FILES}/{sdist}" }}')
    if wheels is not None:
        lines.append("wheels = [")
        lines.extend(f'    {{ url = "{FILES}/{wheel}" }},' for wheel in wheels)
        lines.append("]")
    return "\n".join(lines)


def lock_text(*packages: str) -> str:
    return "version = 1\n\n" + "\n\n".join(packages) + "\n"


def build_sdist(files: dict[str, str]) -> bytes:
    return make_tar_gz(files)


def build_wheel(
    name: str,
    version: str,
    requires: list[str] | None = None,
    *,
    metadata: str | None = None,
) -> bytes:
    if metadata is None:
        lines = [
            "Metadata-Version: 2.1",
            f"Name: {name}",
            f"Version: {version}",
        ]
        if requires is not None:
            lines.extend(f"Requires-Dist: {item}" for item in requires)
        metadata = "\n".join(lines) + "\n"
    return make_zip(
        {
            f"{name}-{version}.dist-info/METADATA": metadata,
            f"{name}-{version}.dist-info/WHEEL": (
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
            ),
            f"{name}/__init__.py": "",
        }
    )


def by_rule(report: object, rule: str) -> list:
    return [finding for finding in report.findings if finding.rule == rule]  # type: ignore[attr-defined]


TARGET = Target.parse(python="3.12", platform="linux-x86_64")


def setuptools_response() -> bytes:
    return release_response(
        {
            "82.0.0": [
                file_record(
                    "setuptools-82.0.0-py3-none-any.whl",
                    packagetype="bdist_wheel",
                    requires_python=">=3.8",
                )
            ]
        }
    )


def test_sdist_only_package_with_pkg_resources_is_an_error(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("flatdict", "4.0.1", sdist="flatdict-4.0.1.tar.gz")),
    )
    sdist = build_sdist(
        {
            "flatdict-4.0.1/setup.py": (
                "import pkg_resources\nfrom setuptools import setup\nsetup()\n"
            )
        }
    )
    index = index_for(
        {
            f"{BASE}/flatdict/json": release_response(
                {
                    "4.0.1": [file_record("flatdict-4.0.1.tar.gz", requires_python=">=3.8")],
                    "4.1.0": [
                        file_record(
                            "flatdict-4.1.0-py3-none-any.whl",
                            packagetype="bdist_wheel",
                            requires_python=">=3.8",
                        )
                    ],
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/flatdict-4.0.1.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    assert report.builds_from_source == 1
    assert report.checked == 0
    finding = by_rule(report, "pkg-resources")[0]
    assert finding.severity is Severity.ERROR
    assert finding.version == "4.0.1"
    assert finding.build_constraint == "setuptools<82"
    assert finding.fixes[0].tool == "any"
    assert finding.fixes[0].summary == (
        "Upgrade flatdict to 4.1.0, the first newer release with a wheel for this target"
    )
    assert finding.fixes[0].snippet == "uv lock --upgrade-package 'flatdict>=4.1.0'"
    assert any(
        fix.tool == "uv" and "extra-build-dependencies" in fix.snippet for fix in finding.fixes
    )


def test_matching_wheel_needs_no_build(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "wheelpkg",
                "1.0.0",
                wheels=["wheelpkg-1.0.0-py3-none-any.whl"],
            )
        ),
    )
    index = index_for({})

    report = check(path, TARGET, index)

    assert report.checked == 1
    assert report.builds_from_source == 0
    assert report.findings == []


def test_cp313_wheel_falls_back_to_a_clean_sdist(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "cpkg",
                "1.0.0",
                wheels=["cpkg-1.0.0-cp313-cp313-linux_x86_64.whl"],
                sdist="cpkg-1.0.0.tar.gz",
            )
        ),
    )
    sdist = build_sdist({"cpkg-1.0.0/setup.py": "from setuptools import setup\nsetup()\n"})
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/cpkg-1.0.0.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    assert report.checked == 0
    assert report.builds_from_source == 1
    assert by_rule(report, "builds-from-source") == []
    finding = by_rule(report, "no-wheel-for-python")[0]
    assert finding.severity is Severity.WARNING
    assert finding.message == (
        "has compiled wheels for cp313 but none for CPython 3.12 on linux-x86_64; "
        "pip/uv will build it from the sdist"
    )


def test_regular_build_wheels_do_not_serve_free_threaded_python(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "cpkg",
                "1.0.0",
                wheels=[
                    "cpkg-1.0.0-cp314-cp314-manylinux_2_17_x86_64.whl",
                    "cpkg-1.0.0-cp39-abi3-manylinux_2_17_x86_64.whl",
                    "cpkg-1.0.0-cp314-cp314-win_amd64.whl",
                ],
                sdist="cpkg-1.0.0.tar.gz",
            )
        ),
    )
    sdist = build_sdist({"cpkg-1.0.0/setup.py": "from setuptools import setup\nsetup()\n"})
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/cpkg-1.0.0.tar.gz": sdist,
        }
    )

    report = check(path, Target.parse("3.14t", "linux-x86_64"), index)

    [finding] = by_rule(report, "no-wheel-for-python")
    assert finding.message == (
        "has compiled wheels for abi3, cp314 but none for CPython 3.14t (free-threaded) "
        "on linux-x86_64; pip/uv will build it from the sdist"
    )
    assert check(path, Target.parse("3.14", "linux-x86_64"), index).findings == []


def test_missing_wheel_note_is_added_to_real_problems(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "cpkg",
                "1.0.0",
                wheels=["cpkg-1.0.0-cp313-cp313-linux_x86_64.whl"],
                sdist="cpkg-1.0.0.tar.gz",
            )
        ),
    )
    sdist = build_sdist({"cpkg-1.0.0/setup.py": "import pkg_resources\n"})
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/cpkg-1.0.0.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    assert by_rule(report, "no-wheel-for-python") == []
    [finding] = by_rule(report, "pkg-resources")
    assert "compiled wheels exist only for cp313" in finding.evidence


def test_windows_only_wheel_without_sdist_is_an_error(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "winonly",
                "1.0.0",
                wheels=["winonly-1.0.0-cp312-cp312-win_amd64.whl"],
            )
        ),
    )
    index = index_for(
        {
            f"{BASE}/winonly/json": release_response(
                {
                    "1.0.0": [
                        file_record(
                            "winonly-1.0.0-cp312-cp312-win_amd64.whl",
                            packagetype="bdist_wheel",
                            requires_python=">=3.8",
                        )
                    ]
                }
            )
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.severity is Severity.ERROR
    assert finding.message == ("no wheel for CPython 3.12 on linux-x86_64 and no sdist")
    assert report.builds_from_source == 0


def _poetry_1_0_lock(tmp_path: Path, packages: str, files: str) -> Path:
    path = tmp_path / "poetry.lock"
    path.write_text(
        packages
        + "\n[metadata]\n"
        + 'lock-version = "1.0"\n'
        + 'python-versions = "*"\n'
        + 'content-hash = "abcd"\n'
        + "\n[metadata.files]\n"
        + files
    )
    return path


def test_poetry_1_0_windows_only_wheels_without_markers_are_skipped_on_linux(
    tmp_path: Path,
) -> None:
    path = _poetry_1_0_lock(
        tmp_path,
        (
            "[[package]]\n"
            'name = "alpha"\n'
            'version = "1.0.0"\n'
            'category = "main"\n'
            "optional = false\n"
            'python-versions = "*"\n'
            "[[package]]\n"
            'name = "pywin32"\n'
            'version = "228"\n'
            'category = "main"\n'
            "optional = false\n"
            'python-versions = "*"\n'
        ),
        (
            "alpha = [\n"
            '    {file = "alpha-1.0.0-py3-none-any.whl", hash = "sha256:aaa"},\n'
            "]\n"
            "pywin32 = [\n"
            '    {file = "pywin32-228-cp39-cp39-win32.whl", hash = "sha256:bbb"},\n'
            '    {file = "pywin32-228-cp39-cp39-win_amd64.whl", hash = "sha256:ccc"},\n'
            "]\n"
        ),
    )
    index = index_for(
        {
            f"{BASE}/alpha/json": release_response(
                {
                    "1.0.0": [
                        file_record(
                            "alpha-1.0.0-py3-none-any.whl",
                            packagetype="bdist_wheel",
                            requires_python=">=3.8",
                        )
                    ]
                }
            ),
            f"{BASE}/pywin32/json": release_response(
                {
                    "228": [
                        file_record(
                            "pywin32-228-cp39-cp39-win32.whl",
                            packagetype="bdist_wheel",
                        ),
                        file_record(
                            "pywin32-228-cp39-cp39-win_amd64.whl",
                            packagetype="bdist_wheel",
                        ),
                    ]
                }
            ),
        }
    )

    report = check(path, TARGET, index)

    assert by_rule(report, "no-installable-file") == []
    assert report.checked == 1
    assert report.skipped == ["pywin32 228: Windows-only wheels, not installable on linux-x86_64"]


def test_poetry_1_0_windows_only_wheels_still_error_on_windows_without_a_matching_wheel(
    tmp_path: Path,
) -> None:
    path = _poetry_1_0_lock(
        tmp_path,
        (
            "[[package]]\n"
            'name = "pywin32"\n'
            'version = "228"\n'
            'category = "main"\n'
            "optional = false\n"
            'python-versions = "*"\n'
        ),
        (
            "pywin32 = [\n"
            '    {file = "pywin32-228-cp39-cp39-win_amd64.whl", hash = "sha256:ccc"},\n'
            "]\n"
        ),
    )
    index = index_for(
        {
            f"{BASE}/pywin32/json": release_response(
                {
                    "228": [
                        file_record(
                            "pywin32-228-cp39-cp39-win_amd64.whl",
                            packagetype="bdist_wheel",
                        )
                    ]
                }
            )
        }
    )
    windows = Target.parse(python="3.12", platform="windows-amd64")

    report = check(path, windows, index)

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.package == "pywin32"
    assert finding.message == "no wheel for CPython 3.12 on windows-amd64 and no sdist"
    assert report.skipped == []


def test_poetry_1_0_windows_wheel_is_checked_when_it_matches_the_target(
    tmp_path: Path,
) -> None:
    path = _poetry_1_0_lock(
        tmp_path,
        (
            "[[package]]\n"
            'name = "pywin32"\n'
            'version = "228"\n'
            'category = "main"\n'
            "optional = false\n"
            'python-versions = "*"\n'
        ),
        (
            "pywin32 = [\n"
            '    {file = "pywin32-228-cp39-cp39-win_amd64.whl", hash = "sha256:ccc"},\n'
            "]\n"
        ),
    )
    index = index_for(
        {
            f"{BASE}/pywin32/json": release_response(
                {
                    "228": [
                        file_record(
                            "pywin32-228-cp39-cp39-win_amd64.whl",
                            packagetype="bdist_wheel",
                        )
                    ]
                }
            )
        }
    )
    windows = Target.parse(python="3.9", platform="windows-amd64")

    report = check(path, windows, index)

    assert report.checked == 1
    assert report.findings == []
    assert report.skipped == []


def test_poetry_windows_wheels_plus_sdist_are_not_skipped_on_linux(tmp_path: Path) -> None:
    path = _poetry_1_0_lock(
        tmp_path,
        (
            "[[package]]\n"
            'name = "winpkg"\n'
            'version = "1.0.0"\n'
            'category = "main"\n'
            "optional = false\n"
            'python-versions = "*"\n'
        ),
        (
            "winpkg = [\n"
            '    {file = "winpkg-1.0.0-cp312-cp312-win_amd64.whl", hash = "sha256:aaa"},\n'
            '    {file = "winpkg-1.0.0.tar.gz", hash = "sha256:bbb"},\n'
            "]\n"
        ),
    )
    sdist = build_sdist({"winpkg-1.0.0/setup.py": "from setuptools import setup\nsetup()\n"})
    index = index_for(
        {
            f"{BASE}/winpkg/json": release_response(
                {
                    "1.0.0": [
                        file_record(
                            "winpkg-1.0.0-cp312-cp312-win_amd64.whl",
                            packagetype="bdist_wheel",
                        ),
                        file_record("winpkg-1.0.0.tar.gz"),
                    ]
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/winpkg-1.0.0.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    assert report.skipped == []
    assert by_rule(report, "no-installable-file") == []
    assert by_rule(report, "no-wheel-for-python") or report.builds_from_source == 1


def test_requirements_windows_only_package_is_still_an_error_on_linux(tmp_path: Path) -> None:
    path = write_lock(tmp_path, "pywin32==228\n", name="requirements.txt")
    index = index_for(
        {
            f"{BASE}/pywin32/json": release_response(
                {
                    "228": [
                        file_record(
                            "pywin32-228-cp39-cp39-win_amd64.whl",
                            packagetype="bdist_wheel",
                        )
                    ]
                }
            )
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.package == "pywin32"
    assert finding.message == "no wheel for CPython 3.12 on linux-x86_64 and no sdist"


def test_unpinned_requirement_resolves_to_the_newest_version(tmp_path: Path) -> None:
    path = write_lock(tmp_path, "resolvedpkg>=1\n", name="requirements.txt")
    sdist = build_sdist({"resolvedpkg-2.0/setup.py": "from setuptools import setup\nsetup()\n"})
    index = index_for(
        {
            f"{BASE}/resolvedpkg/json": release_response(
                {
                    "1.0": [file_record("resolvedpkg-1.0.tar.gz", requires_python=">=3.8")],
                    "2.0": [file_record("resolvedpkg-2.0.tar.gz", requires_python=">=3.8")],
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/resolvedpkg-2.0.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "builds-from-source")[0]
    assert finding.version == "2.0"
    assert "resolvedpkg is not pinned; checked the newest matching release, 2.0" in finding.evidence


def test_fetch_failure_becomes_a_not_checked_warning(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("broken", "1.0.0", sdist="broken-1.0.tar.gz")),
    )
    index = index_for(
        {},
        errors={f"{FILES}/broken-1.0.tar.gz": FetchError("connection reset")},
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "not-checked")[0]
    assert finding.severity is Severity.WARNING
    assert "connection reset" in finding.message


def test_non_registry_pins_without_a_direct_source_are_skipped(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text('[[package]]\nname = "gitpkg"\nversion = "1.0.0"\nsource = { path = "." }\n'),
    )

    report = check(path, TARGET, index_for({}))

    assert report.skipped == ["gitpkg: path source, not checked"]


def test_short_version_matches_the_release_pypi_lists(tmp_path: Path) -> None:
    path = write_lock(tmp_path, "shortver==1.26\n", name="requirements.txt")
    index = index_for(
        {
            f"{BASE}/shortver/json": release_response(
                {
                    "1.26.0": [
                        file_record("shortver-1.26.0-py3-none-any.whl", packagetype="bdist_wheel")
                    ]
                }
            ),
        }
    )

    report = check(path, TARGET, index)

    assert report.checked == 1
    assert report.findings == []


def test_release_missing_from_pypi_is_skipped_not_failed(tmp_path: Path) -> None:
    path = write_lock(tmp_path, "ghost==1.0\n", name="requirements.txt")
    index = index_for({f"{BASE}/ghost/json": release_response({})})

    report = check(path, TARGET, index)

    assert report.findings == []
    assert report.skipped == ["ghost 1.0: not found on PyPI, not checked"]


def test_local_versions_are_skipped(tmp_path: Path) -> None:
    path = write_lock(tmp_path, "torch==2.1.2+cu121\n", name="requirements.txt")

    report = check(path, TARGET, index_for({}))

    assert report.findings == []
    assert report.skipped == ["torch 2.1.2+cu121: local version from another index, not checked"]


def test_the_project_itself_is_not_listed_as_skipped(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text('[[package]]\nname = "myapp"\nversion = "0.1.0"\nsource = { virtual = "." }\n'),
    )

    report = check(path, TARGET, index_for({}))

    assert report.skipped == []


def test_upgrade_suggests_the_oldest_newer_release_with_a_wheel(tmp_path: Path) -> None:
    setup_py = "import pkg_resources\nfrom setuptools import setup\nsetup(name='old')\n"
    sdist = build_sdist({"old-1.0/setup.py": setup_py})
    path = write_lock(tmp_path, lock_text(package("old", "1.0", sdist="old-1.0.tar.gz")))
    wheel = {"packagetype": "bdist_wheel"}
    releases = {
        "1.0": [file_record("old-1.0.tar.gz")],
        "1.1": [file_record("old-1.1.tar.gz")],
        "1.2": [file_record("old-1.2-py3-none-any.whl", **wheel)],  # type: ignore[arg-type]
        "2.0": [file_record("old-2.0-py3-none-any.whl", **wheel)],  # type: ignore[arg-type]
    }
    index = index_for(
        {
            f"{BASE}/old/json": release_response(releases),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/old-1.0.tar.gz": sdist,
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "pkg-resources")[0]
    assert finding.fixes[0].summary.startswith("Upgrade old to 1.2,")


def test_upgrade_falls_back_to_a_newer_sdist_without_the_problem(tmp_path: Path) -> None:
    broken = build_sdist({"w-1.0/setup.py": "import pkg_resources\nfrom setuptools import setup\n"})
    fixed = build_sdist({"w-2.0/setup.py": "from setuptools import setup\nsetup(name='w')\n"})
    path = write_lock(tmp_path, lock_text(package("w", "1.0", sdist="w-1.0.tar.gz")))
    releases = {
        "1.0": [file_record("w-1.0.tar.gz")],
        "1.5": [file_record("w-1.5.tar.gz")],
        "2.0": [file_record("w-2.0.tar.gz")],
    }
    index = index_for(
        {
            f"{BASE}/w/json": release_response(releases),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/w-1.0.tar.gz": broken,
            f"{FILES}/w-1.5.tar.gz": broken,
            f"{FILES}/w-2.0.tar.gz": fixed,
        }
    )

    report = check(path, TARGET, index)

    upgrade = by_rule(report, "pkg-resources")[0].fixes[0]
    assert upgrade.summary == (
        "Upgrade w to 2.0, the first newer release whose sdist has none of these problems"
    )


def test_missing_wheel_upgrade_only_counts_releases_with_a_wheel(tmp_path: Path) -> None:
    clean = build_sdist({"m-1.0/setup.py": "from setuptools import setup\nsetup(name='m')\n"})
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "m",
                "1.0",
                wheels=["m-1.0-cp314-cp314-manylinux_2_17_x86_64.whl"],
                sdist="m-1.0.tar.gz",
            )
        ),
    )
    wheel = {"packagetype": "bdist_wheel"}
    releases = {
        "1.0": [file_record("m-1.0.tar.gz")],
        "1.1": [file_record("m-1.1.tar.gz")],
        "1.2": [
            file_record("m-1.2.tar.gz"),
            file_record("m-1.2-cp314-cp314t-manylinux_2_17_x86_64.whl", **wheel),  # type: ignore[arg-type]
        ],
    }
    index = index_for(
        {
            f"{BASE}/m/json": release_response(releases),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/m-1.0.tar.gz": clean,
            f"{FILES}/m-1.1.tar.gz": clean,
        }
    )

    report = check(path, Target.parse("3.14t", "linux-x86_64"), index)

    [finding] = by_rule(report, "no-wheel-for-python")
    assert finding.fixes[0].summary == (
        "Upgrade m to 1.2, the first newer release with a wheel for this target"
    )


def test_free_threaded_target_reports_a_limited_api_build(tmp_path: Path) -> None:
    path = write_lock(tmp_path, lock_text(package("lim", "1.0", sdist="lim-1.0.tar.gz")))
    sdist = build_sdist(
        {
            "lim-1.0/setup.py": "from setuptools import setup\nsetup()\n",
            "lim-1.0/setup.cfg": "[bdist_wheel]\npy_limited_api = cp39\n",
            "lim-1.0/src/lim.c": "int x;\n",
        }
    )
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/lim-1.0.tar.gz": sdist,
        }
    )

    report = check(path, Target.parse("3.14t", "linux-x86_64"), index)

    [finding] = by_rule(report, "free-threading-limited-api")
    assert finding.severity.value == "error"
    for regular in ("3.14", "3.15t"):
        other = check(path, Target.parse(regular, "linux-x86_64"), index)
        assert by_rule(other, "free-threading-limited-api") == []


GIT = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def make_git_repo(tmp_path: Path, setup_py: str) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "setup.py").write_text(setup_py)

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.email=test@example.test", "-c", "user.name=test", "commit", "-qm", "init")
    git("tag", "v1")
    return repo, git("rev-parse", "HEAD").stdout.strip()


def direct_package(name: str, version: str, source: str) -> str:
    return f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = {{ {source} }}\n'


@GIT
def test_direct_git_source_is_checked(tmp_path: Path) -> None:
    repo, commit = make_git_repo(
        tmp_path, "import pkg_resources\nfrom setuptools import setup\nsetup()\n"
    )
    path = write_lock(
        tmp_path,
        lock_text(direct_package("gitdep", "0.1.0", f'git = "{repo.as_uri()}#{commit}"')),
    )
    index = index_for({f"{BASE}/setuptools/json": setuptools_response()})

    report = check(path, TARGET, index)

    assert report.builds_from_source == 1
    assert report.checked == 0
    assert report.skipped == []
    finding = by_rule(report, "pkg-resources")[0]
    assert finding.severity is Severity.ERROR
    assert finding.source == f"gitdep @ git+{repo.as_uri()}@{commit}"
    assert f"from git {repo.as_uri()} at {commit[:12]}" in finding.evidence


@GIT
def test_direct_git_tag_notes_the_checked_commit(tmp_path: Path) -> None:
    repo, commit = make_git_repo(tmp_path, "from setuptools import setup\nsetup()\n")
    path = write_lock(
        tmp_path,
        lock_text(direct_package("tagdep", "0.1.0", f'git = "{repo.as_uri()}#v1"')),
    )
    index = index_for({f"{BASE}/setuptools/json": setuptools_response()})

    report = check(path, TARGET, index)

    finding = by_rule(report, "builds-from-source")[0]
    assert f"v1 is a branch or tag, not a commit; checked {commit[:12]}" in finding.evidence


def test_direct_path_source_is_checked(tmp_path: Path) -> None:
    package_dir = tmp_path / "libs" / "clean"
    package_dir.mkdir(parents=True)
    (package_dir / "setup.py").write_text("from setuptools import setup\nsetup()\n")
    path = write_lock(
        tmp_path,
        lock_text(direct_package("clean", "0.1", 'directory = "libs/clean"')),
    )
    index = index_for({f"{BASE}/setuptools/json": setuptools_response()})

    report = check(path, TARGET, index)

    assert report.builds_from_source == 1
    assert report.skipped == []
    finding = by_rule(report, "builds-from-source")[0]
    assert finding.message == "pip/uv will build it from path libs/clean"
    assert finding.source == f"clean @ {package_dir.resolve().as_uri()}"
    assert "from path libs/clean" in finding.evidence


def test_direct_url_wheel_needs_no_build(tmp_path: Path) -> None:
    url = f"{FILES}/direct-1.0-py3-none-any.whl"
    path = write_lock(
        tmp_path,
        lock_text(direct_package("direct", "1.0", f'url = "{url}"')),
    )

    report = check(path, TARGET, index_for({}))

    assert report.checked == 1
    assert report.builds_from_source == 0
    assert report.findings == []


def test_direct_url_wheel_for_another_target_is_an_error(tmp_path: Path) -> None:
    url = f"{FILES}/direct-1.0-cp312-cp312-win_amd64.whl"
    path = write_lock(
        tmp_path,
        lock_text(direct_package("direct", "1.0", f'url = "{url}"')),
    )

    report = check(path, TARGET, index_for({}))

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.severity is Severity.ERROR
    assert (
        finding.message
        == f"direct-1.0-cp312-cp312-win_amd64.whl does not match {TARGET.describe()}"
    )


def test_direct_url_sdist_is_downloaded_and_analyzed(tmp_path: Path) -> None:
    url = f"{FILES}/direct-1.0.tar.gz"
    sdist = build_sdist(
        {"direct-1.0/setup.py": "import pkg_resources\nfrom setuptools import setup\nsetup()\n"}
    )
    path = write_lock(
        tmp_path,
        lock_text(direct_package("direct", "1.0", f'url = "{url}"')),
    )
    index = index_for({url: sdist, f"{BASE}/setuptools/json": setuptools_response()})

    report = check(path, TARGET, index)

    assert report.builds_from_source == 1
    finding = by_rule(report, "pkg-resources")[0]
    assert finding.source == f"direct @ {url}"
    assert "from url " + url in finding.evidence


def test_missing_direct_path_is_not_checked(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(direct_package("gone", "1.0", 'directory = "missing"')),
    )

    report = check(path, TARGET, index_for({}))

    finding = by_rule(report, "not-checked")[0]
    assert finding.severity is Severity.WARNING
    assert "path not found:" in finding.message
    assert report.skipped == []


def test_missing_git_is_not_checked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sources_module.shutil, "which", lambda name: None)
    path = write_lock(
        tmp_path,
        lock_text(direct_package("gitdep", "1.0", 'git = "https://example.test/repo.git"')),
    )

    report = check(path, TARGET, index_for({}))

    finding = by_rule(report, "not-checked")[0]
    assert finding.severity is Severity.WARNING
    assert finding.message == "git is not installed"


def test_no_binary_inspects_the_sdist_even_with_a_compatible_wheel(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "wheelpkg",
                "1.0.0",
                wheels=["wheelpkg-1.0.0-py3-none-any.whl"],
                sdist="wheelpkg-1.0.0.tar.gz",
            )
        ),
    )
    sdist = build_sdist(
        {"wheelpkg-1.0.0/setup.py": "import pkg_resources\nfrom setuptools import setup\nsetup()\n"}
    )
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/wheelpkg-1.0.0.tar.gz": sdist,
        }
    )

    report = check(
        path,
        TARGET,
        index,
        policy=BuildPolicy(no_binary=frozenset({"wheelpkg"})),
    )

    assert report.checked == 0
    assert report.builds_from_source == 1
    finding = by_rule(report, "pkg-resources")[0]
    assert "no-binary applies to wheelpkg" in finding.evidence
    assert report.policy == "no-binary: wheelpkg"


def test_no_binary_all_forces_every_pin_to_source(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "one",
                "1.0",
                wheels=["one-1.0-py3-none-any.whl"],
                sdist="one-1.0.tar.gz",
            ),
            package(
                "two",
                "2.0",
                wheels=["two-2.0-py3-none-any.whl"],
                sdist="two-2.0.tar.gz",
            ),
        ),
    )
    index = index_for(
        {
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/one-1.0.tar.gz": build_sdist(
                {"one-1.0/setup.py": "from setuptools import setup\nsetup()\n"}
            ),
            f"{FILES}/two-2.0.tar.gz": build_sdist(
                {"two-2.0/setup.py": "from setuptools import setup\nsetup()\n"}
            ),
        }
    )

    report = check(path, TARGET, index, policy=BuildPolicy(no_binary_all=True))

    assert report.checked == 0
    assert report.builds_from_source == 2
    notes = [finding.evidence for finding in by_rule(report, "builds-from-source")]
    assert all(any("no-binary applies to" in evidence for evidence in item) for item in notes)


def test_no_build_without_a_wheel_does_not_download_the_sdist(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("srcpkg", "1.0", sdist="srcpkg-1.0.tar.gz")),
    )
    fetcher = FakeFetcher(
        {
            f"{BASE}/srcpkg/json": release_response(
                {
                    "1.0": [file_record("srcpkg-1.0.tar.gz")],
                    "2.0": [file_record("srcpkg-2.0-py3-none-any.whl", packagetype="bdist_wheel")],
                }
            ),
            f"{FILES}/srcpkg-1.0.tar.gz": b"not downloaded",
        }
    )
    index = Index(fetch=fetcher, base_url=BASE)

    report = check(
        path,
        TARGET,
        index,
        policy=BuildPolicy(no_build=frozenset({"srcpkg"})),
    )

    finding = by_rule(report, "no-build")[0]
    assert finding.severity is Severity.ERROR
    assert finding.message == (
        f"no wheel for {TARGET.describe()}, and no-build forbids building srcpkg from source"
    )
    assert report.builds_from_source == 0
    assert f"{FILES}/srcpkg-1.0.tar.gz" not in fetcher.calls
    assert finding.fixes[0].summary.startswith("Upgrade srcpkg to 2.0,")
    assert finding.fixes[1].tool == "any"
    assert finding.fixes[1].summary == "Allow building srcpkg from source"
    assert finding.fixes[1].snippet == "remove srcpkg from no-build / --only-binary"


def test_no_build_with_a_wheel_is_clean(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "wheelpkg",
                "1.0",
                wheels=["wheelpkg-1.0-py3-none-any.whl"],
                sdist="wheelpkg-1.0.tar.gz",
            )
        ),
    )

    report = check(
        path,
        TARGET,
        index_for({}),
        policy=BuildPolicy(no_build=frozenset({"wheelpkg"})),
    )

    assert report.checked == 1
    assert report.builds_from_source == 0
    assert report.findings == []


def test_no_binary_and_no_build_for_the_same_package_is_an_error(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "both",
                "1.0",
                wheels=["both-1.0-py3-none-any.whl"],
                sdist="both-1.0.tar.gz",
            )
        ),
    )

    report = check(
        path,
        TARGET,
        index_for({}),
        policy=BuildPolicy(
            no_binary=frozenset({"both"}),
            no_build=frozenset({"both"}),
        ),
    )

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.severity is Severity.ERROR
    assert finding.message == "no-binary and no-build both apply to both"


def test_no_binary_direct_wheel_is_an_error(tmp_path: Path) -> None:
    url = f"{FILES}/direct-1.0-py3-none-any.whl"
    path = write_lock(
        tmp_path,
        lock_text(direct_package("direct", "1.0", f'url = "{url}"')),
    )

    report = check(
        path,
        TARGET,
        index_for({}),
        policy=BuildPolicy(no_binary=frozenset({"direct"})),
    )

    finding = by_rule(report, "no-installable-file")[0]
    assert finding.severity is Severity.ERROR
    assert finding.message == "only a wheel is available, but no-binary applies"


def version_info(version: str, urls: list[dict[str, object]], requires_dist: object) -> bytes:
    return json.dumps(
        {"info": {"version": version, "requires_dist": requires_dist}, "urls": urls}
    ).encode()


def test_exact_pin_declared_by_a_wheel_package_is_checked(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "xmlmerge",
                "1.1.4",
                wheels=["xmlmerge-1.1.4-py3-none-any.whl"],
                sdist="xmlmerge-1.1.4.tar.gz",
            )
        ),
    )
    index = index_for(
        {
            f"{BASE}/xmlmerge/json": release_response(
                {
                    "1.1.4": [
                        file_record("xmlmerge-1.1.4-py3-none-any.whl", packagetype="bdist_wheel"),
                        file_record("xmlmerge-1.1.4.tar.gz"),
                    ]
                }
            ),
            f"{BASE}/xmlmerge/1.1.4/json": version_info(
                "1.1.4",
                [],
                ["pandas (==1.3.4)"],
            ),
            f"{BASE}/pandas/json": release_response(
                {
                    "1.3.4": [file_record("pandas-1.3.4.tar.gz", requires_python=">=3.7")],
                    "2.1.1": [
                        file_record(
                            "pandas-2.1.1-cp312-cp312-manylinux_2_17_x86_64.whl",
                            packagetype="bdist_wheel",
                            requires_python=">=3.9",
                        )
                    ],
                }
            ),
            f"{FILES}/pandas-1.3.4.tar.gz": build_sdist(
                {
                    "pandas-1.3.4/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\n"
                        "setup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index, tools=("pip", "uv pip"))

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    finding = findings[0]
    assert finding.package == "pandas"
    assert finding.version == "1.3.4"
    assert finding.via == "xmlmerge==1.1.4"
    assert finding.severity is Severity.ERROR
    assert any("pinned by xmlmerge==1.1.4 as pandas (==1.3.4)" in item for item in finding.evidence)
    assert finding.fixes[0].tool == "any"
    assert "xmlmerge==1.1.4 pins pandas==1.3.4" in finding.fixes[0].summary
    assert "pandas>=" not in finding.fixes[0].snippet
    assert report.checked + report.builds_from_source >= 1


def test_unpinned_declared_dependency_is_not_followed(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"])),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{BASE}/parent/1.0/json": version_info("1.0", [], ["pandas>=1.3.4"]),
            f"{BASE}/pandas/json": release_response(
                {"1.3.4": [file_record("pandas-1.3.4.tar.gz")]}
            ),
            f"{FILES}/pandas-1.3.4.tar.gz": build_sdist(
                {
                    "pandas-1.3.4/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    assert report.findings == []
    assert by_rule(report, "pkg-resources") == []


def test_declared_pin_already_in_the_lockfile_is_direct(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"]),
            package("pandas", "1.3.4", sdist="pandas-1.3.4.tar.gz"),
        ),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{BASE}/parent/1.0/json": version_info("1.0", [], ["pandas==1.3.4"]),
            f"{BASE}/pandas/json": release_response(
                {"1.3.4": [file_record("pandas-1.3.4.tar.gz")]}
            ),
            f"{FILES}/pandas-1.3.4.tar.gz": build_sdist(
                {
                    "pandas-1.3.4/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "pandas"
    assert findings[0].via is None
    assert all("pinned by" not in item for item in findings[0].evidence)


def test_install_requires_in_sdist_is_followed_when_index_omits_requires(
    tmp_path: Path,
) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", sdist="parent-1.0.tar.gz")),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response({"1.0": [file_record("parent-1.0.tar.gz")]}),
            f"{FILES}/parent-1.0.tar.gz": build_sdist(
                {
                    "parent-1.0/setup.py": (
                        "from setuptools import setup\n"
                        'setup(name="parent", install_requires=["child==1.0"])\n'
                    )
                }
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].version == "1.0"
    assert findings[0].via == "parent==1.0"
    assert any("pinned by parent==1.0 as child==1.0" in item for item in findings[0].evidence)


def test_wheel_metadata_pin_is_checked_when_index_omits_requires(tmp_path: Path) -> None:
    """A compatible wheel whose index omits Requires-Dist is still read for pins.

    The pin lives only in the wheel METADATA, so opening the sdist would miss it.
    """

    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "parent",
                "1.0",
                wheels=["parent-1.0-py3-none-any.whl"],
                sdist="parent-1.0.tar.gz",
            )
        ),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {
                    "1.0": [
                        file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel"),
                        file_record("parent-1.0.tar.gz"),
                    ]
                }
            ),
            f"{FILES}/parent-1.0-py3-none-any.whl": build_wheel(
                "parent", "1.0", requires=["child==1.0"]
            ),
            f"{FILES}/parent-1.0.tar.gz": build_sdist(
                {
                    "parent-1.0/setup.py": (
                        "from setuptools import setup\nsetup(name='parent', version='1.0')\n"
                    )
                }
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].version == "1.0"
    assert findings[0].via == "parent==1.0"
    assert any("pinned by parent==1.0 as child==1.0" in item for item in findings[0].evidence)
    assert f"{FILES}/parent-1.0-py3-none-any.whl" in index._fetch.calls
    assert f"{FILES}/parent-1.0.tar.gz" not in index._fetch.calls


def test_wheel_only_package_pin_is_checked_when_index_omits_requires(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"])),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{FILES}/parent-1.0-py3-none-any.whl": build_wheel(
                "parent", "1.0", requires=["child==1.0"]
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].via == "parent==1.0"


def test_index_requires_are_used_without_opening_the_wheel(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"])),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{BASE}/parent/1.0/json": version_info("1.0", [], ["child==1.0"]),
            f"{FILES}/parent-1.0-py3-none-any.whl": build_wheel(
                "parent", "1.0", requires=["other==1.0"]
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/other/json": release_response({"1.0": [file_record("other-1.0.tar.gz")]}),
            f"{FILES}/other-1.0.tar.gz": build_sdist(
                {
                    "other-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].via == "parent==1.0"
    assert f"{FILES}/parent-1.0-py3-none-any.whl" not in index._fetch.calls
    assert f"{FILES}/other-1.0.tar.gz" not in index._fetch.calls


def test_sdist_pin_is_used_when_wheel_metadata_omits_requires(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            package(
                "parent",
                "1.0",
                wheels=["parent-1.0-py3-none-any.whl"],
                sdist="parent-1.0.tar.gz",
            )
        ),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {
                    "1.0": [
                        file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel"),
                        file_record("parent-1.0.tar.gz"),
                    ]
                }
            ),
            f"{FILES}/parent-1.0-py3-none-any.whl": build_wheel("parent", "1.0"),
            f"{FILES}/parent-1.0.tar.gz": build_sdist(
                {
                    "parent-1.0/setup.py": (
                        "from setuptools import setup\n"
                        'setup(name="parent", install_requires=["child==1.0"])\n'
                    )
                }
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].via == "parent==1.0"
    assert f"{FILES}/parent-1.0-py3-none-any.whl" in index._fetch.calls
    assert f"{FILES}/parent-1.0.tar.gz" in index._fetch.calls


def test_declared_pins_are_not_followed_recursively(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"])),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{BASE}/parent/1.0/json": version_info("1.0", [], ["mid==1.0"]),
            f"{BASE}/mid/json": release_response({"1.0": [file_record("mid-1.0.tar.gz")]}),
            f"{FILES}/mid-1.0.tar.gz": build_sdist(
                {
                    "mid-1.0/setup.py": (
                        "from setuptools import setup\n"
                        'setup(name="mid", install_requires=["child==1.0"])\n'
                    )
                }
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    assert by_rule(report, "pkg-resources") == []
    # mid itself has no build problem, so the one-level pin is silent.
    assert report.findings == []


def test_clean_source_build_for_a_declared_pin_is_not_reported(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(package("parent", "1.0", wheels=["parent-1.0-py3-none-any.whl"])),
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {"1.0": [file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel")]}
            ),
            f"{BASE}/parent/1.0/json": version_info("1.0", [], ["child==1.0"]),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {"child-1.0/setup.py": "from setuptools import setup\nsetup()\n"}
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    assert report.findings == []
    assert report.builds_from_source == 0
    assert report.checked == 1


def poetry_lock(*packages: str) -> str:
    return "\n".join(packages) + '\n[metadata]\nlock-version = "2.1"\npython-versions = "*"\n'


def poetry_package(name: str, version: str, files: list[str]) -> str:
    entries = ",\n".join(
        f'    {{file = "{filename}", hash = "sha256:{"a" * 64}"}}' for filename in files
    )
    return f'[[package]]\nname = "{name}"\nversion = "{version}"\nfiles = [\n{entries}\n]\n'


def test_poetry_sdist_filename_uses_index_url(tmp_path: Path) -> None:
    """poetry.lock lists hashes, not URLs; the sdist is still fetched from the index."""

    path = write_lock(
        tmp_path,
        poetry_lock(poetry_package("flatdict", "4.0.1", ["flatdict-4.0.1.tar.gz"])),
        name="poetry.lock",
    )
    index = index_for(
        {
            f"{BASE}/flatdict/json": release_response(
                {
                    "4.0.1": [file_record("flatdict-4.0.1.tar.gz", requires_python=">=3.8")],
                    "4.1.0": [
                        file_record(
                            "flatdict-4.1.0-py3-none-any.whl",
                            packagetype="bdist_wheel",
                            requires_python=">=3.8",
                        )
                    ],
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
            f"{FILES}/flatdict-4.0.1.tar.gz": build_sdist(
                {
                    "flatdict-4.0.1/setup.py": (
                        "import pkg_resources\nfrom setuptools import setup\nsetup()\n"
                    )
                }
            ),
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "pkg-resources")[0]
    assert finding.package == "flatdict"
    assert finding.version == "4.0.1"
    assert finding.severity is Severity.ERROR
    assert any(fix.tool == "poetry" for fix in finding.fixes)
    assert by_rule(report, "not-checked") == []
    assert f"{FILES}/flatdict-4.0.1.tar.gz" in index._fetch.calls


def test_poetry_sdist_missing_from_index_is_not_checked(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        poetry_lock(poetry_package("flatdict", "4.0.1", ["flatdict-4.0.1.tar.gz"])),
        name="poetry.lock",
    )
    index = index_for(
        {
            f"{BASE}/flatdict/json": release_response(
                {
                    "4.0.1": [
                        file_record(
                            "flatdict-4.0.1-py3-none-any.whl",
                            packagetype="bdist_wheel",
                        )
                    ]
                }
            )
        }
    )

    report = check(path, TARGET, index)

    finding = by_rule(report, "not-checked")[0]
    assert finding.package == "flatdict"
    assert finding.message == "flatdict-4.0.1.tar.gz: no download URL"


def test_poetry_wheel_metadata_pin_uses_index_url(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        poetry_lock(
            poetry_package(
                "parent",
                "1.0",
                ["parent-1.0-py3-none-any.whl", "parent-1.0.tar.gz"],
            )
        ),
        name="poetry.lock",
    )
    index = index_for(
        {
            f"{BASE}/parent/json": release_response(
                {
                    "1.0": [
                        file_record("parent-1.0-py3-none-any.whl", packagetype="bdist_wheel"),
                        file_record("parent-1.0.tar.gz"),
                    ]
                }
            ),
            f"{FILES}/parent-1.0-py3-none-any.whl": build_wheel(
                "parent", "1.0", requires=["child==1.0"]
            ),
            f"{FILES}/parent-1.0.tar.gz": build_sdist(
                {
                    "parent-1.0/setup.py": (
                        "from setuptools import setup\nsetup(name='parent', version='1.0')\n"
                    )
                }
            ),
            f"{BASE}/child/json": release_response({"1.0": [file_record("child-1.0.tar.gz")]}),
            f"{FILES}/child-1.0.tar.gz": build_sdist(
                {
                    "child-1.0/setup.py": (
                        "from pkg_resources import parse_version\n"
                        "from setuptools import setup\nsetup()\n"
                    )
                }
            ),
            f"{BASE}/setuptools/json": setuptools_response(),
        }
    )

    report = check(path, TARGET, index)

    findings = by_rule(report, "pkg-resources")
    assert len(findings) == 1
    assert findings[0].package == "child"
    assert findings[0].version == "1.0"
    assert findings[0].via == "parent==1.0"
    assert f"{FILES}/parent-1.0-py3-none-any.whl" in index._fetch.calls
    assert f"{FILES}/parent-1.0.tar.gz" not in index._fetch.calls
