"""Tests for direct source references."""

from __future__ import annotations

from pathlib import Path

from canibuild.model import DirectSource


def test_git_requirement_and_description() -> None:
    source = DirectSource(
        "git",
        "https://github.com/gmr/flatdict",
        "f86186671944e39ae194b49c5f444d69ffa37424",
    )

    assert source.requirement("flatdict") == (
        "flatdict @ git+https://github.com/gmr/flatdict@f86186671944e39ae194b49c5f444d69ffa37424"
    )
    assert source.describe() == "git https://github.com/gmr/flatdict at f86186671944"


def test_git_requirement_with_subdirectory() -> None:
    source = DirectSource("git", "https://example.test/repo", "v1", "packages/one")

    assert source.requirement("one") == (
        "one @ git+https://example.test/repo@v1#subdirectory=packages/one"
    )


def test_path_requirement_is_a_file_uri(tmp_path: Path) -> None:
    source = DirectSource("path", "../libs/localpkg")

    expected = (tmp_path / "../libs/localpkg").resolve()
    assert source.requirement("localpkg", tmp_path) == f"localpkg @ {expected.as_uri()}"
    assert source.describe() == "path ../libs/localpkg"


def test_url_requirement_with_subdirectory() -> None:
    source = DirectSource("url", "https://example.test/source.tar.gz", subdirectory="sub")

    assert source.requirement("pkg") == (
        "pkg @ https://example.test/source.tar.gz#subdirectory=sub"
    )
    assert source.describe() == "url https://example.test/source.tar.gz"
