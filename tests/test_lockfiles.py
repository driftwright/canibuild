"""Tests for uv, poetry, pylock and requirements lockfile readers."""

from __future__ import annotations

from pathlib import Path

import pytest

from canibuild.lockfiles import (
    LockfileError,
    build_policy,
    detect_format,
    load,
    poetry_constraint_to_specifiers,
    requires_python,
)
from canibuild.model import Artifact, DirectSource
from canibuild.target import Target

FIXTURES = Path(__file__).parent / "fixtures"


def _by_name(pins):
    return {pin.name: pin for pin in pins}


def _linux_env():
    return Target.parse(python="3.13", platform="linux-x86_64").marker_env()


def _windows_env():
    return Target.parse(python="3.13", platform="windows-amd64").marker_env()


def test_detect_format() -> None:
    assert detect_format(Path("uv.lock")) == "uv.lock"
    assert detect_format(Path("app.uv.lock")) == "uv.lock"
    assert detect_format(Path("poetry.lock")) == "poetry.lock"
    assert detect_format(Path("app.poetry.lock")) == "poetry.lock"
    assert detect_format(Path("pylock.toml")) == "pylock"
    assert detect_format(Path("pylock.ci.toml")) == "pylock"
    assert detect_format(Path("requirements.txt")) == "requirements"
    assert detect_format(Path("requirements-dev.txt")) == "requirements"


def test_uv_parses_pins_and_artifacts() -> None:
    pins = load(FIXTURES / "uv.lock")
    by_name = _by_name(pins)

    assert len(pins) == 10
    assert by_name["demo"].source == "virtual"
    assert by_name["demo"].wheels is None
    assert by_name["demo"].sdist is None

    alpha = by_name["alpha"]
    assert alpha.version == "2.0.0"
    assert alpha.source == "registry"
    assert alpha.wheels == (
        Artifact(
            filename="alpha-2.0.0-py3-none-any.whl",
            url="https://files.example/packages/alpha-2.0.0-py3-none-any.whl",
        ),
    )
    assert alpha.sdist == Artifact(
        filename="alpha-2.0.0.tar.gz",
        url="https://files.example/packages/alpha-2.0.0.tar.gz",
    )

    sdist_only = by_name["sdist-only"]
    assert sdist_only.wheels == ()
    assert sdist_only.sdist is not None
    assert sdist_only.sdist.filename == "sdist_only-1.2.3.tar.gz"

    devpkg = by_name["devpkg"]
    assert devpkg.wheels == ()
    assert devpkg.sdist is None

    extrapkg = by_name["extrapkg"]
    assert extrapkg.sdist is not None
    assert extrapkg.sdist.filename == "extrapkg-4.0.0.tar.gz"
    assert extrapkg.sdist.url is None

    gitpkg = by_name["gitpkg"]
    assert gitpkg.source == "git"
    assert gitpkg.wheels is None
    assert gitpkg.sdist is None

    assert all(str(pin.lockfile) == str(FIXTURES / "uv.lock") for pin in pins)


def test_uv_prunes_by_marker_and_keeps_dev_and_extra_dependencies() -> None:
    linux_pins = load(FIXTURES / "uv.lock", _linux_env())
    linux_names = {pin.name for pin in linux_pins}

    assert "winonly" not in linux_names
    assert "orphan" not in linux_names
    assert {"devpkg", "extrapkg", "gitpkg", "alpha"} <= linux_names
    assert [pin.version for pin in linux_pins if pin.name == "dual"] == ["1.0.0"]

    windows_names = {pin.name for pin in load(FIXTURES / "uv.lock", _windows_env())}
    assert "winonly" in windows_names
    assert "devpkg" in windows_names
    assert "extrapkg" in windows_names


def test_uv_without_roots_returns_everything(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\n[[package]]\nname = "only"\nversion = "1.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )

    pins = load(lock, _linux_env())

    assert [pin.name for pin in pins] == ["only"]


def test_uv_bad_toml_raises(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text("[[package]\nname = ")

    with pytest.raises(LockfileError):
        load(lock)


def test_uv_missing_package_table_raises(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text("version = 1\nrevision = 3\n")

    with pytest.raises(LockfileError):
        load(lock)


def test_pylock_parses_sources_and_artifacts() -> None:
    pins = load(FIXTURES / "pylock.toml")
    by_name = _by_name(pins)

    assert len(pins) == 7
    assert by_name["myproject"].source == "editable"
    alpha = by_name["alpha"]
    assert alpha.wheels == (
        Artifact(
            filename="alpha-2.0.0-py3-none-any.whl",
            url="https://files.example/packages/alpha-2.0.0-py3-none-any.whl",
        ),
    )
    assert alpha.sdist == Artifact(
        filename="alpha-2.0.0.tar.gz",
        url="https://files.example/packages/alpha-2.0.0.tar.gz",
    )

    winonly = by_name["winonly"]
    assert winonly.wheels is not None
    assert winonly.wheels[0].filename == "winonly-0.5.0-cp313-cp313-win_amd64.whl"

    gitpkg = by_name["gitpkg"]
    assert gitpkg.source == "git"
    assert gitpkg.wheels is None
    assert gitpkg.sdist is not None
    assert gitpkg.sdist.filename == "gitpkg-0.1.0.tar.gz"

    localpkg = by_name["localpkg"]
    assert localpkg.source == "path"
    assert localpkg.wheels is None
    assert localpkg.sdist is not None
    assert localpkg.sdist.filename == "localpkg-1.0.0.tar.gz"
    assert localpkg.sdist.url is None

    archivepkg = by_name["archivepkg"]
    assert archivepkg.source == "url"
    assert archivepkg.wheels is None

    nowheels = by_name["nowheels"]
    assert nowheels.source == "registry"
    assert nowheels.wheels == ()
    assert nowheels.sdist is None


def test_pylock_prunes_markers() -> None:
    linux_names = {pin.name for pin in load(FIXTURES / "pylock.toml", _linux_env())}
    assert "alpha" in linux_names
    assert "winonly" not in linux_names

    windows_names = {pin.name for pin in load(FIXTURES / "pylock.toml", _windows_env())}
    assert "winonly" in windows_names


def test_pylock_rejects_unknown_lock_version(tmp_path: Path) -> None:
    lock = tmp_path / "pylock.toml"
    lock.write_text('lock-version = "2.0"\npackages = []\n')

    with pytest.raises(LockfileError):
        load(lock)


def test_requirements_parses_pins_and_line_numbers() -> None:
    pins = load(FIXTURES / "requirements.txt")
    by_name = _by_name(pins)

    assert {
        "basepkg",
        "pinned",
        "range",
        "unpinned",
        "markerpkg",
        "editablepkg",
        "gitpkg",
        "namedurl",
        "localpkg",
    } <= set(by_name)

    basepkg = by_name["basepkg"]
    assert basepkg.version == "1.0"
    assert basepkg.line == 2
    assert basepkg.lockfile == str(FIXTURES / "base.txt")

    pinned = by_name["pinned"]
    assert pinned.version == "2.3.4"
    assert pinned.specifier is None
    assert pinned.line == 5
    assert pinned.lockfile == str(FIXTURES / "requirements.txt")

    unpinned = by_name["unpinned"]
    assert unpinned.version is None
    assert unpinned.specifier == ""

    ranged = by_name["range"]
    assert ranged.version is None
    assert ranged.specifier is not None
    assert ">=1" in ranged.specifier
    assert "<2" in ranged.specifier

    assert by_name["editablepkg"].source == "editable"
    assert by_name["editablepkg"].version is None
    assert by_name["gitpkg"].source == "git"
    assert by_name["namedurl"].source == "url"
    assert by_name["namedurl"].name == "namedurl"
    assert by_name["localpkg"].source == "path"
    assert any(pin.source == "url" and pin.name.startswith("urlpkg") for pin in pins)


def test_requirements_prunes_markers() -> None:
    linux_names = {pin.name for pin in load(FIXTURES / "requirements.txt", _linux_env())}
    assert "markerpkg" not in linux_names

    windows_names = {pin.name for pin in load(FIXTURES / "requirements.txt", _windows_env())}
    assert "markerpkg" in windows_names


def test_requirements_include_cycle_raises(tmp_path: Path) -> None:
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("-r second.txt\n")
    second.write_text("-r first.txt\n")

    with pytest.raises(LockfileError):
        load(first)


def test_requirements_bad_line_raises(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("not a valid requirement ===\n")

    with pytest.raises(LockfileError):
        load(requirements)


def test_uv_reads_direct_git_url_and_path_sources() -> None:
    pins = _by_name(load(FIXTURES / "uv-direct-sources.uv.lock"))

    flatdict = pins["flatdict"].direct
    assert flatdict == DirectSource(
        "git",
        "https://github.com/gmr/flatdict",
        "f86186671944e39ae194b49c5f444d69ffa37424",
    )
    assert pins["jproperties"].direct == DirectSource(
        "url",
        "https://files.pythonhosted.org/packages/source/j/jproperties/jproperties-2.1.1.tar.gz",
    )
    assert pins["localpkg"].direct == DirectSource("path", "libs/localpkg")
    assert pins["demo"].direct is None


def test_uv_git_subdirectory_comes_from_the_query(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\n[[package]]\nname = "one"\nversion = "1.0"\n'
        'source = { git = "https://example.test/repo?rev=v1&subdirectory=pkg#abc123" }\n'
    )

    assert load(lock)[0].direct == DirectSource("git", "https://example.test/repo", "abc123", "pkg")


def test_pylock_reads_vcs_directory_and_archive_sources(tmp_path: Path) -> None:
    lock = tmp_path / "pylock.toml"
    lock.write_text(
        'lock-version = "1.0"\n'
        "[[packages]]\n"
        'name = "gitpkg"\n'
        'vcs = { type = "git", url = "https://example.test/repo.git", '
        'requested-revision = "v1", commit-id = "abc123", subdirectory = "pkg" }\n'
        "[[packages]]\n"
        'name = "hgpkg"\n'
        'vcs = { type = "hg", url = "https://example.test/repo" }\n'
        "[[packages]]\n"
        'name = "localpkg"\n'
        'directory = { path = "vendor/localpkg", editable = true, subdirectory = "src" }\n'
        "[[packages]]\n"
        'name = "archivepkg"\n'
        'archive = { url = "https://example.test/archive.tar.gz", subdirectory = "pkg" }\n'
        "[[packages]]\n"
        'name = "archivepath"\n'
        'archive = { path = "dist/archive.zip" }\n'
    )

    by_name = _by_name(load(lock))

    assert by_name["gitpkg"].direct == DirectSource(
        "git", "https://example.test/repo.git", "abc123", "pkg"
    )
    assert by_name["hgpkg"].direct is None
    assert by_name["localpkg"].direct == DirectSource("path", "vendor/localpkg", subdirectory="src")
    assert by_name["archivepkg"].direct == DirectSource(
        "url", "https://example.test/archive.tar.gz", subdirectory="pkg"
    )
    assert by_name["archivepath"].direct == DirectSource("path", "dist/archive.zip")


def test_uv_direct_git_prefers_the_commit_fragment() -> None:
    pins = _by_name(load(FIXTURES / "uv-direct-sources.uv.lock"))

    assert pins["flatdict"].direct is not None
    assert pins["flatdict"].direct.revision == ("f86186671944e39ae194b49c5f444d69ffa37424")


def test_requirements_reads_direct_sources(tmp_path: Path) -> None:
    archive = tmp_path / "local.tar.gz"
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "git+ssh://git@github.com/o/r.git@v1#egg=r\n"
        "-e ./pkg\n"
        "-e git+https://example.test/editable.git@v2#egg=editable\n"
        f"pkg2 @ {archive.as_uri()}\n"
        "name @ https://files.example/name-1.0-py3-none-any.whl\n"
        "https://files.example/bare-1.0.tar.gz\n"
        "sub @ git+https://example.test/repo.git@rev#subdirectory=packages/one\n"
    )

    by_name = _by_name(load(requirements))

    assert by_name["r"].source == "git"
    assert by_name["r"].direct == DirectSource("git", "ssh://git@github.com/o/r.git", "v1")
    assert by_name["pkg"].source == "editable"
    assert by_name["pkg"].direct == DirectSource("path", "./pkg")
    assert by_name["editable"].direct == DirectSource(
        "git", "https://example.test/editable.git", "v2"
    )
    assert by_name["pkg2"].source == "path"
    pkg2 = by_name["pkg2"].direct
    assert pkg2 is not None and pkg2.kind == "path"
    assert Path(pkg2.location) == archive
    assert by_name["name"].direct == DirectSource(
        "url", "https://files.example/name-1.0-py3-none-any.whl"
    )
    assert by_name["bare-1.0.tar.gz"].direct == DirectSource(
        "url", "https://files.example/bare-1.0.tar.gz"
    )
    assert by_name["sub"].direct == DirectSource(
        "git", "https://example.test/repo.git", "rev", "packages/one"
    )


def test_uv_lock_policy_reads_pyproject_and_uv_toml(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text("version = 1\n")
    (tmp_path / "pyproject.toml").write_text(
        "[tool.uv]\n"
        "no-binary = true\n"
        'no-binary-package = ["Foo_Bar"]\n'
        'no-build-package = ["numpy"]\n'
    )
    (tmp_path / "uv.toml").write_text("no-build = true\n")

    policy = build_policy(lock)

    assert policy.no_binary_all is True
    assert policy.no_binary == frozenset({"foo-bar"})
    assert policy.no_build_all is True
    assert policy.no_build == frozenset({"numpy"})
    assert policy.origins == ("pyproject.toml [tool.uv]", "uv.toml")


def test_pylock_policy_reads_pip_tables(tmp_path: Path) -> None:
    lock = tmp_path / "pylock.toml"
    lock.write_text('lock-version = "1.0"\npackages = []\n')
    (tmp_path / "pyproject.toml").write_text('[tool.uv.pip]\nno-binary = [":all:"]\n')
    (tmp_path / "uv.toml").write_text('[pip]\nonly-binary = ["foo"]\n')

    policy = build_policy(lock)

    assert policy.no_binary_all is True
    assert policy.no_build == frozenset({"foo"})
    assert policy.origins == ("pyproject.toml [tool.uv.pip]", "uv.toml [pip]")
    assert policy.forbids_wheels("foo") is False
    assert policy.forbids_builds("foo") is True


def test_requirements_policy_options_follow_file_order(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("--only-binary :all:\n--no-binary foo\n")

    policy = build_policy(requirements)

    assert policy.no_build_all is True
    assert policy.no_binary == frozenset({"foo"})
    assert policy.origins == ("requirements.txt",)
    assert policy.forbids_wheels("foo") is True
    assert policy.forbids_builds("foo") is False
    assert policy.forbids_wheels("bar") is False
    assert policy.forbids_builds("bar") is True


def test_requirements_policy_options_include(tmp_path: Path) -> None:
    included = tmp_path / "more.txt"
    included.write_text("--no-binary=foo,Bar\n")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text("-r more.txt\n--only-binary baz\n")

    policy = build_policy(requirements)

    assert policy.no_binary == frozenset({"foo", "bar"})
    assert policy.no_build == frozenset({"baz"})
    assert policy.origins == ("more.txt", "requirements.txt")


def test_requirements_policy_none_clears_only_that_option(tmp_path: Path) -> None:
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        "--no-binary foo\n--no-binary :none:\n--no-binary bar\n"
        "--only-binary baz\n--only-binary :none:\n"
    )

    policy = build_policy(requirements)

    assert policy.no_binary == frozenset({"bar"})
    assert policy.no_build == frozenset()
    assert policy.no_binary_all is False
    assert policy.no_build_all is False


def test_invalid_policy_toml_raises(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text("version = 1\n")
    (tmp_path / "pyproject.toml").write_text("[tool.uv\n")

    with pytest.raises(LockfileError):
        build_policy(lock)


def test_poetry_parses_pins_sources_and_artifacts() -> None:
    pins = load(FIXTURES / "poetry.lock")
    by_name = _by_name(pins)

    assert len(pins) == 12
    alpha = by_name["alpha"]
    assert alpha.version == "2.0.0"
    assert alpha.source == "registry"
    assert alpha.wheels == (Artifact(filename="alpha-2.0.0-py3-none-any.whl"),)
    assert alpha.sdist == Artifact(filename="alpha-2.0.0.tar.gz")

    sdist_only = by_name["sdist-only"]
    assert sdist_only.wheels == ()
    assert sdist_only.sdist == Artifact(filename="sdist_only-1.2.3.tar.gz")

    winonly = by_name["winonly"]
    assert winonly.marker == 'sys_platform == "win32"'
    assert winonly.wheels is not None
    assert winonly.wheels[0].filename == "winonly-0.5.0-cp313-cp313-win_amd64.whl"

    assert by_name["devpkg"].source == "registry"
    assert by_name["extrapkg"].sdist == Artifact(filename="extrapkg-4.0.0.tar.gz")
    assert by_name["extrapkg"].wheels == ()
    assert by_name["extrapkg"].marker == 'extra == "pretty"'

    gitpkg = by_name["gitpkg"]
    assert gitpkg.source == "git"
    assert gitpkg.wheels is None
    assert gitpkg.sdist is None
    assert gitpkg.direct == DirectSource(
        "git", "https://github.com/example/gitpkg.git", "abc123def456", "pkg"
    )

    localpkg = by_name["localpkg"]
    assert localpkg.source == "editable"
    assert localpkg.direct == DirectSource("path", "vendor/localpkg")

    archivepkg = by_name["archivepkg"]
    assert archivepkg.source == "url"
    assert archivepkg.sdist == Artifact(
        filename="archivepkg-1.0.0.tar.gz",
        url="https://files.example/archivepkg-1.0.0.tar.gz",
    )
    assert archivepkg.direct == DirectSource("url", "https://files.example/archivepkg-1.0.0.tar.gz")

    filepkg = by_name["filepkg"]
    assert filepkg.source == "path"
    assert filepkg.sdist == Artifact(filename="filepkg-1.0.0.tar.gz")
    assert filepkg.direct == DirectSource("path", "vendor/filepkg-1.0.0.tar.gz")

    legacyidx = by_name["legacyidx"]
    assert legacyidx.source == "registry"
    assert legacyidx.direct is None
    assert legacyidx.wheels == (Artifact(filename="legacyidx-1.0.0-py3-none-any.whl"),)

    assert by_name["hgpkg"].source == "hg"
    assert by_name["hgpkg"].direct is None

    assert all(str(pin.lockfile) == str(FIXTURES / "poetry.lock") for pin in pins)


def test_poetry_keeps_dev_and_extra_and_prunes_markers_and_python() -> None:
    linux_pins = load(FIXTURES / "poetry.lock", _linux_env())
    linux_names = {pin.name for pin in linux_pins}

    assert "winonly" not in linux_names
    assert "oldpython" not in linux_names
    assert {"alpha", "devpkg", "extrapkg", "gitpkg", "sdist-only"} <= linux_names

    windows_names = {pin.name for pin in load(FIXTURES / "poetry.lock", _windows_env())}
    assert "winonly" in windows_names
    assert "devpkg" in windows_names
    assert "extrapkg" in windows_names
    assert "oldpython" not in windows_names


def test_poetry_requires_python() -> None:
    assert requires_python(FIXTURES / "poetry.lock") == ">=3.10"
    assert requires_python(FIXTURES / "uv.lock") == ">=3.10"
    assert requires_python(FIXTURES / "requirements.txt") is None


def test_poetry_constraint_conversion() -> None:
    assert poetry_constraint_to_specifiers("*") is None
    assert poetry_constraint_to_specifiers(">=3.10") == ">=3.10"
    assert poetry_constraint_to_specifiers("^3.10") == ">=3.10,<4.0.0"
    assert poetry_constraint_to_specifiers("^0.2.3") == ">=0.2.3,<0.3.0"
    assert poetry_constraint_to_specifiers("^0.0.3") == ">=0.0.3,<0.0.4"
    assert poetry_constraint_to_specifiers("~3.10") == ">=3.10,<3.11.0"
    assert poetry_constraint_to_specifiers("~1.2.3") == ">=1.2.3,<1.3.0"
    assert poetry_constraint_to_specifiers("~1") == ">=1,<2.0.0"
    assert poetry_constraint_to_specifiers("=3.10") == "==3.10"
    assert poetry_constraint_to_specifiers("==1.3.4") == "==1.3.4"
    assert poetry_constraint_to_specifiers(">=3.10,<3.13") == ">=3.10,<3.13"
    assert poetry_constraint_to_specifiers("^3.10 || ^3.11") is None
    assert poetry_constraint_to_specifiers("3.10") == ">=3.10,<4.0.0"


def test_poetry_requires_python_converts_caret(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
        '[[package]]\nname = "alpha"\nversion = "1.0.0"\n'
        "files = []\n"
        '[metadata]\nlock-version = "2.0"\npython-versions = "^3.10"\n'
        'content-hash = "abcd"\n'
    )
    assert requires_python(lock) == ">=3.10,<4.0.0"


def test_poetry_rejects_unknown_or_missing_lock_version(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text('[metadata]\nlock-version = "3.0"\npackage = []\n')
    with pytest.raises(LockfileError, match="unsupported lock-version"):
        load(lock)

    lock.write_text("package = []\n")
    with pytest.raises(LockfileError, match="missing the \\[metadata\\] table"):
        load(lock)

    lock.write_text('[metadata]\npython-versions = "*"\npackage = []\n')
    with pytest.raises(LockfileError, match="unsupported lock-version"):
        load(lock)


def test_poetry_reads_metadata_files_from_lock_version_1_1(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
        "[[package]]\n"
        'name = "Alpha"\n'
        'version = "2.0.0"\n'
        'category = "main"\n'
        "optional = false\n"
        'python-versions = "*"\n'
        "[[package]]\n"
        'name = "devpkg"\n'
        'version = "3.0.0"\n'
        'category = "dev"\n'
        "optional = false\n"
        'python-versions = "*"\n'
        "[[package]]\n"
        'name = "gitpkg"\n'
        'version = "0.1.0"\n'
        'category = "main"\n'
        "optional = false\n"
        'python-versions = "*"\n'
        "[package.source]\n"
        'type = "git"\n'
        'url = "https://example.test/repo.git"\n'
        'reference = "v1"\n'
        "[metadata]\n"
        'lock-version = "1.1"\n'
        'python-versions = "^3.9"\n'
        'content-hash = "abcd"\n'
        "[metadata.files]\n"
        "alpha = [\n"
        '    {file = "alpha-2.0.0-py3-none-any.whl", hash = "sha256:aaa"},\n'
        '    {file = "alpha-2.0.0.tar.gz", hash = "sha256:bbb"},\n'
        "]\n"
        "devpkg = [\n"
        '    {file = "devpkg-3.0.0.tar.gz", hash = "sha256:ccc"},\n'
        "]\n"
    )

    pins = _by_name(load(lock, _linux_env()))

    assert pins["Alpha"].wheels == (Artifact(filename="alpha-2.0.0-py3-none-any.whl"),)
    assert pins["Alpha"].sdist == Artifact(filename="alpha-2.0.0.tar.gz")
    assert pins["devpkg"].sdist == Artifact(filename="devpkg-3.0.0.tar.gz")
    assert pins["devpkg"].wheels == ()
    assert pins["gitpkg"].source == "git"
    assert pins["gitpkg"].direct == DirectSource("git", "https://example.test/repo.git", "v1")
    assert requires_python(lock) == ">=3.9,<4.0.0"


def test_poetry_1_0_lock_without_markers_keeps_all_packages() -> None:
    lock = FIXTURES / "poetry-1.0" / "poetry.lock"
    names = {pin.name for pin in load(lock, _linux_env())}
    assert names == {"alpha", "pywin32"}
    assert {pin.name for pin in load(lock, _windows_env())} == {"alpha", "pywin32"}
    assert all(pin.marker is None for pin in load(lock))


def test_poetry_1_0_singular_marker_field_is_honored(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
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
        'marker = \'sys_platform == "win32" and python_version >= "3.6"\'\n'
        "[[package]]\n"
        'name = "colorama"\n'
        'version = "0.4.3"\n'
        'category = "dev"\n'
        "optional = false\n"
        'python-versions = "*"\n'
        "marker = 'sys_platform == \"win32\"'\n"
        "[metadata]\n"
        'lock-version = "1.0"\n'
        'python-versions = "*"\n'
        'content-hash = "abcd"\n'
        "[metadata.files]\n"
        'alpha = [{file = "alpha-1.0.0-py3-none-any.whl", hash = "sha256:aaa"}]\n'
        'pywin32 = [{file = "pywin32-228-cp39-cp39-win_amd64.whl", hash = "sha256:bbb"}]\n'
        'colorama = [{file = "colorama-0.4.3-py2.py3-none-any.whl", hash = "sha256:ccc"}]\n'
    )

    linux = _by_name(load(lock, _linux_env()))
    assert "alpha" in linux
    assert "pywin32" not in linux
    assert "colorama" not in linux

    windows = _by_name(load(lock, _windows_env()))
    assert "pywin32" in windows
    assert windows["pywin32"].marker == 'sys_platform == "win32" and python_version >= "3.6"'
    assert "colorama" in windows
    assert windows["colorama"].marker == 'sys_platform == "win32"'


def test_poetry_prefers_markers_when_both_fields_exist(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
        "[[package]]\n"
        'name = "winonly"\n'
        'version = "1.0.0"\n'
        'python-versions = "*"\n'
        "marker = \"sys_platform == 'linux'\"\n"
        "markers = \"sys_platform == 'win32'\"\n"
        'files = [{file = "winonly-1.0.0.tar.gz", hash = "sha256:aaa"}]\n'
        "[metadata]\n"
        'lock-version = "1.1"\n'
        'python-versions = "*"\n'
    )

    assert not any(pin.name == "winonly" for pin in load(lock, _linux_env()))
    assert any(pin.name == "winonly" for pin in load(lock, _windows_env()))


def test_poetry_marker_table_keeps_package_if_any_group_matches(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
        "[[package]]\n"
        'name = "mixed"\n'
        'version = "1.0.0"\n'
        "optional = false\n"
        'python-versions = "*"\n'
        'groups = ["main", "dev"]\n'
        "markers = {main = \"sys_platform == 'win32'\", dev = \"sys_platform == 'linux'\"}\n"
        'files = [{file = "mixed-1.0.0.tar.gz", hash = "sha256:aaa"}]\n'
        "[metadata]\n"
        'lock-version = "2.1"\n'
        'python-versions = "*"\n'
    )

    assert any(pin.name == "mixed" for pin in load(lock, _linux_env()))
    assert any(pin.name == "mixed" for pin in load(lock, _windows_env()))


def test_poetry_policy_ignores_tool_uv(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text('package = []\n[metadata]\nlock-version = "2.1"\npython-versions = "*"\n')
    (tmp_path / "pyproject.toml").write_text("[tool.uv]\nno-binary = true\n")

    policy = build_policy(lock)

    assert policy.no_binary_all is False
    assert policy.describe() is None


def test_poetry_empty_package_list_is_ok(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text('[metadata]\nlock-version = "1.0"\npython-versions = "*"\n')
    assert load(lock) == []


def test_poetry_directory_root_has_no_direct_source(tmp_path: Path) -> None:
    lock = tmp_path / "poetry.lock"
    lock.write_text(
        "[[package]]\n"
        'name = "root"\n'
        'version = "0.1.0"\n'
        "develop = true\n"
        'source = {type = "directory", url = "."}\n'
        "[metadata]\n"
        'lock-version = "2.0"\n'
        'python-versions = "*"\n'
    )
    pin = load(lock)[0]
    assert pin.source == "editable"
    assert pin.direct is None
