"""Tests for static sdist inspection."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from canibuild.sdist import SdistError, inspect_sdist

Builder = Callable[[dict[str, str]], tuple[bytes, str]]


def test_finds_project_root_and_parses_pyproject(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "pkg-1.0/pyproject.toml": (
                '[build-system]\nrequires = ["setuptools>=61", "wheel"]\n'
                'build-backend = "setuptools.build_meta"\n'
            ),
            "pkg-1.0/setup.py": "from setuptools import setup\n",
            "pkg-1.0/setup.cfg": "[metadata]\nname = pkg\n",
        }
    )

    info = inspect_sdist(data, filename)

    assert info.filename == filename
    assert info.pyproject is not None
    assert info.build_requires == ["setuptools>=61", "wheel"]
    assert info.build_backend == "setuptools.build_meta"
    assert set(info.files) == {"setup.py", "setup.cfg"}
    assert info.setup_py == "from setuptools import setup\n"


def test_archive_root_is_used_without_a_single_directory(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "setup.py": "from setuptools import setup\n",
            "pyproject.toml": "[build-system]\nrequires = []\n",
        }
    )

    info = inspect_sdist(data, filename)

    assert set(info.files) == {"setup.py"}
    assert info.build_requires == []  # type: ignore[comparison-overlap]


def test_files_map_is_limited_to_python_and_setup_cfg(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "pkg-1.0/setup.py": "",
            "pkg-1.0/pkg/__init__.py": "",
            "pkg-1.0/src/pkg/mod.py": "",
            "pkg-1.0/a/b/c/d.py": "",
            "pkg-1.0/a/b/c/d/e.py": "",
            "pkg-1.0/README.md": "",
            "pkg-1.0/nested/setup.cfg": "",
        }
    )

    info = inspect_sdist(data, filename)

    assert set(info.files) == {
        "setup.py",
        "pkg/__init__.py",
        "src/pkg/mod.py",
        "a/b/c/d.py",
    }


def test_native_sources_are_detected(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "pkg-1.0/setup.py": "",
            "pkg-1.0/src/ext.c": "int x;",
            "pkg-1.0/src/rust.rs": "fn main() {}",
        }
    )
    assert inspect_sdist(data, filename).has_native_sources

    data, filename = build_sdist({"pkg-1.0/setup.py": "", "pkg-1.0/meson.build": "project('pkg')"})
    assert inspect_sdist(data, filename).has_native_sources

    data, filename = build_sdist(
        {"pkg-1.0/setup.py": "", "pkg-1.0/docs/meson.build": "project('pkg')"}
    )
    assert not inspect_sdist(data, filename).has_native_sources


def test_unsafe_members_are_ignored(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "pkg-1.0/setup.py": "",
            "pkg-1.0/../evil.py": "print('bad')",
            "/absolute.py": "print('bad')",
        }
    )

    info = inspect_sdist(data, filename)

    assert set(info.files) == {"setup.py"}


def test_corrupt_archive_raises_sdist_error() -> None:
    with pytest.raises(SdistError):
        inspect_sdist(b"this is not an archive", "broken.tar.gz")
