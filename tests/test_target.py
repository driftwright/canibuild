"""Tests for interpreter and platform target handling."""

from __future__ import annotations

import pytest

from canibuild.target import (
    Target,
    os_family,
    other_os_only,
    wheel_is_compatible,
    wheel_os_families,
)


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


@pytest.mark.parametrize(
    ("spelling", "label"), [("3.14t", "3.14t"), ("cp314t", "3.14t"), ("3.15T", "3.15t")]
)
def test_parse_free_threaded_spellings(spelling: str, label: str) -> None:
    target = Target.parse(spelling, "linux-x86_64")
    assert target.free_threaded
    assert target.version_label == label
    assert target.describe() == f"CPython {label} (free-threaded) on linux-x86_64"


def test_free_threading_needs_python_313() -> None:
    with pytest.raises(ValueError, match="3.13"):
        Target.parse("3.12t", "linux-x86_64")


@pytest.mark.parametrize(
    ("python", "wheel", "expected"),
    [
        ("3.14t", "x-1-cp314-cp314t-manylinux_2_17_x86_64.whl", True),
        ("3.14t", "x-1-cp314-cp314-manylinux_2_17_x86_64.whl", False),
        ("3.14t", "x-1-cp39-abi3-manylinux_2_17_x86_64.whl", False),
        ("3.14t", "x-1-py3-none-any.whl", True),
        ("3.14", "x-1-cp314-cp314t-manylinux_2_17_x86_64.whl", False),
        ("3.15", "x-1-cp39-abi3-manylinux_2_17_x86_64.whl", True),
        ("3.15", "x-1-cp314-cp314-manylinux_2_17_x86_64.whl", False),
        ("3.15t", "x-1-cp315-abi3t-manylinux_2_17_x86_64.whl", True),
        ("3.15t", "x-1-cp39-abi3-manylinux_2_17_x86_64.whl", False),
        ("3.15", "x-1-cp315-abi3t-manylinux_2_17_x86_64.whl", False),
    ],
)
def test_free_threaded_and_stable_abi_wheels(python: str, wheel: str, expected: bool) -> None:
    assert wheel_is_compatible(wheel, Target.parse(python, "linux-x86_64").tags()) is expected


def test_os_family_for_targets_and_wheel_tags() -> None:
    assert os_family("linux-x86_64") == "linux"
    assert os_family("manylinux_2_28_x86_64") == "linux"
    assert os_family("musllinux-aarch64") == "linux"
    assert os_family("macos-arm64") == "darwin"
    assert os_family("macosx_11_0_arm64") == "darwin"
    assert os_family("windows-amd64") == "windows"
    assert os_family("win_amd64") == "windows"
    assert os_family("win32") == "windows"
    assert os_family("any") == "any"
    assert os_family("emscripten_3_1_25_wasm32") is None


def test_other_os_only_windows_wheels_on_linux() -> None:
    linux = Target.parse(python="3.12", platform="linux-x86_64")
    windows = Target.parse(python="3.12", platform="windows-amd64")
    macos = Target.parse(python="3.12", platform="macos-arm64")
    win_wheels = [
        "pywin32-228-cp39-cp39-win32.whl",
        "pywin32-228-cp39-cp39-win_amd64.whl",
    ]
    assert other_os_only(win_wheels, linux) == "Windows"
    # Same OS, even when the Python tag does not match this target.
    assert other_os_only(win_wheels, windows) is None
    assert other_os_only(win_wheels, macos) == "Windows"
    assert other_os_only(["alpha-1.0.0-py3-none-any.whl"], linux) is None
    assert other_os_only(["pkg-1.0-cp312-cp312-manylinux2014_x86_64.whl"], linux) is None
    assert other_os_only(["pkg-1.0-cp312-cp312-manylinux2014_x86_64.whl"], windows) == "Linux"
    assert (
        other_os_only(
            [
                "pkg-1.0-cp312-cp312-win_amd64.whl",
                "pkg-1.0-cp312-cp312-macosx_11_0_arm64.whl",
            ],
            linux,
        )
        == "other"
    )
    assert other_os_only([], linux) is None
    assert other_os_only(["not-a-wheel.tar.gz"], linux) is None
    assert wheel_os_families("pywin32-228-cp39-cp39-win_amd64.whl") == {"windows"}
