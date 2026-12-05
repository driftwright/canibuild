"""Tests for exact pins declared by a package already in the input."""

from __future__ import annotations

from collections.abc import Callable

from canibuild.declared import exact_pin, exact_pins, from_sdist, from_wheel
from canibuild.sdist import inspect_sdist
from conftest import make_zip

Builder = Callable[[dict[str, str]], tuple[bytes, str]]

ENV = {
    "python_version": "3.12",
    "python_full_version": "3.12.0",
    "sys_platform": "linux",
    "platform_system": "Linux",
    "os_name": "posix",
    "extra": "",
}


def test_exact_equality_is_a_pin() -> None:
    pin = exact_pin("pandas==1.3.4", ENV)
    assert pin is not None
    assert pin.name == "pandas"
    assert pin.version == "1.3.4"
    assert pin.key == "pandas"


def test_arbitrary_equality_is_a_pin() -> None:
    pin = exact_pin("pandas===1.3.4", ENV)
    assert pin is not None
    assert pin.version == "1.3.4"


def test_ranges_and_wildcards_are_not_pins() -> None:
    for text in (
        "pandas>=1.3.4",
        "pandas~=1.3.4",
        "pandas>=1.3,<2",
        "pandas==1.3.*",
        "pandas",
        "pandas==1.3.4+cu11",
    ):
        assert exact_pin(text, ENV) is None, text


def test_marker_that_does_not_apply_is_skipped() -> None:
    assert exact_pin('pandas==1.3.4; python_version < "3.7"', ENV) is None
    pin = exact_pin('pandas==1.3.4; python_version >= "3.7"', ENV)
    assert pin is not None
    assert pin.version == "1.3.4"


def test_extra_marker_is_skipped() -> None:
    assert exact_pin('pytest==7.0.0; extra == "test"', ENV) is None


def test_url_requirement_is_skipped() -> None:
    assert exact_pin("pkg @ https://example.test/pkg-1.0.tar.gz", ENV) is None


def test_exact_pins_deduplicates_and_keeps_order() -> None:
    pins = exact_pins(
        ["numpy==1.21.0", "pandas>=1.0", "Pandas==1.21.0", "numpy==1.21.0"],
        ENV,
    )
    assert [(pin.key, pin.version) for pin in pins] == [("numpy", "1.21.0"), ("pandas", "1.21.0")]


def _info(build_sdist: Builder, files: dict[str, str]):
    data, filename = build_sdist(files)
    return inspect_sdist(data, filename)


def test_requires_dist_in_pkg_info(build_sdist: Builder) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/PKG-INFO": (
                "Metadata-Version: 2.1\nName: parent\nVersion: 1.0\n"
                "Requires-Dist: pandas (==1.3.4)\n"
                'Requires-Dist: pytest; extra == "test"\n'
            ),
            "pkg-1.0/setup.py": (
                'from setuptools import setup\nsetup(install_requires=["other==1.0"])\n'
            ),
        },
    )
    assert from_sdist(info) == ("pandas (==1.3.4)", 'pytest; extra == "test"')


def test_project_dependencies_in_pyproject(build_sdist: Builder) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/pyproject.toml": (
                "[project]\nname = 'parent'\nversion = '1.0'\ndependencies = [\"pandas==1.3.4\"]\n"
            )
        },
    )
    assert from_sdist(info) == ("pandas==1.3.4",)


def test_install_requires_in_setup_cfg(build_sdist: Builder) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/setup.cfg": (
                "[metadata]\nname = parent\n\n"
                "[options]\ninstall_requires =\n    pandas==1.3.4\n    numpy==1.21.0\n"
            )
        },
    )
    assert from_sdist(info) == ("pandas==1.3.4", "numpy==1.21.0")


def test_install_requires_literal_in_setup_py(build_sdist: Builder) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/setup.py": (
                "from setuptools import setup\n"
                'setup(name="parent", install_requires=["pandas==1.3.4"])\n'
            )
        },
    )
    assert from_sdist(info) == ("pandas==1.3.4",)


def test_install_requires_assignment_in_setup_py(build_sdist: Builder) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/setup.py": (
                "from setuptools import setup\n"
                'install_requires = ["pandas==1.3.4"]\n'
                "setup(name='parent', install_requires=install_requires)\n"
            )
        },
    )
    assert from_sdist(info) == ("pandas==1.3.4",)


def test_empty_project_dependencies_do_not_fall_through_to_setup_py(
    build_sdist: Builder,
) -> None:
    info = _info(
        build_sdist,
        {
            "pkg-1.0/pyproject.toml": (
                "[project]\nname = 'parent'\nversion = '1.0'\ndependencies = []\n"
            ),
            "pkg-1.0/setup.py": (
                'from setuptools import setup\nsetup(install_requires=["pandas==1.3.4"])\n'
            ),
        },
    )
    assert from_sdist(info) == ()


def _wheel(
    *,
    name: str = "parent",
    version: str = "1.0",
    requires: list[str] | None = None,
    metadata: str | None = None,
    extra: dict[str, str] | None = None,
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
    files = {
        f"{name}-{version}.dist-info/METADATA": metadata,
        f"{name}-{version}.dist-info/WHEEL": (
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
        ),
        f"{name}/__init__.py": "",
    }
    if extra:
        files.update(extra)
    return make_zip(files)


def test_from_wheel_reads_requires_dist() -> None:
    data = _wheel(requires=["pandas (==1.3.4)", 'pytest; extra == "test"'])
    assert from_wheel(data) == ("pandas (==1.3.4)", 'pytest; extra == "test"')


def test_from_wheel_empty_requires_dist_is_empty() -> None:
    data = _wheel(metadata=("Metadata-Version: 2.1\nName: parent\nVersion: 1.0\nRequires-Dist:\n"))
    assert from_wheel(data) == ()


def test_from_wheel_without_requires_dist_is_missing() -> None:
    assert from_wheel(_wheel()) is None


def test_from_wheel_without_metadata_is_missing() -> None:
    data = make_zip({"parent/__init__.py": ""})
    assert from_wheel(data) is None


def test_from_wheel_rejects_corrupt_bytes() -> None:
    assert from_wheel(b"not a wheel") is None
