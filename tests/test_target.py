"""Tests for interpreter and platform target handling."""

from __future__ import annotations

import pytest

from canibuild.target import Target, wheel_is_compatible


def test_current_target_has_tags_and_description() -> None:
    target = Target.current()

    assert target.tags()
    assert target.describe().startswith("CPython ")


def test_parse_python_spellings() -> None:
    for spelling in ("3.12", "312", "cp312"):
        target = Target.parse(python=spelling, platform="linux-x86_64")
        assert target.python == (3, 12)
        assert target.python_full == "3.12.0"

    target = Target.parse(python="3.12.1", platform="linux-x86_64")
    assert target.python == (3, 12)
    assert target.python_full == "3.12.1"


def test_parse_platform_aliases_and_raw_tags() -> None:
    assert Target.parse(platform="linux").platform == "linux-x86_64"
    assert Target.parse(platform="manylinux-x86_64").platform == "linux-x86_64"
    assert Target.parse(platform="Linux_AARCH64").platform == "linux-aarch64"
    assert Target.parse(platform="macOS").platform == "macos-arm64"
    assert Target.parse(platform="win32").platform == "windows-x86"
    assert Target.parse(platform="Windows_AMD64").platform == "windows-amd64"

    raw = Target.parse(platform="manylinux_2_28_x86_64")
    assert raw.platform == "manylinux_2_28_x86_64"
    tags = {tag.platform for tag in raw.tags()}
    assert "manylinux_2_28_x86_64" in tags
    assert "manylinux_2_5_x86_64" in tags
    assert "manylinux2014_x86_64" in tags
    assert "manylinux2010_x86_64" in tags
    assert "manylinux1_x86_64" in tags

    other = Target.parse(platform="freebsd_13_2_release_amd64")
    assert other.platform == "freebsd_13_2_release_amd64"
    assert "freebsd_13_2_release_amd64" in {tag.platform for tag in other.tags()}


def test_describe_uses_canonical_platform() -> None:
    assert Target.parse(python="3.13", platform="linux").describe() == (
        "CPython 3.13 on linux-x86_64"
    )


@pytest.mark.parametrize("python", ["3", "3.x", "4.0", "cp", "python3"])
def test_invalid_python_raises(python: str) -> None:
    with pytest.raises(ValueError):
        Target.parse(python=python)


@pytest.mark.parametrize("platform", ["solaris", "bogus", ""])
def test_invalid_platform_raises(platform: str) -> None:
    with pytest.raises(ValueError):
        Target.parse(platform=platform)


def test_wheel_is_compatible() -> None:
    linux_312 = Target.parse(python="3.12", platform="linux-x86_64").tags()

    assert wheel_is_compatible("x-1-py3-none-any.whl", linux_312)
    assert wheel_is_compatible(
        "x-1-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        linux_312,
    )
    assert wheel_is_compatible("x-1-cp313-cp313-manylinux_2_28_x86_64.whl", linux_312) is False
    assert wheel_is_compatible("x-1-cp312-cp312-win_amd64.whl", linux_312) is False
    assert wheel_is_compatible("not a wheel", linux_312) is False


def test_abi3_wheel_on_newer_python() -> None:
    macos_313 = Target.parse(python="3.13", platform="macos-arm64").tags()

    assert wheel_is_compatible("x-1-cp38-abi3-macosx_11_0_arm64.whl", macos_313)


def test_marker_env_for_windows_amd64() -> None:
    env = Target.parse(python="3.12", platform="windows-amd64").marker_env()

    assert env["python_version"] == "3.12"
    assert env["python_full_version"] == "3.12.0"
    assert env["implementation_name"] == "cpython"
    assert env["platform_python_implementation"] == "CPython"
    assert env["implementation_version"] == "3.12.0"
    assert env["sys_platform"] == "win32"
    assert env["platform_system"] == "Windows"
    assert env["os_name"] == "nt"
    assert env["platform_machine"] == "AMD64"
    assert env["platform_release"] == ""
    assert env["platform_version"] == ""


def test_marker_env_for_macos_arm64() -> None:
    env = Target.parse(python="3.13", platform="macos-arm64").marker_env()

    assert env["sys_platform"] == "darwin"
    assert env["platform_system"] == "Darwin"
    assert env["platform_machine"] == "arm64"
