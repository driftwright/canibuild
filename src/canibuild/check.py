"""Check one lockfile against one target using PyPI metadata and build rules."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import InvalidWheelFilename, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from . import declared, lockfiles, rules
from .fixes import fixes_for
from .model import Artifact, BuildPolicy, Finding, Pin, Report, Severity
from .pypi import FetchError, FileInfo, Index
from .sdist import SdistError, inspect_sdist
from .sources import SourceError, Sources
from .target import Target, _current_platform, other_os_only, wheel_is_compatible

DEFAULT_TOOLS: dict[str, tuple[str, ...]] = {
    "uv.lock": ("uv",),
    "poetry.lock": ("poetry",),
    "pylock": ("pip", "uv pip"),
    "requirements": ("pip", "uv pip"),
}


def _admits(info: FileInfo, target: Target) -> bool:
    if not info.requires_python:
        return True
    try:
        return SpecifierSet(info.requires_python).contains(target.python_full, prereleases=True)
    except InvalidSpecifier:
        return True


def _release_admits(files: Sequence[FileInfo], target: Target) -> bool:
    return any(_admits(item, target) for item in files)


def _satisfies(specifier: str | None, version: Version) -> bool:
    if specifier is None:
        return True
    try:
        return SpecifierSet(specifier).contains(version, prereleases=True)
    except InvalidSpecifier:
        return True


def _latest(index: Index, pin: Pin, target: Target) -> Version | None:
    for version in index.versions(pin.name):
        if not _satisfies(pin.specifier, version):
            continue
        files = index.release_files(pin.name, str(version))
        if _release_admits(files, target):
            return version
    return None


def _upgrade(
    index: Index,
    pin: Pin,
    target: Target,
    sdist_is_clean: Callable[[str, FileInfo], bool] | None = None,
) -> tuple[str, str] | None:
    """Return the oldest newer release that installs cleanly, and why.

    The reason is "wheel" when that release has a wheel for the target, or "sdist" when
    it would still build from source but its sdist shows none of the known problems.
    """
    if pin.version is None:
        return None
    try:
        pinned = Version(pin.version)
    except InvalidVersion:
        return None
    tags = target.tags()
    newer = sorted(version for version in index.versions(pin.name) if version > pinned)
    sdist_checks = 0
    for version in newer[:60]:
        try:
            files = index.release_files(pin.name, str(version))
        except (FetchError, OSError, ValueError):
            continue
        usable = [item for item in files if not item.yanked]
        if any(
            item.packagetype == "bdist_wheel" and wheel_is_compatible(item.filename, tags)
            for item in usable
        ):
            return str(version), "wheel"
        sdists = [item for item in usable if item.packagetype == "sdist"]
        if sdist_is_clean is not None and sdists and sdist_checks < 5:
            sdist_checks += 1
            if sdist_is_clean(str(version), sdists[0]):
                return str(version), "sdist"
    return None


class _SharedVersions:
    def __init__(self, index: Index, target: Target) -> None:
        self._index = index
        self._target = target
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[Version, ...]] = {}

    def get(self, name: str) -> tuple[Version, ...]:
        with self._lock:
            cached = self._cache.get(name)
            if cached is not None:
                return cached
        try:
            versions = tuple(
                version
                for version in self._index.versions(name)
                if _release_admits(self._index.release_files(name, str(version)), self._target)
            )
        except (FetchError, OSError, ValueError):
            versions = ()
        with self._lock:
            self._cache[name] = versions
            return versions


@dataclass(frozen=True)
class _PinResult:
    checked: int = 0
    builds: int = 0
    skipped: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    declared: tuple[str, ...] | None = None


def _with_fixes(
    findings: list[Finding],
    pin: Pin,
    *,
    upgrade_to: tuple[str, str] | None,
    tools: Sequence[str],
    note: str | None,
    notes: Sequence[str] = (),
    lockfile: str = "requirements.txt",
    source: str | None = None,
    via: str | None = None,
) -> list[Finding]:
    result: list[Finding] = []
    for finding in findings:
        if via is not None and finding.severity.rank <= Severity.INFO.rank:
            continue
        evidence = finding.evidence
        if note is not None:
            evidence = evidence + (note,)
        evidence = evidence + tuple(notes)
        attached = replace(
            finding,
            evidence=evidence,
            source=source if source is not None else finding.source,
            via=via if via is not None else finding.via,
        )
        if attached.severity.rank > Severity.INFO.rank:
            fixes = fixes_for(
                attached,
                upgrade_to=upgrade_to[0] if upgrade_to else None,
                upgrade_reason=upgrade_to[1] if upgrade_to else "wheel",
                tools=tools,
                lockfile=lockfile,
            )
            result.append(replace(attached, fixes=fixes))
        else:
            result.append(attached)
    return result


def _binary_abis(wheels: Sequence[str], target: Target) -> list[str]:
    """ABIs of the target platform's compiled wheels, e.g. ["cp313", "cp314"].

    These are wheels for other Python versions or the other build (regular or
    free-threaded): when a release has them but none for the target, installing on the
    target quietly switches to a source build.
    """
    platforms = {tag.platform for tag in target.tags()}
    abis: set[str] = set()
    for filename in wheels:
        try:
            _, _, _, wheel_tags = parse_wheel_filename(filename)
        except (InvalidWheelFilename, ValueError):
            continue
        for tag in wheel_tags:
            if tag.platform in platforms and tag.abi != "none":
                abis.add(tag.abi)
    return sorted(abis, key=_abi_order)


def _abi_order(abi: str) -> tuple[int, str]:
    digits = "".join(character for character in abi if character.isdigit())
    return (int(digits[1:] or 0) if digits else 0, abi)


def _missing_wheel_message(abis: Sequence[str], target: Target) -> str:
    return (
        f"has compiled wheels for {', '.join(abis)} but none for {target.describe()}; "
        "pip/uv will build it from the sdist"
    )


def _poetry_other_os_skip(
    pin: Pin,
    wheels: Sequence[str],
    target: Target,
    release_files: Callable[[], list[FileInfo]],
) -> str | None:
    """Skip a Poetry pin with no marker whose files are all for another OS.

    Poetry 1.0 locks sometimes omit markers for Windows-only packages such as
    pywin32. A uv.lock or requirements entry without a marker is left alone: the
    installer would still try to install it.
    """
    if pin.marker or not pin.lockfile:
        return None
    if lockfiles.detect_format(Path(pin.lockfile)) != "poetry.lock":
        return None
    if pin.sdist is not None:
        return None
    try:
        has_sdist = any(item.packagetype == "sdist" and not item.yanked for item in release_files())
    except (FetchError, OSError, ValueError):
        has_sdist = False
    if has_sdist:
        return None
    filenames = list(wheels)
    if not filenames:
        try:
            filenames = [
                item.filename
                for item in release_files()
                if item.packagetype == "bdist_wheel" and not item.yanked
            ]
        except (FetchError, OSError, ValueError):
            return None
    label = other_os_only(filenames, target)
    if label is None:
        return None
    platform = _current_platform() if target.platform == "current" else target.platform
    if label == "other":
        return f"{pin.name} {pin.version}: wheels are not for {platform}"
    return f"{pin.name} {pin.version}: {label}-only wheels, not installable on {platform}"


def _check_pin(
    pin: Pin,
    *,
    target: Target,
    index: Index,
    tools: Sequence[str],
    shared: _SharedVersions,
    policy: BuildPolicy,
    note: str | None = None,
    lockfile: str = "requirements.txt",
    via: str | None = None,
) -> _PinResult:
    tags = target.tags()
    release: list[FileInfo] | None = None

    def release_files() -> list[FileInfo]:
        nonlocal release
        if release is None:
            assert pin.version is not None
            release = index.release_files(pin.name, pin.version)
        return release

    forced_source = policy.forbids_wheels(pin.name)
    no_build = policy.forbids_builds(pin.name)
    if forced_source and no_build:
        finding = Finding(
            package=pin.name,
            version=pin.version,
            severity=Severity.ERROR,
            rule="no-installable-file",
            message=f"no-binary and no-build both apply to {pin.name}",
        )
        return _PinResult(
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=None,
                    tools=tools,
                    note=note,
                    lockfile=lockfile,
                    via=via,
                )
            )
        )

    if pin.wheels is None and not release_files():
        return _PinResult(skipped=(f"{pin.name} {pin.version}: not found on PyPI, not checked",))

    if pin.wheels is None:
        wheels = [
            item.filename
            for item in release_files()
            if item.packagetype == "bdist_wheel" and not item.yanked
        ]
    else:
        wheels = [artifact.filename for artifact in pin.wheels]

    if not forced_source:
        if any(wheel_is_compatible(filename, tags) for filename in wheels):
            files = None if pin.wheels is not None else release_files()
            return _PinResult(
                checked=1,
                declared=_declared_requirements(pin, index, target, files=files),
            )
        other_abis = _binary_abis(wheels, target)
    else:
        other_abis = []

    skip = _poetry_other_os_skip(pin, wheels, target, release_files)
    if skip is not None:
        return _PinResult(skipped=(skip,))

    notes: tuple[str, ...] = (f"no-binary applies to {pin.name}",) if forced_source else ()

    if no_build:
        finding = Finding(
            package=pin.name,
            version=pin.version,
            severity=Severity.ERROR,
            rule="no-build",
            message=(
                f"no wheel for {target.describe()}, and no-build forbids building "
                f"{pin.name} from source"
            ),
        )
        upgrade_to = _upgrade(index, pin, target)
        return _PinResult(
            checked=1,
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=upgrade_to,
                    tools=tools,
                    note=note,
                    notes=notes,
                    lockfile=lockfile,
                    via=via,
                )
            ),
        )

    if pin.sdist is not None:
        sdist: Artifact | None = pin.sdist
    else:
        sdists = [
            item for item in release_files() if item.packagetype == "sdist" and not item.yanked
        ]
        sdist = Artifact(filename=sdists[0].filename, url=sdists[0].url) if sdists else None

    if sdist is None:
        finding = Finding(
            package=pin.name,
            version=pin.version,
            severity=Severity.ERROR,
            rule="no-installable-file",
            message=f"no wheel for {target.describe()} and no sdist",
        )
        upgrade_to = _upgrade(index, pin, target)
        return _PinResult(
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=upgrade_to,
                    tools=tools,
                    note=note,
                    notes=notes,
                    lockfile=lockfile,
                    via=via,
                )
            )
        )

    def analyze(url: str, filename: str, version: str | None) -> list[Finding]:
        info = inspect_sdist(index.download(url, filename), filename)
        return rules.analyze(
            info,
            package=pin.name,
            version=version,
            python=target.python,
            setuptools_versions=shared.get("setuptools"),
            numpy_versions=shared.get("numpy"),
            tool_versions={
                tool: shared.get(tool) for tool in rules.BUILD_TOOLS_NEEDING_PKG_RESOURCES
            },
            free_threaded=target.free_threaded,
        )

    def sdist_is_clean(version: str, item: FileInfo) -> bool:
        try:
            later = analyze(item.url, item.filename, version)
        except (FetchError, OSError, SdistError, ValueError):
            return False
        return not any(finding.severity.rank > Severity.INFO.rank for finding in later)

    sdist_url = _url_for_artifact(sdist, pin, index, release)
    if sdist_url is None:
        raise SdistError(f"{sdist.filename}: no download URL")
    info = inspect_sdist(index.download(sdist_url, sdist.filename), sdist.filename)
    findings = rules.analyze(
        info,
        package=pin.name,
        version=pin.version,
        python=target.python,
        setuptools_versions=shared.get("setuptools"),
        numpy_versions=shared.get("numpy"),
        tool_versions={tool: shared.get(tool) for tool in rules.BUILD_TOOLS_NEEDING_PKG_RESOURCES},
        free_threaded=target.free_threaded,
    )
    declared_requirements = declared.from_sdist(info)
    problems = any(finding.severity.rank > Severity.INFO.rank for finding in findings)
    if other_abis and not problems:
        findings.append(
            Finding(
                package=pin.name,
                version=pin.version,
                severity=Severity.WARNING,
                rule="no-wheel-for-python",
                message=_missing_wheel_message(other_abis, target),
            )
        )
    elif other_abis:
        notes = notes + (f"compiled wheels exist only for {', '.join(other_abis)}",)
    elif not problems:
        findings.append(
            Finding(
                package=pin.name,
                version=pin.version,
                severity=Severity.INFO,
                rule="builds-from-source",
                message=(
                    "no-binary applies; pip/uv will build it from the sdist"
                    if forced_source
                    else f"no wheel for {target.describe()}; pip/uv will build it from the sdist"
                ),
            )
        )
    upgrade_to = None
    if problems:
        upgrade_to = _upgrade(index, pin, target, sdist_is_clean)
    elif other_abis:
        # The sdist is fine; only a release with a wheel for the target helps.
        upgrade_to = _upgrade(index, pin, target)
    return _PinResult(
        builds=1,
        findings=tuple(
            _with_fixes(
                findings,
                pin,
                upgrade_to=upgrade_to,
                tools=tools,
                note=note,
                notes=notes,
                lockfile=lockfile,
                via=via,
            )
        ),
        declared=declared_requirements,
    )


def _check_direct(
    pin: Pin,
    *,
    target: Target,
    sources: Sources,
    tools: Sequence[str],
    shared: _SharedVersions,
    policy: BuildPolicy,
    lockfile: str,
) -> _PinResult:
    direct = pin.direct
    assert direct is not None
    info, wheel = sources.info(pin)
    base = Path(pin.lockfile).parent if pin.lockfile else None
    source = direct.requirement(pin.name, base)
    forced_source = policy.forbids_wheels(pin.name)
    no_build = policy.forbids_builds(pin.name)

    if wheel is not None:
        if forced_source and no_build:
            finding = Finding(
                package=pin.name,
                version=pin.version,
                severity=Severity.ERROR,
                rule="no-installable-file",
                message=f"no-binary and no-build both apply to {pin.name}",
            )
        elif forced_source:
            finding = Finding(
                package=pin.name,
                version=pin.version,
                severity=Severity.ERROR,
                rule="no-installable-file",
                message="only a wheel is available, but no-binary applies",
            )
        elif wheel_is_compatible(wheel, target.tags()):
            return _PinResult(checked=1)
        else:
            finding = Finding(
                package=pin.name,
                version=pin.version,
                severity=Severity.ERROR,
                rule="no-installable-file",
                message=f"{wheel} does not match {target.describe()}",
            )
        return _PinResult(
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=None,
                    tools=tools,
                    note=None,
                    lockfile=lockfile,
                    source=source,
                )
            )
        )

    if forced_source and no_build:
        finding = Finding(
            package=pin.name,
            version=pin.version,
            severity=Severity.ERROR,
            rule="no-installable-file",
            message=f"no-binary and no-build both apply to {pin.name}",
        )
        return _PinResult(
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=None,
                    tools=tools,
                    note=None,
                    lockfile=lockfile,
                    source=source,
                )
            )
        )

    if no_build:
        finding = Finding(
            package=pin.name,
            version=pin.version,
            severity=Severity.ERROR,
            rule="no-build",
            message=(
                f"no wheel for {target.describe()}, and no-build forbids building "
                f"{pin.name} from source"
            ),
        )
        return _PinResult(
            checked=1,
            findings=tuple(
                _with_fixes(
                    [finding],
                    pin,
                    upgrade_to=None,
                    tools=tools,
                    note=None,
                    lockfile=lockfile,
                    source=source,
                )
            ),
        )

    assert info is not None
    declared_requirements = declared.from_sdist(info)
    version = pin.version or (info.commit[:12] if info.commit else None)
    findings = rules.analyze(
        info,
        package=pin.name,
        version=version,
        python=target.python,
        setuptools_versions=shared.get("setuptools"),
        numpy_versions=shared.get("numpy"),
        tool_versions={tool: shared.get(tool) for tool in rules.BUILD_TOOLS_NEEDING_PKG_RESOURCES},
        free_threaded=target.free_threaded,
    )
    if not any(finding.severity.rank > Severity.INFO.rank for finding in findings):
        findings.append(
            Finding(
                package=pin.name,
                version=version,
                severity=Severity.INFO,
                rule="builds-from-source",
                message=f"pip/uv will build it from {direct.describe()}",
            )
        )

    notes = [f"from {direct.describe()}"]
    if direct.kind == "git" and not direct.revision and info.commit:
        notes.append(f"no revision is pinned; checked the current {info.commit[:12]}")
    if (
        direct.kind == "git"
        and direct.revision
        and not re.fullmatch(r"[0-9a-fA-F]{40}", direct.revision)
        and info.commit
    ):
        notes.append(
            f"{direct.revision} is a branch or tag, not a commit; checked {info.commit[:12]}"
        )
    findings = [replace(finding, evidence=finding.evidence + tuple(notes)) for finding in findings]

    return _PinResult(
        builds=1,
        findings=tuple(
            _with_fixes(
                findings,
                pin,
                upgrade_to=None,
                tools=tools,
                note=None,
                lockfile=lockfile,
                source=source,
            )
        ),
        declared=declared_requirements,
    )


def _effective_pins(
    pins: Sequence[Pin], index: Index, target: Target
) -> tuple[list[tuple[Pin, str | None]], list[str], list[Finding]]:
    effective: list[tuple[Pin, str | None]] = []
    skipped: list[str] = []
    findings: list[Finding] = []
    seen: set[tuple[str, str | None, object]] = set()
    for pin in pins:
        key = (pin.key, pin.version, pin.direct)
        if key in seen:
            continue
        seen.add(key)
        if pin.direct is not None:
            effective.append((pin, None))
            continue
        if pin.source in {"editable", "virtual"}:
            continue  # the project itself
        if pin.source != "registry":
            skipped.append(f"{pin.name}: {pin.source} source, not checked")
            continue
        if pin.version is not None and "+" in pin.version:
            skipped.append(
                f"{pin.name} {pin.version}: local version from another index, not checked"
            )
            continue
        if pin.version is not None:
            effective.append((pin, None))
            continue
        try:
            version = _latest(index, pin, target)
        except (FetchError, OSError, ValueError) as exc:
            findings.append(
                Finding(
                    package=pin.name,
                    version=None,
                    severity=Severity.WARNING,
                    rule="not-checked",
                    message=str(exc),
                )
            )
            continue
        if version is None:
            skipped.append(f"{pin.name}: no version satisfies the specifier")
            continue
        effective.append(
            (
                replace(
                    pin,
                    version=str(version),
                    specifier=None,
                    wheels=None,
                    sdist=None,
                ),
                f"{pin.name} is not pinned; checked the newest matching release, {version}",
            )
        )
    return effective, skipped, findings


def _url_for_artifact(
    artifact: Artifact,
    pin: Pin,
    index: Index,
    files: Sequence[FileInfo] | None = None,
) -> str | None:
    """Return a download URL for *artifact*, looking up the index when the lock has none.

    poetry.lock and some other formats list filenames and hashes but not URLs.
    The locked filename is used even if the index marks that file yanked.
    """

    if artifact.url:
        return artifact.url
    if pin.version is None:
        return None
    if files is None:
        files = index.release_files(pin.name, pin.version)
    key = artifact.filename.lower()
    for item in files:
        if item.url and item.filename.lower() == key:
            return item.url
    return None


def _compatible_wheel(
    pin: Pin,
    index: Index,
    target: Target,
    files: Sequence[FileInfo] | None = None,
) -> tuple[str, str] | None:
    """Return the filename and URL of a wheel that matches *target*, if any."""

    tags = target.tags()
    if pin.wheels is not None:
        for artifact in pin.wheels:
            if not wheel_is_compatible(artifact.filename, tags):
                continue
            url = _url_for_artifact(artifact, pin, index, files)
            if url:
                return artifact.filename, url
        return None
    if pin.version is None:
        return None
    if files is None:
        files = index.release_files(pin.name, pin.version)
    for item in files:
        if (
            item.packagetype == "bdist_wheel"
            and not item.yanked
            and item.url
            and wheel_is_compatible(item.filename, tags)
        ):
            return item.filename, item.url
    return None


def _sdist_artifact(
    pin: Pin,
    index: Index,
    files: Sequence[FileInfo] | None = None,
) -> tuple[str, str] | None:
    """Return the filename and URL of the release's sdist, if any."""

    if pin.sdist is not None:
        url = _url_for_artifact(pin.sdist, pin, index, files)
        if url:
            return pin.sdist.filename, url
        return None
    if pin.version is None:
        return None
    if files is None:
        files = index.release_files(pin.name, pin.version)
    for item in files:
        if item.packagetype == "sdist" and not item.yanked and item.url:
            return item.filename, item.url
    return None


def _declared_from_artifacts(
    pin: Pin,
    index: Index,
    target: Target,
    files: Sequence[FileInfo] | None = None,
) -> tuple[str, ...]:
    """Read declared requirements from the chosen wheel, then the sdist."""

    wheel = _compatible_wheel(pin, index, target, files)
    if wheel is not None:
        filename, url = wheel
        try:
            requires = declared.from_wheel(index.download(url, filename))
        except (FetchError, OSError, ValueError):
            requires = None
        if requires is not None:
            return requires
    sdist = _sdist_artifact(pin, index, files)
    if sdist is None:
        return ()
    filename, url = sdist
    try:
        info = inspect_sdist(index.download(url, filename), filename)
    except (FetchError, OSError, SdistError, ValueError):
        return ()
    return declared.from_sdist(info)


def _declared_requirements(
    pin: Pin,
    index: Index,
    target: Target,
    files: Sequence[FileInfo] | None = None,
) -> tuple[str, ...]:
    """Return declared requirements: index, then the chosen artifact."""

    if pin.version is None:
        return ()
    try:
        requires = index.release_requires(pin.name, pin.version)
    except (FetchError, OSError, ValueError):
        requires = None
    if requires is not None:
        return requires
    return _declared_from_artifacts(pin, index, target, files)


def _via_label(pin: Pin) -> str:
    if pin.version:
        return f"{pin.name}=={pin.version}"
    if pin.direct is not None:
        return f"{pin.name} ({pin.direct.describe()})"
    return pin.name


def _requirements_for(pin: Pin, result: _PinResult, index: Index) -> tuple[str, ...]:
    if result.declared:
        return result.declared
    if pin.version is None or pin.direct is not None:
        return ()
    try:
        requires = index.release_requires(pin.name, pin.version)
    except (FetchError, OSError, ValueError):
        return ()
    return requires or ()


def _follow_pins(
    effective: Sequence[tuple[Pin, str | None]],
    results: Sequence[_PinResult],
    *,
    index: Index,
    target: Target,
    lockfile: str,
) -> list[tuple[Pin, str | None, str]]:
    """Return exact pins declared by packages in the input, one level, not already listed."""

    listed = {pin.key for pin, _ in effective}
    follow: list[tuple[Pin, str | None, str]] = []
    seen: set[tuple[str, str]] = set()
    marker_env = target.marker_env()
    for (pin, _), result in zip(effective, results, strict=True):
        via = _via_label(pin)
        for requirement in _requirements_for(pin, result, index):
            exact = declared.exact_pin(requirement, marker_env)
            if exact is None or exact.key in listed:
                continue
            identity = (exact.key, exact.version)
            if identity in seen:
                continue
            seen.add(identity)
            follow.append(
                (
                    Pin(
                        name=exact.name,
                        version=exact.version,
                        lockfile=pin.lockfile or lockfile,
                    ),
                    f"pinned by {via} as {exact.requirement}",
                    via,
                )
            )
    return follow


def _with_via(result: _PinResult, via: str) -> _PinResult:
    findings = tuple(
        replace(finding, via=via)
        for finding in result.findings
        if finding.severity.rank > Severity.INFO.rank
    )
    if not findings:
        return _PinResult()
    return replace(result, findings=findings, declared=())


def check(
    path: Path,
    target: Target,
    index: Index,
    *,
    tools: Sequence[str] | None = None,
    jobs: int = 8,
    sources: Sources | None = None,
    policy: BuildPolicy | None = None,
) -> Report:
    """Check every registry pin in a lockfile for the given target."""

    if policy is None:
        policy = BuildPolicy()
    pins = lockfiles.load(path, target.marker_env())
    if tools is None:
        tools = DEFAULT_TOOLS.get(lockfiles.detect_format(path), ("pip", "uv pip"))
    shared = _SharedVersions(index, target)
    effective, skipped, findings = _effective_pins(pins, index, target)
    source_reader = sources
    if source_reader is None:
        source_reader = Sources(index, index.cache_dir, base=Path(path).resolve().parent)

    def run(item: tuple[Pin, str | None], via: str | None = None) -> _PinResult:
        pin, note = item
        try:
            if pin.direct is not None:
                return _check_direct(
                    pin,
                    target=target,
                    sources=source_reader,
                    tools=tools,
                    shared=shared,
                    policy=policy,
                    lockfile=Path(path).name,
                )
            return _check_pin(
                pin,
                target=target,
                index=index,
                tools=tools,
                shared=shared,
                policy=policy,
                note=note,
                lockfile=Path(path).name,
                via=via,
            )
        except (FetchError, OSError, SdistError, SourceError, ValueError) as exc:
            return _PinResult(
                findings=(
                    Finding(
                        package=pin.name,
                        version=pin.version,
                        severity=Severity.WARNING,
                        rule="not-checked",
                        message=str(exc),
                    ),
                )
            )

    results: list[_PinResult] = []
    if effective:
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            results = list(pool.map(run, effective))

    follow = _follow_pins(
        effective,
        results,
        index=index,
        target=target,
        lockfile=str(path),
    )
    if follow:

        def run_follow(item: tuple[Pin, str | None, str]) -> _PinResult:
            pin, note, via = item
            return _with_via(run((pin, note), via=via), via)

        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            results.extend(pool.map(run_follow, follow))

    report = Report(
        lockfile=str(path),
        target=target.describe(),
        skipped=list(skipped),
        findings=list(findings),
        policy=policy.describe(),
    )
    for result in results:
        report.checked += result.checked
        report.builds_from_source += result.builds
        report.skipped.extend(result.skipped)
        report.findings.extend(result.findings)
    report.findings.sort(key=lambda finding: (-finding.severity.rank, finding.package.lower()))
    return report
