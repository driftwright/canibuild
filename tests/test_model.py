"""Tests for direct source references."""

from __future__ import annotations

from pathlib import Path

from canibuild.model import BuildPolicy, DirectSource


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


def test_build_policy_precedence_and_canonical_names() -> None:
    policy = BuildPolicy(
        no_binary_all=True,
        no_build_all=True,
        no_binary=frozenset({"src", "both"}),
        no_build=frozenset({"bin", "both"}),
    )

    assert policy.forbids_wheels("Src") is True
    assert policy.forbids_builds("Src") is False
    assert policy.forbids_wheels("bin") is False
    assert policy.forbids_builds("bin") is True
    assert policy.forbids_wheels("both") is True
    assert policy.forbids_builds("both") is True
    assert policy.forbids_wheels("other") is True
    assert policy.forbids_builds("other") is True


def test_build_policy_merge_and_describe() -> None:
    first = BuildPolicy(
        no_binary_all=True,
        origins=("pyproject.toml [tool.uv]",),
    )
    second = BuildPolicy(
        no_build=frozenset({"numpy", "scipy"}),
        origins=("--no-build", "pyproject.toml [tool.uv]"),
    )

    merged = first.merge(second)

    assert merged.no_binary_all is True
    assert merged.no_build == frozenset({"numpy", "scipy"})
    assert merged.origins == ("pyproject.toml [tool.uv]", "--no-build")
    assert merged.describe() == (
        "no-binary: :all:; no-build: numpy, scipy (from pyproject.toml [tool.uv], --no-build)"
    )
    assert BuildPolicy().describe() is None
