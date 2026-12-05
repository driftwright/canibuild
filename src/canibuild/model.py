"""Core data types shared by the lockfile readers, the PyPI client and the rules."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from pathlib import Path

from packaging.utils import canonicalize_name


class Severity(str, enum.Enum):
    """How sure we are that a dependency will fail to build.

    ``ERROR``: the build will fail with the current toolchain.
    ``WARNING``: the build is likely to fail, or depends on something we cannot see.
    ``INFO``: the dependency builds from source, with no known problem.
    """

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        return {"error": 2, "warning": 1, "info": 0}[self.value]


@dataclass(frozen=True)
class Artifact:
    """One downloadable file for a pinned release (a wheel or an sdist)."""

    filename: str
    url: str | None = None


@dataclass(frozen=True)
class DirectSource:
    """A git, path or URL dependency that installers fetch directly."""

    kind: str  # "git", "path" or "url"
    location: str  # git URL without "git+" / rev / fragment; path as written; URL
    revision: str | None = None  # commit (preferred) or the requested ref, for git
    subdirectory: str | None = None

    def requirement(self, name: str, base: Path | None = None) -> str:
        """Return the PEP 508 direct reference an installer needs."""

        if self.kind == "git":
            url = f"git+{self.location}"
            if self.revision:
                url += f"@{self.revision}"
            if self.subdirectory:
                url += f"#subdirectory={self.subdirectory}"
            return f"{name} @ {url}"
        if self.kind == "path":
            path = Path(self.location)
            if not path.is_absolute() and base is not None:
                path = base / path
            return f"{name} @ {path.resolve().as_uri()}"
        suffix = f"#subdirectory={self.subdirectory}" if self.subdirectory else ""
        return f"{name} @ {self.location}{suffix}"

    def describe(self) -> str:
        """Return a short human-readable description."""

        if self.kind == "git":
            if self.revision:
                return f"git {self.location} at {self.revision[:12]}"
            return f"git {self.location}"
        return f"{self.kind} {self.location}"


@dataclass(frozen=True)
class BuildPolicy:
    """Settings that force packages to build from source, or forbid building them.

    A package named explicitly in ``no_binary`` wins over ``no_build_all``, and one
    named explicitly in ``no_build`` wins over ``no_binary_all``. A package named in
    both explicit sets is both forced to source and forbidden to build.
    """

    no_binary_all: bool = False
    no_binary: frozenset[str] = frozenset()
    no_build_all: bool = False
    no_build: frozenset[str] = frozenset()
    origins: tuple[str, ...] = ()

    @staticmethod
    def _canonical(name: str) -> str:
        return str(canonicalize_name(name))

    def forbids_wheels(self, name: str) -> bool:
        """Return whether wheels are disabled for a package."""
        key = self._canonical(name)
        if key in self.no_binary:
            return True
        if self.no_binary_all:
            return key not in self.no_build
        return False

    def forbids_builds(self, name: str) -> bool:
        """Return whether building from source is forbidden for a package."""
        key = self._canonical(name)
        if key in self.no_build:
            return True
        if self.no_build_all:
            return key not in self.no_binary
        return False

    def merge(self, other: BuildPolicy) -> BuildPolicy:
        """Combine two policies, keeping every restriction from both."""
        origins = list(self.origins)
        for origin in other.origins:
            if origin not in origins:
                origins.append(origin)
        return BuildPolicy(
            no_binary_all=self.no_binary_all or other.no_binary_all,
            no_binary=self.no_binary | other.no_binary,
            no_build_all=self.no_build_all or other.no_build_all,
            no_build=self.no_build | other.no_build,
            origins=tuple(origins),
        )

    def describe(self) -> str | None:
        """Return a short human-readable summary, or None when nothing is set."""
        parts: list[str] = []
        if self.no_binary_all:
            parts.append("no-binary: :all:")
        elif self.no_binary:
            parts.append("no-binary: " + ", ".join(sorted(self.no_binary)))
        if self.no_build_all:
            parts.append("no-build: :all:")
        elif self.no_build:
            parts.append("no-build: " + ", ".join(sorted(self.no_build)))
        if not parts:
            return None
        text = "; ".join(parts)
        if self.origins:
            text += f" (from {', '.join(self.origins)})"
        return text


@dataclass(frozen=True)
class Pin:
    """One pinned dependency read from a lockfile.

    ``wheels`` and ``sdist`` are ``None`` when the lockfile does not list artifacts
    (requirements.txt); the checker then asks the index. An empty tuple means the
    lockfile lists artifacts and there are no wheels.
    ``source`` is ``"registry"`` for index packages; anything else (``"git"``,
    ``"path"``, ``"url"``, ``"editable"``, ``"virtual"``) is reported but not checked
    unless ``direct`` describes how to fetch it.
    """

    name: str
    version: str | None
    source: str = "registry"
    specifier: str | None = None  # for unpinned requirements, e.g. ">=2,<3"
    wheels: tuple[Artifact, ...] | None = None
    sdist: Artifact | None = None
    marker: str | None = None
    lockfile: str = ""
    line: int | None = None
    direct: DirectSource | None = None

    @property
    def key(self) -> str:
        """Normalized project name (PEP 503)."""
        from packaging.utils import canonicalize_name

        return str(canonicalize_name(self.name))


@dataclass(frozen=True)
class Fix:
    """A concrete way to make a finding go away, for one tool."""

    tool: str  # "pip", "uv", "uv pip", "poetry" or "any"
    summary: str
    snippet: str


@dataclass(frozen=True)
class Verification:
    """The outcome of really building a flagged sdist.

    ``status`` is "confirmed" (the build failed the way the finding says), "fails-differently"
    (it failed, for another reason), "refuted" (it built), "timeout" or "skipped". For a
    finding that only predicts a source build (``no-wheel-for-python``) it is "builds" or
    "fails", with the first error as the detail.
    ``fix_builds`` is whether the build succeeds with the fix described by ``fix``, such as
    "setuptools<82 in the build" (None when no fix was tried); ``fix_detail`` is the error
    line when it still fails. ``hint`` names the system package to install when the
    compiler reported a well-known header missing.
    """

    status: str
    detail: str = ""
    fix_builds: bool | None = None
    fix: str | None = None
    fix_detail: str = ""
    hint: str = ""


@dataclass(frozen=True)
class Finding:
    """Something that will (or may) go wrong when installing one pin."""

    package: str
    version: str | None
    severity: Severity
    rule: str  # stable id, e.g. "pkg-resources", "no-wheel", "missing-build-requires"
    message: str
    fixes: tuple[Fix, ...] = ()
    evidence: tuple[str, ...] = ()  # e.g. "setup.py:3: import pkg_resources"
    build_constraint: str | None = None  # e.g. "setuptools<82": pinning this in the build fixes it
    missing_requirement: str | None = None  # e.g. "numpy": adding this to the build fixes it
    verification: Verification | None = None
    source: str | None = None  # installer requirement for a direct source
    via: str | None = None  # e.g. "xmlmerge==1.1.4" when this pin was declared by that package


@dataclass
class Report:
    """The result of checking one lockfile for one target."""

    lockfile: str
    target: str
    checked: int = 0
    builds_from_source: int = 0
    skipped: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    policy: str | None = None

    @property
    def worst(self) -> Severity | None:
        if not self.findings:
            return None
        return max((f.severity for f in self.findings), key=lambda s: s.rank)
