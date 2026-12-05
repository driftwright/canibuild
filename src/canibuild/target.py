"""Describe the interpreter and platform a lockfile will be installed on."""

from __future__ import annotations

import platform as platform_module
import re
import sys
import sysconfig
from dataclasses import dataclass

import packaging.markers
import packaging.tags
from packaging.tags import Tag
from packaging.utils import InvalidWheelFilename, parse_wheel_filename

_ALIASES = {
    "current": "current",
    "linux-x86-64": "linux-x86_64",
    "linux": "linux-x86_64",
    "manylinux-x86-64": "linux-x86_64",
    "linux-aarch64": "linux-aarch64",
    "manylinux-aarch64": "linux-aarch64",
    "musllinux-x86-64": "musllinux-x86_64",
    "musllinux-aarch64": "musllinux-aarch64",
    "macos-arm64": "macos-arm64",
    "macos": "macos-arm64",
    "macos-x86-64": "macos-x86_64",
    "windows-amd64": "windows-amd64",
    "windows": "windows-amd64",
    "win-amd64": "windows-amd64",
    "windows-arm64": "windows-arm64",
    "windows-x86": "windows-x86",
    "win32": "windows-x86",
}


def _current_python() -> tuple[tuple[int, int], str]:
    return (sys.version_info[0], sys.version_info[1]), platform_module.python_version()


def _current_free_threaded() -> bool:
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def _current_platform() -> str:
    system = sys.platform
    machine = platform_module.machine().lower()
    if system.startswith("linux"):
        if machine in {"aarch64", "arm64"}:
            arch = "aarch64"
        elif machine in {"x86_64", "amd64"}:
            arch = "x86_64"
        else:
            arch = machine
        if platform_module.libc_ver()[0].lower() == "musl":
            return f"musllinux-{arch}"
        return f"linux-{arch}"
    if system == "darwin":
        return "macos-arm64" if machine in {"arm64", "aarch64"} else "macos-x86_64"
    if system in {"win32", "cygwin"}:
        if machine in {"arm64", "aarch64"}:
            return "windows-arm64"
        if machine in {"x86", "i386", "i686"}:
            return "windows-x86"
        return "windows-amd64"
    return f"{system}-{machine}"


def _parse_python(value: str) -> tuple[tuple[int, int], str, bool]:
    """Parse "3.14", "3.14.1", "cp314", or a free-threaded "3.14t" / "cp314t"."""
    text = value.strip().lower()
    if text.startswith("cp"):
        text = text[2:]
    free_threaded = text.endswith("t")
    if free_threaded:
        text = text[:-1]
    if not re.fullmatch(r"\d+(?:\.\d+){0,2}", text):
        raise ValueError(f"invalid Python version {value!r}; try '3.13' or 'cp313'")
    parts = text.split(".")
    if len(parts) == 1:
        digits = parts[0]
        if len(digits) < 2:
            raise ValueError(f"invalid Python version {value!r}; try '3.13' or 'cp313'")
        major, minor, patch = int(digits[0]), int(digits[1:]), 0
    elif len(parts) == 2:
        major, minor, patch = int(parts[0]), int(parts[1]), 0
    else:
        major, minor, patch = int(parts[0]), int(parts[1]), int(parts[2])
    if major != 3:
        raise ValueError(f"unsupported Python version {value!r}; only Python 3 is supported")
    if free_threaded and minor < 13:
        raise ValueError(f"free-threaded builds start with Python 3.13, not {value!r}")
    return (major, minor), f"{major}.{minor}.{patch}", free_threaded


def _parse_platform(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("platform cannot be empty")
    key = text.lower().replace("_", "-")
    if key in _ALIASES:
        return _ALIASES[key]
    lowered = text.lower()
    if lowered == "any" or "_" in lowered:
        return lowered
    raise ValueError(
        f"unknown platform {value!r}; use an alias such as 'linux-x86_64' "
        "or a raw platform tag such as 'manylinux_2_28_x86_64'"
    )


def _manylinux_tags(arch: str, maximum: int, minimum: int) -> list[str]:
    if maximum < minimum:
        return []
    tags = [f"manylinux_2_{n}_{arch}" for n in range(maximum, minimum - 1, -1)]
    if maximum >= 17 >= minimum:
        tags.append(f"manylinux2014_{arch}")
    if arch == "x86_64":
        if maximum >= 12 >= minimum:
            tags.append("manylinux2010_x86_64")
        if maximum >= 5 >= minimum:
            tags.append("manylinux1_x86_64")
    return tags


def _platform_tags(platform: str) -> list[str]:
    if platform == "current":
        platform = _current_platform()
    if platform == "linux-x86_64":
        return _manylinux_tags("x86_64", 40, 5) + ["linux_x86_64"]
    if platform == "linux-aarch64":
        return _manylinux_tags("aarch64", 40, 17) + ["linux_aarch64"]
    if platform == "musllinux-x86_64":
        tags = [f"musllinux_1_{n}_x86_64" for n in range(3)]
        return tags + ["linux_x86_64"]
    if platform == "musllinux-aarch64":
        tags = [f"musllinux_1_{n}_aarch64" for n in range(3)]
        return tags + ["linux_aarch64"]
    if platform == "macos-arm64":
        tags = []
        for version in range(11, 27):
            tags.append(f"macosx_{version}_0_arm64")
            tags.append(f"macosx_{version}_0_universal2")
        for version in range(9, 17):
            tags.append(f"macosx_10_{version}_universal2")
        return tags
    if platform == "macos-x86_64":
        tags = []
        for minor in range(4, 17):
            for arch in ("x86_64", "intel", "universal2", "universal"):
                tags.append(f"macosx_10_{minor}_{arch}")
        for version in range(11, 27):
            tags.append(f"macosx_{version}_0_x86_64")
            tags.append(f"macosx_{version}_0_universal2")
        return tags
    if platform == "windows-amd64":
        return ["win_amd64"]
    if platform == "windows-arm64":
        return ["win_arm64"]
    if platform == "windows-x86":
        return ["win32"]
    match = re.fullmatch(r"manylinux_2_(\d+)_(.+)", platform)
    if match:
        maximum = int(match.group(1))
        arch = match.group(2)
        minimum = 5 if arch == "x86_64" else 17
        return _manylinux_tags(arch, maximum, minimum) or [platform]
    return [platform]


def _family_machine(platform: str) -> tuple[str | None, str]:
    if platform == "current":
        platform = _current_platform()
    if platform.startswith(("manylinux", "musllinux", "linux")):
        if "aarch64" in platform or "arm64" in platform:
            return "linux", "aarch64"
        return "linux", "x86_64"
    if platform.startswith("macosx") or platform.startswith("macos-"):
        machine = "arm64" if "arm64" in platform else "x86_64"
        return "darwin", machine
    if platform.startswith("win"):
        if "arm64" in platform:
            return "windows", "ARM64"
        if "amd64" in platform or platform == "win_amd64":
            return "windows", "AMD64"
        return "windows", "x86"
    return None, platform_module.machine()


def os_family(platform: str) -> str | None:
    """Return linux, darwin, or windows for a target alias or a wheel platform tag.

    ``any`` is returned for the universal wheel tag. Unknown values are None.
    """
    if platform == "current":
        platform = _current_platform()
    if platform == "any":
        return "any"
    if platform.startswith(("manylinux", "musllinux", "linux")):
        return "linux"
    if platform.startswith(("macosx", "macos-", "darwin")):
        return "darwin"
    if platform.startswith(("win", "cygwin")):
        return "windows"
    return None


def os_family_label(family: str) -> str:
    """User-facing OS name for a family returned by ``os_family``."""
    return {"linux": "Linux", "darwin": "macOS", "windows": "Windows"}.get(family, family)


def wheel_os_families(filename: str) -> set[str] | None:
    """OS families a wheel can install on, or None if the filename cannot be classified."""
    try:
        _, _, _, wheel_tags = parse_wheel_filename(filename)
    except (InvalidWheelFilename, ValueError):
        return None
    families: set[str] = set()
    for tag in wheel_tags:
        family = os_family(tag.platform)
        if family is None:
            return None
        families.add(family)
    return families


def other_os_only(filenames: list[str], target: Target) -> str | None:
    """If every wheel is for another OS, return a label such as ``Windows``.

    Returns None when any file might install on the target: no files, an unreadable
    filename, a universal wheel, or a wheel for the target's OS (even if the Python
    tag does not match). An sdist is not a wheel and must be excluded by the caller.
    """
    if not filenames:
        return None
    target_family = os_family(target.platform)
    if target_family is None or target_family == "any":
        return None
    seen: set[str] = set()
    for filename in filenames:
        families = wheel_os_families(filename)
        if families is None:
            return None
        if "any" in families or target_family in families:
            return None
        seen.update(families)
    if not seen:
        return None
    if len(seen) == 1:
        return os_family_label(next(iter(seen)))
    return "other"


@dataclass(frozen=True)
class Target:
    """A Python version and platform to check compatibility against."""

    python: tuple[int, int]
    platform: str
    python_full: str
    free_threaded: bool = False

    @classmethod
    def current(cls) -> Target:
        python, python_full = _current_python()
        return cls(
            python=python,
            platform="current",
            python_full=python_full,
            free_threaded=_current_free_threaded(),
        )

    @classmethod
    def parse(cls, python: str | None = None, platform: str | None = None) -> Target:
        if python is None and platform is None:
            return cls.current()
        if python is None:
            parsed_python, python_full = _current_python()
            free_threaded = _current_free_threaded()
        else:
            parsed_python, python_full, free_threaded = _parse_python(python)
        parsed_platform = "current" if platform is None else _parse_platform(platform)
        return cls(
            python=parsed_python,
            platform=parsed_platform,
            python_full=python_full,
            free_threaded=free_threaded,
        )

    @property
    def version_label(self) -> str:
        """The Python version as written for tools, e.g. "3.14" or "3.14t"."""
        return f"{self.python[0]}.{self.python[1]}{'t' if self.free_threaded else ''}"

    @property
    def abi(self) -> str:
        """The version-specific CPython ABI tag, e.g. "cp314" or "cp314t"."""
        return f"cp{self.python[0]}{self.python[1]}{'t' if self.free_threaded else ''}"

    def tags(self) -> frozenset[Tag]:
        python_version = self.python
        current_python, current_full = _current_python()
        fully_current = (
            self.platform == "current"
            and python_version == current_python
            and self.python_full == current_full
            and self.free_threaded == _current_free_threaded()
        )
        if fully_current:
            return frozenset(packaging.tags.sys_tags())
        if self.platform == "current":
            platforms = list(packaging.tags.platform_tags())
        else:
            platforms = _platform_tags(self.platform)
        interpreter = f"cp{python_version[0]}{python_version[1]}"
        # Name the ABI explicitly: the free-threaded build has its own ABI (cp314t), and
        # abi3 wheels don't load there (abi3t, from Python 3.15, does).
        generated = set(
            packaging.tags.cpython_tags(
                python_version=python_version, abis=[self.abi], platforms=platforms
            )
        )
        generated.update(
            packaging.tags.compatible_tags(
                python_version=python_version,
                interpreter=interpreter,
                platforms=platforms,
            )
        )
        return frozenset(generated)

    def marker_env(self) -> dict[str, str]:
        python_version = f"{self.python[0]}.{self.python[1]}"
        if self.platform == "current":
            env = {
                str(key): str(value)
                for key, value in packaging.markers.default_environment().items()
            }
            env["python_version"] = python_version
            env["python_full_version"] = self.python_full
            env["implementation_version"] = self.python_full
            return env
        family, machine = _family_machine(self.platform)
        if family is None:
            env = {
                str(key): str(value)
                for key, value in packaging.markers.default_environment().items()
            }
            env["python_version"] = python_version
            env["python_full_version"] = self.python_full
            env["implementation_version"] = self.python_full
            return env
        if family == "linux":
            sys_platform, system, os_name = "linux", "Linux", "posix"
        elif family == "darwin":
            sys_platform, system, os_name = "darwin", "Darwin", "posix"
        else:
            sys_platform, system, os_name = "win32", "Windows", "nt"
        return {
            "python_version": python_version,
            "python_full_version": self.python_full,
            "implementation_name": "cpython",
            "platform_python_implementation": "CPython",
            "implementation_version": self.python_full,
            "sys_platform": sys_platform,
            "platform_system": system,
            "os_name": os_name,
            "platform_machine": machine,
            "platform_release": "",
            "platform_version": "",
        }

    def describe(self) -> str:
        platform = _current_platform() if self.platform == "current" else self.platform
        if self.free_threaded:
            return f"CPython {self.version_label} (free-threaded) on {platform}"
        return f"CPython {self.version_label} on {platform}"


def wheel_is_compatible(filename: str, tags: frozenset[Tag]) -> bool:
    """Return whether a wheel filename is compatible with the given tags."""
    try:
        _, _, _, wheel_tags = parse_wheel_filename(filename)
    except (InvalidWheelFilename, ValueError):
        return False
    return bool(set(wheel_tags) & tags)
