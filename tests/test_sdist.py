"""Tests for static sdist inspection."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from canibuild.sdist import MAX_FILE_SIZE, MAX_FILES, SdistError, inspect_sdist, inspect_tree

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


def test_build_metadata_is_kept_when_listed_after_many_python_files(
    build_sdist: Builder,
) -> None:
    """pandas 1.3.4 lists setup.py after 593 eligible .py files; do not drop it."""

    archive: dict[str, str] = {
        f"pkg-1.0/pkg/mod_{index:04d}.py": f"value = {index}\n" for index in range(MAX_FILES + 50)
    }
    archive["pkg-1.0/pyproject.toml"] = (
        '[build-system]\nrequires = ["setuptools>=61"]\nbuild-backend = "setuptools.build_meta"\n'
    )
    archive["pkg-1.0/setup.cfg"] = "[metadata]\nname = pkg\n"
    archive["pkg-1.0/setup.py"] = (
        "from pkg_resources import parse_version\nfrom setuptools import setup\n"
    )

    info = inspect_sdist(*build_sdist(archive))

    assert info.setup_py is not None
    assert "from pkg_resources import parse_version" in info.setup_py
    assert info.files["setup.cfg"] == "[metadata]\nname = pkg\n"
    assert info.build_requires == ["setuptools>=61"]
    assert info.build_backend == "setuptools.build_meta"
    assert len(info.files) == MAX_FILES
    # The cap still applies to ordinary modules listed first.
    assert sum(1 for path in info.files if path.startswith("pkg/mod_")) == MAX_FILES - 2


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


def test_c_sources_are_collected_from_an_archive(build_sdist: Builder) -> None:
    data, filename = build_sdist(
        {
            "pkg-1.0/setup.py": "",
            "pkg-1.0/src/ext.c": "int x;",
            "pkg-1.0/src/ext.h": "int y;",
            "pkg-1.0/src/ext.cpp": "int z;",
            "pkg-1.0/src/ext.hpp": "int w;",
            "pkg-1.0/src/rust.rs": "fn main() {}",
            "pkg-1.0/README.md": "readme",
        }
    )

    info = inspect_sdist(data, filename)

    assert set(info.c_sources) == {
        "src/ext.c",
        "src/ext.h",
        "src/ext.cpp",
        "src/ext.hpp",
    }
    assert info.c_sources["src/ext.c"] == "int x;"


def test_c_sources_are_collected_from_a_tree(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    (root / "src" / "include").mkdir(parents=True)
    (root / "src" / "ext.c").write_text("int x;")
    (root / "src" / "include" / "ext.hpp").write_text("int y;")
    (root / "src" / "README.md").write_text("readme")
    (root / "big.c").write_bytes(b"x" * (MAX_FILE_SIZE + 1))

    info = inspect_tree(root)

    assert set(info.c_sources) == {"src/ext.c", "src/include/ext.hpp"}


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


def test_inspect_tree_reads_metadata_and_skips_junk(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text("")
    (root / "setup.py").write_bytes(b"from setuptools import setup\n")
    (root / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools>=61"]\nbuild-backend = "setuptools.build_meta"\n'
    )
    (root / "big.py").write_bytes(b"x" * (MAX_FILE_SIZE + 1))
    for directory in (".git", "venv", "node_modules", "pkg-1.0.egg-info"):
        (root / directory).mkdir()
        (root / directory / "ignored.py").write_text("raise SystemExit\n")

    info = inspect_tree(root)

    assert info.setup_py == "from setuptools import setup\n"
    assert info.build_requires == ["setuptools>=61"]
    assert info.build_backend == "setuptools.build_meta"
    assert "pkg/__init__.py" in info.files
    assert "big.py" not in info.files
    assert all(
        ".git" not in path
        and "venv" not in path
        and "node_modules" not in path
        and "egg-info" not in path
        for path in info.files
    )
