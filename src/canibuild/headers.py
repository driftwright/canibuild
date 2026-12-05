"""System packages that provide C headers a source build commonly can't find."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class SystemPackage:
    """The development package that ships a header, per package manager."""

    apt: str  # Debian, Ubuntu
    dnf: str  # Fedora, RHEL
    apk: str  # Alpine
    brew: str  # Homebrew


# Only headers that one well-known library provides. A header is matched by its full
# include path, or by the directory for libraries whose headers live in their own.
_FILES = {
    "yaml.h": SystemPackage("libyaml-dev", "libyaml-devel", "yaml-dev", "libyaml"),
    "ffi.h": SystemPackage("libffi-dev", "libffi-devel", "libffi-dev", "libffi"),
    "zlib.h": SystemPackage("zlib1g-dev", "zlib-devel", "zlib-dev", "zlib"),
    "libpq-fe.h": SystemPackage("libpq-dev", "libpq-devel", "libpq-dev", "libpq"),
    "jpeglib.h": SystemPackage(
        "libjpeg-dev", "libjpeg-turbo-devel", "libjpeg-turbo-dev", "jpeg-turbo"
    ),
    "ft2build.h": SystemPackage("libfreetype-dev", "freetype-devel", "freetype-dev", "freetype"),
}
_DIRECTORIES = {
    "openssl": SystemPackage("libssl-dev", "openssl-devel", "openssl-dev", "openssl"),
    "libxml": SystemPackage("libxml2-dev", "libxml2-devel", "libxml2-dev", "libxml2"),
    "libxslt": SystemPackage("libxslt1-dev", "libxslt-devel", "libxslt-dev", "libxslt"),
    "libexslt": SystemPackage("libxslt1-dev", "libxslt-devel", "libxslt-dev", "libxslt"),
}

# gcc: "fatal error: yaml.h: No such file or directory"
# clang: "fatal error: 'yaml.h' file not found"
_MISSING = re.compile(
    r"fatal error: (?:'(?P<clang>[^']+)' file not found"
    r"|(?P<gcc>[^\s:]+): No such file or directory)"
)


def missing_header(output: str) -> str | None:
    """The first header the compiler reported missing, if any."""

    match = _MISSING.search(output)
    if match is None:
        return None
    return match.group("clang") or match.group("gcc")


def system_package(header: str) -> SystemPackage | None:
    """The package that provides ``header``, when one is known for certain."""

    if header in _FILES:
        return _FILES[header]
    directory, _, rest = header.partition("/")
    if rest and directory in _DIRECTORIES:
        return _DIRECTORIES[directory]
    return None


def header_hint(output: str, platform: str | None = None) -> str:
    """A hint naming the system package to install for a missing header, or ""."""

    platform = sys.platform if platform is None else platform
    header = missing_header(output)
    if header is None:
        return ""
    package = system_package(header)
    if package is None:
        return ""
    if platform == "darwin":
        return f"{header} is missing: brew install {package.brew}"
    if platform.startswith("linux"):
        return (
            f"{header} is missing: install {package.apt} (apt), {package.dnf} (dnf) "
            f"or {package.apk} (apk)"
        )
    return ""
