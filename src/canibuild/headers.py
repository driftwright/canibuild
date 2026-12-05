"""System packages a source build needs, from the compiler's or the build's own messages."""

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
    brew_note: str = ""  # what else Homebrew needs, such as a PATH entry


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


_LCMS2 = SystemPackage("liblcms2-dev", "lcms2-devel", "lcms2-dev", "little-cms2")
_WEBP = SystemPackage("libwebp-dev", "libwebp-devel", "libwebp-dev", "webp")
_AVIF = SystemPackage("libavif-dev", "libavif-devel", "libavif-dev", "libavif")
_LIBPQ = SystemPackage(
    "libpq-dev",
    "libpq-devel",
    "libpq-dev",
    "libpq",
    brew_note="and put $(brew --prefix libpq)/bin on PATH",
)

# Messages a build prints when it looks for a library before compiling, each tied to
# one package's wording. Pillow lists the optional libraries it didn't find, and
# leaves out the matching extension module (lcms2: PIL._imagingcms).
_MESSAGES = [
    (re.compile(r"\*\*\* LITTLECMS2 support not available"), "lcms2", _LCMS2),
    (
        re.compile(r"\*\*\* FREETYPE2 support not available"),
        "FreeType",
        _FILES["ft2build.h"],
    ),
    (re.compile(r"\*\*\* WEBP support not available"), "libwebp", _WEBP),
    (re.compile(r"\*\*\* LIBAVIF support not available"), "libavif", _AVIF),
    # Pillow's required libraries: "The headers or library files could not be found for
    # zlib, a required dependency when compiling Pillow from source."
    (
        re.compile(r"could not be found for zlib,\s+a required dependency when compiling Pillow"),
        "zlib",
        _FILES["zlib.h"],
    ),
    (
        re.compile(r"could not be found for jpeg,\s+a required dependency when compiling Pillow"),
        "libjpeg",
        _FILES["jpeglib.h"],
    ),
    # psycopg2
    (re.compile(r"Error: pg_config executable not found"), "pg_config", _LIBPQ),
    # PyAV / av: pkg-config cannot find FFmpeg's libavformat.
    (
        re.compile(r"Package libavformat was not found in the pkg-config search path"),
        "libavformat",
        SystemPackage("libavformat-dev", "ffmpeg-devel", "ffmpeg-dev", "ffmpeg"),
    ),
]


# Plain advice for messages that name no package.
_NOTES = [
    (
        re.compile(
            r"(?:cc1|cc1plus|c\+\+|gcc|g\+\+): fatal error: Killed signal terminated program"
        ),
        "the compiler was killed, usually for lack of memory: try a lower --verify-jobs",
    ),
]


def _install(what: str, package: SystemPackage, platform: str) -> str:
    if platform == "darwin":
        note = f" {package.brew_note}" if package.brew_note else ""
        return f"{what} is missing: brew install {package.brew}{note}"
    if platform.startswith("linux"):
        return (
            f"{what} is missing: install {package.apt} (apt), {package.dnf} (dnf) "
            f"or {package.apk} (apk)"
        )
    return ""


def header_hint(output: str, platform: str | None = None) -> str:
    """A hint naming the system packages to install, or "".

    Covers a well-known header the compiler couldn't find and the library checks in
    ``_MESSAGES``.
    """

    platform = sys.platform if platform is None else platform
    hints: list[str] = []
    header = missing_header(output)
    if header is not None:
        package = system_package(header)
        if package is not None:
            hints.append(_install(header, package, platform))
    for pattern, what, package in _MESSAGES:
        if pattern.search(output):
            hints.append(_install(what, package, platform))
    hints.extend(note for pattern, note in _NOTES if pattern.search(output))
    return "; ".join(hint for hint in hints if hint)
