"""Tests for system-package hints for missing C headers."""

from __future__ import annotations

import pytest

from canibuild.headers import header_hint, missing_header, system_package

GCC = "yaml/_yaml.h:2:10: fatal error: yaml.h: No such file or directory\n    2 | #include <yaml.h>"
CLANG = "src/_cffi_backend.c:15:10: fatal error: 'ffi.h' file not found"


def test_gcc_and_clang_messages_name_the_header() -> None:
    assert missing_header(GCC) == "yaml.h"
    assert missing_header(CLANG) == "ffi.h"
    assert missing_header("error: command 'gcc' failed") is None


@pytest.mark.parametrize(
    "header, apt",
    [
        ("yaml.h", "libyaml-dev"),
        ("ffi.h", "libffi-dev"),
        ("zlib.h", "zlib1g-dev"),
        ("openssl/ssl.h", "libssl-dev"),
        ("openssl/opensslv.h", "libssl-dev"),
        ("libxml/xmlversion.h", "libxml2-dev"),
        ("libxslt/xsltconfig.h", "libxslt1-dev"),
        ("libpq-fe.h", "libpq-dev"),
    ],
)
def test_known_headers(header: str, apt: str) -> None:
    package = system_package(header)
    assert package is not None
    assert package.apt == apt


@pytest.mark.parametrize("header", ["Python.h", "openssl.h", "foo/yaml.h", "config.h", "libxml"])
def test_unknown_or_ambiguous_headers_have_no_package(header: str) -> None:
    assert system_package(header) is None


def test_hint_per_platform() -> None:
    assert header_hint(GCC, "linux") == (
        "yaml.h is missing: install libyaml-dev (apt), libyaml-devel (dnf) or yaml-dev (apk)"
    )
    assert header_hint(CLANG, "darwin") == "ffi.h is missing: brew install libffi"
    assert header_hint(GCC, "win32") == ""
    assert header_hint("fatal error: Python.h: No such file or directory", "linux") == ""


PILLOW_SUMMARY = """\
DEBUG --------------------------------------------------------------------
DEBUG --- JPEG support available
DEBUG *** LIBTIFF support not available
DEBUG --- FREETYPE2 support available
DEBUG *** LITTLECMS2 support not available
DEBUG *** WEBP support not available
DEBUG --- LIBAVIF support available
"""


def test_pillow_library_summary_names_the_missing_libraries() -> None:
    assert header_hint(PILLOW_SUMMARY, "linux") == (
        "lcms2 is missing: install liblcms2-dev (apt), lcms2-devel (dnf) or lcms2-dev (apk); "
        "libwebp is missing: install libwebp-dev (apt), libwebp-devel (dnf) or libwebp-dev (apk)"
    )
    assert header_hint(PILLOW_SUMMARY, "darwin") == (
        "lcms2 is missing: brew install little-cms2; libwebp is missing: brew install webp"
    )


def test_available_libraries_and_unmapped_ones_get_no_hint() -> None:
    summary = "--- LITTLECMS2 support available\n*** LIBTIFF support not available\n"
    assert header_hint(summary, "linux") == ""


def test_pg_config_not_found() -> None:
    output = "Error: pg_config executable not found.\n\npg_config is required to build psycopg2"
    assert header_hint(output, "linux") == (
        "pg_config is missing: install libpq-dev (apt), libpq-devel (dnf) or libpq-dev (apk)"
    )
    assert header_hint(output, "darwin") == (
        "pg_config is missing: brew install libpq and put $(brew --prefix libpq)/bin on PATH"
    )


def test_header_and_library_hints_combine() -> None:
    output = GCC + "\n*** LITTLECMS2 support not available\n"
    assert header_hint(output, "darwin") == (
        "yaml.h is missing: brew install libyaml; lcms2 is missing: brew install little-cms2"
    )


def test_pillow_required_dependency() -> None:
    output = (
        "RequiredDependencyException:\n\n"
        "The headers or library files could not be found for jpeg,\n"
        "a required dependency when compiling Pillow from source.\n"
    )
    assert header_hint(output, "linux") == (
        "libjpeg is missing: install libjpeg-dev (apt), libjpeg-turbo-devel (dnf) "
        "or libjpeg-turbo-dev (apk)"
    )


def test_compiler_killed_for_memory() -> None:
    output = "c++: fatal error: Killed signal terminated program cc1plus\ncompilation terminated."
    assert header_hint(output, "linux") == (
        "the compiler was killed, usually for lack of memory: try a lower --verify-jobs"
    )
    assert header_hint(output, "win32").startswith("the compiler was killed")


def test_libavformat_pkgconfig_hint() -> None:
    output = (
        "Package libavformat was not found in the pkg-config search path.\n"
        "pkg-config could not find libraries ['avformat', 'avcodec']\n"
    )
    assert header_hint(output, "linux") == (
        "libavformat is missing: install libavformat-dev (apt), ffmpeg-devel (dnf) "
        "or ffmpeg-dev (apk)"
    )
    assert header_hint(output, "darwin") == "libavformat is missing: brew install ffmpeg"
