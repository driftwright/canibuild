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
