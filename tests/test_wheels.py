"""Tests for reading compiled modules out of a release's wheels."""

from __future__ import annotations

import io
import zipfile

import pytest

from canibuild.pypi import FetchError, FileInfo, Index
from canibuild.target import Target
from canibuild.wheels import extension_modules, index_reference, pick_wheel


def test_extension_modules_from_wheel_and_record_paths() -> None:
    paths = [
        "PIL/__init__.py",
        "PIL/_imaging.cpython-313-x86_64-linux-gnu.so",
        "PIL/_webp.abi3.so",
        "yaml/_yaml.cp312-win_amd64.pyd",
        "_cffi_backend.cpython-313-darwin.so",
        "pkg/plain.so",
        "pillow.libs/libjpeg-77ae51ab.so.62.4.0",
        "numpy.libs/libgfortran-040039e1.so.5.0.0",
        "scipy.libs/libopenblas.so",
        "pkg-1.0.data/scripts/tool.so",
        "../../bin/thing.so",
        "pkg/README.txt",
    ]

    assert extension_modules(paths) == {
        "PIL._imaging",
        "PIL._webp",
        "yaml._yaml",
        "_cffi_backend",
        "pkg.plain",
    }


def wheel(name: str) -> FileInfo:
    return FileInfo(filename=name, url=f"https://files/{name}", packagetype="bdist_wheel")


FILES = [
    FileInfo("pkg-1.0.tar.gz", "https://files/pkg-1.0.tar.gz", "sdist"),
    wheel("pkg-1.0-py3-none-any.whl"),
    wheel("pkg-1.0-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"),
    wheel("pkg-1.0-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"),
    wheel("pkg-1.0-cp313-cp313t-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"),
    wheel("pkg-1.0-cp313-cp313-musllinux_1_2_x86_64.whl"),
    wheel("pkg-1.0-cp314-cp314-win_amd64.whl"),
    wheel("pkg-1.0-cp313-cp313-macosx_11_0_arm64.whl"),
]


def test_pick_wheel_prefers_this_platform_then_threading_then_newest() -> None:
    def pick(python: str, platform: str) -> str | None:
        found = pick_wheel(FILES, Target.parse(python, "current"), platform)
        return None if found is None else found.filename

    assert pick("3.15", "linux-x86_64") == FILES[3].filename
    assert pick("3.14t", "linux-x86_64") == FILES[4].filename
    assert pick("3.15", "musllinux-x86_64") == FILES[5].filename
    assert pick("3.15", "windows-amd64") == FILES[6].filename
    assert pick("3.15", "macos-arm64") == FILES[7].filename
    assert pick("3.15", "linux-aarch64") is None


def test_pick_wheel_skips_abi3_none_and_yanked() -> None:
    files = [
        wheel("pkg-1.0-cp39-abi3-manylinux_2_17_x86_64.whl"),
        FileInfo(
            "pkg-1.0-cp313-cp313-manylinux_2_17_x86_64.whl",
            "u",
            "bdist_wheel",
            yanked=True,
        ),
        wheel("pkg-1.0-cp313-none-manylinux_2_17_x86_64.whl"),
    ]

    found = pick_wheel(files, Target.parse("3.15", "current"), "linux-x86_64")

    assert found is not None
    assert found.filename == files[0].filename


class FakeIndex(Index):
    def __init__(self, files: list[FileInfo]) -> None:
        super().__init__(fetch=lambda url: b"{}")
        self.files = files

    def release_files(self, name: str, version: str) -> list[FileInfo]:
        return self.files


def zipped(names: list[str]) -> list[str]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"")
    return zipfile.ZipFile(buffer).namelist()


def test_index_reference_reads_the_picked_wheel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("canibuild.wheels._current_platform", lambda: "linux-x86_64")
    urls: list[str] = []

    def names(url: str) -> list[str]:
        urls.append(url)
        return zipped(["pkg/__init__.py", "pkg/_speedups.cpython-313-x86_64-linux-gnu.so"])

    reference = index_reference(FakeIndex(FILES), Target.parse("3.15", "current"), names)

    assert reference("pkg", "1.0") == (FILES[3].filename, frozenset({"pkg._speedups"}))
    assert urls == [FILES[3].url]


def test_index_reference_gives_up_quietly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("canibuild.wheels._current_platform", lambda: "linux-x86_64")

    def names(url: str) -> list[str]:
        raise FetchError("range requests not supported")

    target = Target.parse("3.15", "current")
    assert index_reference(FakeIndex(FILES), target, names)("pkg", "1.0") is None
    assert index_reference(FakeIndex(FILES[:2]), target, names)("pkg", "1.0") is None
