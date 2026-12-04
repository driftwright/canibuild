"""Tests for checking lockfile pins against a target."""

from __future__ import annotations

import json
from pathlib import Path

from canibuild.check import check
from canibuild.model import Severity
from canibuild.pypi import FetchError, Index
from canibuild.target import Target
from conftest import make_tar_gz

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
    finding = by_rule(report, "builds-from-source")[0]
    assert finding.severity is Severity.INFO
    assert finding.message == (
        "no wheel for CPython 3.12 on linux-x86_64; pip/uv will build it from the sdist"
    )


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


def test_non_registry_pins_are_skipped(tmp_path: Path) -> None:
    path = write_lock(
        tmp_path,
        lock_text(
            "[[package]]\n"
            'name = "gitpkg"\n'
            'version = "1.0.0"\n'
            'source = { git = "https://example.test/gitpkg.git" }\n'
        ),
    )

    report = check(path, TARGET, index_for({}))

    assert report.skipped == ["gitpkg: git source, not checked"]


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
