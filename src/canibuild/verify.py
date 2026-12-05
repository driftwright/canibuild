"""Verify findings by really building the flagged source distributions."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from .headers import header_hint
from .model import Finding, Report, Severity, Verification
from .target import Target, _current_platform
from .wheels import Reference, extension_modules

_UV_ENV = {"UV_NO_CONFIG": "1"}
_EXEMPT_RULES = {"no-installable-file", "no-build", "not-checked"}
# These findings predict a source build, not a failure: --verify reports whether that
# build works on the target ("builds") or the first error it hits ("fails").
_BUILD_ONLY_RULES = {"no-wheel-for-python"}
# Lines a build prints when it gives up on an optional C extension and installs the
# pure-Python code instead (PyYAML: "Error compiling module, falling back to pure Python").
_FALLBACK_MARKERS = re.compile(
    r"falling back to (?:the )?pure[- ]python|speedups are not enabled|"
    r"could not compile the c extension|c extension could not be compiled|"
    r"failed to build the c extension|building without (?:the )?c extension|"
    r"without c extensions?\b|pure[- ]python (?:fallback|version|implementation) (?:will|is) "
    r"(?:be )?used",
    re.IGNORECASE,
)
# Results whose build log may name a missing system header worth a hint.
_UNSUCCESSFUL = {"confirmed", "fails-differently", "fails", "builds-without-extension"}
# uv's own summary lines, which come before the backend's output.
# "Failed to download and build" is uv; "Failed to download any of the
# following" is a backend error (matplotlib's missing qhull tarball).
_UV_WRAPPER = re.compile(
    r"^\s*(?:error: Failed to (?:download and )?build\b|cause:|hint:|help:|×|╰─▶)"
)
_SETUPTOOLS_COMMAND_ERROR = re.compile(r"^\s*error: [Cc]ommand\b")
# The command line that ran, not the reason it failed (maturin, setuptools, cc).
_COMMAND_EXIT = re.compile(
    r"(?:Error|error): command .+?(?:returned non-zero exit status|failed with exit code)",
    re.IGNORECASE,
)
_UV_FAILED_BUILD = re.compile(r"error: Failed to (?:download and )?build\b")
_CAUSE_LINE = re.compile(r"^\s*cause:\s+(.*)$", re.IGNORECASE)
_GENERIC_CAUSE = re.compile(
    r"^(?:The build backend returned an error|"
    r"Call to `.+` failed \(exit status: \d+\))$"
)
_STDOUT_HDR = re.compile(r"^\s*\[stdout\]\s*$")
_STDERR_HDR = re.compile(r"^\s*\[stderr\]\s*$")
_CAUSED_BY = re.compile(r"^\s*Caused by:\s+(.*)$")
_CYTHON_COMPILE = re.compile(r"Error compiling Cython file:")
_CYTHON_DIAG = re.compile(r"^(\S+\.(?:py|pyx|pxd):\d+:\d+:\s+.+)$")
# uv's short-lived sdist unpack path, which otherwise fills the 200-character detail.
_UV_SDIST_DIR = re.compile(r"/tmp/\.tmp[A-Za-z0-9_-]+/sdists-v\d+/pypi/[^/]+/[^/]+/[^/]+/src/")
_UV_TMP = re.compile(r"/tmp/\.tmp[A-Za-z0-9_-]+/")
_EXPECTED_TEXT = {
    "pkg-resources": ("No module named 'pkg_resources'",),
    "build-tool-needs-pkg-resources": ("No module named 'pkg_resources'",),
    "setuptools-easy-install": ("setuptools.command.easy_install", "setuptools.package_index"),
    "setuptools-test-command": ("setuptools.command.test",),
    "setuptools-dep-util": ("setuptools.dep_util",),
    "setuptools-use-2to3": ("use_2to3",),
    "numpy-distutils": ("numpy.distutils",),
    "distutils": ("No module named 'distutils'",),
    "free-threading-limited-api": (
        "limited API is not currently supported",
        "incompatible with `Py_GIL_DISABLED`",
        "is not compatible with the current Python",
    ),
}


@dataclass(frozen=True)
class RunResult:
    returncode: int | None
    output: str


Runner = Callable[[list[str], float, dict[str, str]], RunResult]


def _text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode(errors="replace")
    return value


def subprocess_runner(argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
    """Run a command and capture its output, reporting timeouts without raising."""

    full_env = {**os.environ, **env}
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=full_env,
        )
    except subprocess.TimeoutExpired as exc:
        output = _text(exc.stdout) + _text(exc.stderr)
        return RunResult(None, output)
    return RunResult(completed.returncode, completed.stdout + completed.stderr)


def _candidate(finding: Finding) -> bool:
    return finding.severity in {Severity.ERROR, Severity.WARNING} and (
        finding.rule not in _EXEMPT_RULES
    )


def _expected_texts(finding: Finding) -> tuple[str, ...] | None:
    expected = _EXPECTED_TEXT.get(finding.rule)
    if expected is not None:
        return expected
    if finding.rule == "missing-build-requires":
        match = re.search(r"setup\.py imports ([\w.]+)", finding.message)
        if match is not None:
            top = match.group(1).split(".")[0]
            return (f"No module named '{top}'",)
    if finding.rule == "c-api-removed":
        # "uses PyArena" / "calls PyImport_..." / "also uses" / "also calls"
        found = tuple(re.findall(r"(?:also )?(?:calls|uses) (\w+)", finding.message))
        if found:
            return found
    return None


def _last_line(output: str) -> str:
    for line in reversed(output.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _shorten_build_paths(text: str) -> str:
    """Drop uv's temporary sdist directories so the reason fits in the detail."""
    text = _UV_SDIST_DIR.sub("", text)
    return _UV_TMP.sub("/tmp/.../", text)


def _clip(text: str) -> str:
    return _shorten_build_paths(text).strip()[:200]


def _is_wrapper(line: str) -> bool:
    return bool(
        _UV_WRAPPER.match(line)
        or _SETUPTOOLS_COMMAND_ERROR.match(line)
        or _COMMAND_EXIT.search(line)
    )


def _error_line(output: str) -> str:
    lines = _backend_lines(output)
    for line in reversed(lines):
        if not line.strip() or _is_wrapper(line):
            continue
        if re.search(r"(Error|error):", line) or _CAUSED_BY.match(line):
            caused = _CAUSED_BY.match(line)
            text = caused.group(1) if caused else line.strip()
            return _clip(text)
    return _clip(_last_line(output))


def _backend_lines(output: str) -> list[str]:
    """Output lines with uv's verbose "DEBUG " prefix removed."""
    return [re.sub(r"^\s*DEBUG(?:\s+|$)", "", line) for line in output.splitlines()]


def _cause_sentence(lines: list[str], start: int) -> tuple[str, int]:
    """A prose line under a uv ``cause:`` entry, such as a TOML parse reason."""
    sentence = ""
    index = start
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue
        # uv's cause explanations are indented; a flush-left line ends the block.
        if lines[index][:1] not in {" ", "\t"}:
            break
        if (
            _CAUSE_LINE.match(lines[index])
            or _STDOUT_HDR.match(stripped)
            or _STDERR_HDR.match(stripped)
            or stripped.startswith("hint:")
            or _UV_FAILED_BUILD.search(stripped)
        ):
            break
        if re.search(r"[A-Za-z]{4,}", stripped) and not re.fullmatch(
            r"[|`^~\-\s\d\[\]]+", stripped
        ):
            sentence = stripped
        index += 1
    return sentence, index


def _uv_failure_detail(lines: list[str], start: int) -> str | None:
    """The specific reason after uv's 'Failed to build' or 'Failed to download and build'."""
    causes: list[str] = []
    stdio: list[str] = []
    section: str | None = None
    index = start + 1
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped:
            index += 1
            continue
        if stripped.startswith("hint:") or (
            _UV_FAILED_BUILD.search(stripped) and index > start + 1
        ):
            break
        cause = _CAUSE_LINE.match(raw)
        if cause is not None and section is None:
            text = cause.group(1).strip()
            extra, index = _cause_sentence(lines, index + 1)
            causes.append(f"{text}: {extra}" if extra else text)
            continue
        if _STDOUT_HDR.match(stripped):
            section = "out"
            index += 1
            continue
        if _STDERR_HDR.match(stripped):
            section = "err"
            index += 1
            continue
        if section is not None:
            stdio.append(stripped)
        index += 1
    first: str | None = None
    first_error: str | None = None
    for line in stdio:
        if _is_wrapper(line) or "maturin failed" in line:
            continue
        caused = _CAUSED_BY.match(line)
        if caused:
            return _clip(caused.group(1))
        if not line:
            continue
        if first is None:
            first = line
        # Prefer a later "error:" line over a leading help footer such as
        # matplotlib's "Edit mplsetup.cfg to change the build options".
        if first_error is None and re.search(
            r"\b(?:error|Error|ERROR)\b:|^\s*[\w.]*(?:Error|Exception)\b", line
        ):
            first_error = line
    chosen = first_error or first
    if chosen:
        return _clip(chosen)
    for reason in reversed(causes):
        head = reason.split(":", 1)[0]
        if not _GENERIC_CAUSE.match(reason) and not _GENERIC_CAUSE.match(head):
            return _clip(reason)
    return None


def _follow_up_error(lines: list[str], start: int) -> str | None:
    """A later 'error:' or 'Caused by:' under a Cargo or maturin failure."""
    for rest in lines[start + 1 : start + 60]:
        if _is_wrapper(rest) or "failed to run custom build command" in rest:
            continue
        caused = _CAUSED_BY.match(rest)
        if caused:
            return _clip(caused.group(1))
        found = re.match(r"\s*error: (.+)", rest)
        if found:
            return found.group(1).strip()
    return None


def _first_error_line(output: str) -> str:
    """The first error the build printed, such as the compiler's, not uv's summary."""
    lines = _backend_lines(output)
    for index, line in enumerate(lines):
        if _UV_FAILED_BUILD.search(line):
            detail = _uv_failure_detail(lines, index)
            if detail:
                return detail
            continue
        if _is_wrapper(line):
            continue
        if "maturin failed" in line:
            follow = _follow_up_error(lines, index)
            if follow:
                return follow
            continue
        if re.search(r"\b(?:error|Error|ERROR)\b:|^\s*[\w.]*(?:Error|Exception)\b", line):
            text = line.strip()
            if "failed to run custom build command for" in text:
                # Cargo prints the build script's own error further down, under
                # "--- stderr", e.g. PyO3 rejecting a Python newer than it supports.
                follow = _follow_up_error(lines, index)
                if follow:
                    text = f"{text}: {follow}"
            elif text.endswith(":"):
                # "RequiredDependencyException:" with the message on the next lines.
                following = [rest.strip() for rest in lines[index + 1 : index + 6] if rest.strip()]
                if following:
                    text = f"{text} {following[0]}"
            return _clip(text)
    return _error_line(output)


def _installed_modules(venv: Path, package: str) -> frozenset[str] | None:
    """Extension modules the installed distribution has, or None if it wasn't found.

    Reads the RECORD file uv wrote into the environment's site-packages.
    """
    wanted = re.sub(r"[-_.]+", "_", package).lower()
    for dist_info in sorted(venv.glob("**/site-packages/*.dist-info")):
        name = dist_info.name[: -len(".dist-info")].rsplit("-", 1)[0]
        if re.sub(r"[-_.]+", "_", name).lower() != wanted:
            continue
        try:
            record = (dist_info / "RECORD").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        return extension_modules(line.split(",", 1)[0] for line in record.splitlines())
    return None


def _skipped_extension(output: str) -> str:
    """Why an optional extension was left out, from the build log."""
    lines = _backend_lines(output)
    for index, line in enumerate(lines):
        if _FALLBACK_MARKERS.search(line):
            for earlier in lines[max(0, index - 20) : index]:
                if re.search(r"\b(?:error|Error)\b:", earlier) and not _is_wrapper(earlier):
                    return f"{earlier.strip()[:160]}; {line.strip()[:80]}"
            return line.strip()[:200]
    for index, line in enumerate(lines):
        if _CYTHON_COMPILE.search(line):
            for later in lines[index + 1 : index + 20]:
                match = _CYTHON_DIAG.match(later.strip())
                if match:
                    return _clip(match.group(1))
            return "Error compiling Cython file"
    return ""


def _check_extension(
    verification: Verification,
    result: RunResult,
    venv: Path,
    package: str,
    reference: tuple[str, frozenset[str]] | None,
) -> Verification:
    """Turn "builds" into "builds-without-extension" when compiled code is missing.

    With a reference wheel of the same release (``(filename, modules)``), any of its
    extension modules the build didn't install counts. Without one, only a build with
    no extension modules at all does: this runs for packages whose wheels for other
    Pythons are compiled, so that means the build left them out.
    """
    if verification.status != "builds":
        return verification
    installed = _installed_modules(venv, package)
    if installed is None:
        return verification
    reason = _skipped_extension(result.output)
    if reference is not None and reference[1]:
        wheel, expected = reference
        missing = sorted(expected - installed)
        if not missing:
            return verification
        if len(expected) == 1:
            detail = f"installed without {missing[0]}, which {wheel} has"
        elif len(missing) == len(expected):
            detail = f"installed none of the {len(expected)} compiled modules in {wheel}"
        else:
            shown = ", ".join(missing[:5]) + (", ..." if len(missing) > 5 else "")
            detail = (
                f"missing {len(missing)} of the {len(expected)} compiled modules in "
                f"{wheel}: {shown}"
            )
    elif installed:
        return verification
    else:
        detail = "installed with no compiled modules, though its wheels for other Pythons have them"
    if reason:
        detail = f"{reason} ({detail})"
    verification = Verification("builds-without-extension", detail)
    if _CYTHON_COMPILE.search(result.output) or "Error compiling Cython file" in reason:
        verification = replace(
            verification,
            hint=(
                "the package ignored a Cython compile error and installed "
                "without the compiled modules"
            ),
        )
    return verification


def _lookup(
    reference: Reference | None, package: str, version: str
) -> tuple[str, frozenset[str]] | None:
    if reference is None or not version:
        return None
    return reference(package, version)


def _classify(finding: Finding, result: RunResult, timeout: float) -> Verification:
    if result.returncode is None:
        return Verification("timeout", f"no result after {int(timeout)}s")
    if finding.rule in _BUILD_ONLY_RULES:
        if result.returncode == 0:
            return Verification("builds", "built from the sdist")
        return Verification("fails", _first_error_line(result.output))
    if result.returncode == 0:
        return Verification("refuted", "built without errors")
    expected = _expected_texts(finding)
    if expected is None:
        return Verification("confirmed", _error_line(result.output))
    for line in result.output.splitlines():
        if any(text in line for text in expected):
            return Verification("confirmed", line.strip()[:200])
    return Verification("fails-differently", _first_error_line(result.output))


def _venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def _install_argv(
    uv: str,
    python: Path,
    package: str,
    version: str,
    index_url: str,
    source: str | None = None,
) -> list[str]:
    argv = [
        uv,
        "pip",
        "install",
        "--no-config",
        "--python",
        str(python),
        "--no-deps",
        "--no-cache",
    ]
    if source is None:
        argv.extend(["--no-binary", package])
    argv.extend(
        ["--index-url", index_url, source if source is not None else f"{package}=={version}"]
    )
    return argv


# Results of fix builds, shared by groups that may run in parallel threads.
# dict.get and dict.setdefault are atomic, which is all the sharing needs.
FixCache = dict[tuple[str, str, str | None, Target, str], tuple[bool, str]]


def default_jobs() -> int:
    """Parallel builds for --verify: half the CPUs, at most 4, as each build compiles."""

    return max(1, min(4, (os.cpu_count() or 2) // 2))


def _try_fix(
    finding: Finding,
    verification: Verification,
    *,
    package: str,
    argv: list[str],
    workdir: Path,
    runner: Runner,
    timeout: float,
    env: dict[str, str],
    target: Target,
    fix_cache: FixCache,
) -> Verification:
    """Build once more with the finding's fix applied, and record whether it builds."""

    if finding.build_constraint is not None:
        description = f"{finding.build_constraint} in the build"
        name = "build-constraints.txt"
        content = finding.build_constraint + "\n"
        extra = ["-b"]
    elif finding.missing_requirement is not None:
        description = f"{finding.missing_requirement} added to {package}'s build"
        name = "uv.toml"
        content = (
            "[extra-build-dependencies]\n"
            f"{json.dumps(package)} = [{json.dumps(finding.missing_requirement)}]\n"
        )
        extra = ["--config-file"]
    else:
        return verification

    key = (package, finding.version or "", finding.source, target, description)
    cached = fix_cache.get(key)
    if cached is None:
        path = workdir / name
        try:
            path.write_text(content, encoding="utf-8")
            fixed = runner(argv + ["--reinstall", *extra, str(path)], timeout, env)
        except OSError as exc:
            cached = (False, str(exc))
        else:
            if fixed.returncode == 0:
                cached = (True, "")
            elif fixed.returncode is None:
                cached = (False, f"no result after {int(timeout)}s")
            else:
                cached = (False, _error_line(fixed.output))
        # Builds in other threads may race to the same fix; any result is right.
        cached = fix_cache.setdefault(key, cached)
    builds, detail = cached
    return replace(verification, fix_builds=builds, fix=description, fix_detail=detail)


def _verify_group(
    findings: list[Finding],
    *,
    package: str,
    version: str,
    source: str | None = None,
    target: Target,
    uv: str,
    runner: Runner,
    timeout: float,
    index_url: str,
    fix_cache: FixCache,
    reference: Reference | None = None,
) -> list[Verification]:
    temporary = tempfile.mkdtemp()
    try:
        venv = Path(temporary) / "venv"
        python = _venv_python(venv)
        env = dict(_UV_ENV)
        try:
            created = runner(
                [
                    uv,
                    "venv",
                    "--no-config",
                    "--quiet",
                    "--python",
                    target.version_label,
                    str(venv),
                ],
                timeout,
                env,
            )
        except OSError as exc:
            return [Verification("skipped", str(exc)) for _ in findings]

        if created.returncode != 0:
            detail = (
                f"could not create a Python {target.version_label} "
                f"environment: {_last_line(created.output)}"
            )
            return [Verification("skipped", detail) for _ in findings]

        argv = _install_argv(uv, python, package, version, index_url, source)
        build_only = all(finding.rule in _BUILD_ONLY_RULES for finding in findings)
        if build_only:
            # Verbose output includes the build log of a successful build, which says
            # why an optional extension was skipped.
            argv.insert(3, "-v")
        try:
            result = runner(argv, timeout, env)
        except OSError as exc:
            return [Verification("skipped", str(exc)) for _ in findings]

        verifications: list[Verification] = []
        for finding in findings:
            verification = _classify(finding, result, timeout)
            if finding.rule in _BUILD_ONLY_RULES:
                verification = _check_extension(
                    verification, result, venv, package, _lookup(reference, package, version)
                )
            if verification.status in _UNSUCCESSFUL:
                hint = header_hint(result.output) or verification.hint
                if hint:
                    verification = replace(verification, hint=hint)
            if verification.status == "confirmed":
                verification = _try_fix(
                    finding,
                    verification,
                    package=package,
                    argv=argv,
                    workdir=Path(temporary),
                    runner=runner,
                    timeout=timeout,
                    env=env,
                    target=target,
                    fix_cache=fix_cache,
                )
            verifications.append(verification)
        return verifications
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def verify(
    report: Report,
    target: Target,
    *,
    runner: Runner | None = None,
    timeout: float = 900.0,
    index_url: str = "https://pypi.org/simple",
    uv: str | None = None,
    progress: Callable[[str], None] | None = None,
    jobs: int = 1,
    reference: Reference | None = None,
) -> Report:
    """Build each flagged source distribution and record what really happened."""

    return verify_all(
        [(report, target)],
        runner=runner,
        timeout=timeout,
        index_url=index_url,
        uv=uv,
        progress=progress,
        jobs=jobs,
        references=None if reference is None else (lambda _: reference),
    )[0]


def _skip_all(report: Report, detail: str) -> Report:
    skipped = Verification("skipped", detail)
    findings = [
        replace(finding, verification=skipped) if _candidate(finding) else finding
        for finding in report.findings
    ]
    return replace(report, findings=findings)


# A build is identified by what goes into it: the package, its version or source,
# and the target Python. Fix builds are cached by the fix as well (see _try_fix).
_BuildKey = tuple[str, str, str | None, Target]


def verify_all(
    items: Sequence[tuple[Report, Target]],
    *,
    runner: Runner | None = None,
    timeout: float = 900.0,
    index_url: str = "https://pypi.org/simple",
    uv: str | None = None,
    progress: Callable[[str], None] | None = None,
    jobs: int = 1,
    references: Callable[[Target], Reference | None] | None = None,
) -> list[Report]:
    """Verify several reports with one pool of builds.

    A package flagged in more than one report, at the same version or source and for
    the same target, is built once and the result is shared.
    """

    if runner is None:
        runner = subprocess_runner
    reports = [replace(report, findings=list(report.findings)) for report, _ in items]
    if not any(_candidate(f) for report in reports for f in report.findings):
        return reports

    uv_path = uv or shutil.which("uv")
    if uv_path is None:
        return [
            _skip_all(report, "uv not found; install uv to verify builds") for report in reports
        ]

    current = _current_platform()
    groups: dict[_BuildKey, list[tuple[int, int]]] = {}
    for position, (report, (_, target)) in enumerate(zip(reports, items, strict=True)):
        if target.platform != "current" and target.platform != current:
            reports[position] = _skip_all(
                report,
                f"not built: --verify builds on this machine ({current}), "
                f"but the target platform is {target.platform}",
            )
            continue
        for index, finding in enumerate(report.findings):
            if not _candidate(finding):
                continue
            if finding.version is None and finding.source is None:
                report.findings[index] = replace(
                    finding,
                    verification=Verification("skipped", "package is not pinned to a version"),
                )
                continue
            key = (finding.package, finding.version or "", finding.source, target)
            groups.setdefault(key, []).append((position, index))

    fix_cache: FixCache = {}
    reference_cache: dict[Target, Reference | None] = {}
    for key in groups:
        target = key[3]
        if references is not None and target not in reference_cache:
            reference_cache[target] = references(target)

    def build(key: _BuildKey, group: list[Finding]) -> list[Verification]:
        package, version, source, target = key
        return _verify_group(
            group,
            package=package,
            version=version,
            source=source,
            target=target,
            uv=uv_path,
            runner=runner,
            timeout=timeout,
            index_url=index_url,
            fix_cache=fix_cache,
            reference=reference_cache.get(target),
        )

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        # Submitted and collected in the same order, so progress and results do not
        # depend on which build finishes first.
        futures = [
            (key, pool.submit(build, key, [reports[p].findings[i] for p, i in members]))
            for key, members in groups.items()
        ]
        for key, future in futures:
            if progress is not None:
                progress(f"building {key[0]} {key[1]} to verify...")
            verifications = future.result()
            for (position, index), verification in zip(groups[key], verifications, strict=True):
                finding = replace(reports[position].findings[index], verification=verification)
                if finding.rule in _BUILD_ONLY_RULES and verification.status == "fails":
                    # The source build really fails on the target: no longer just a warning.
                    finding = replace(finding, severity=Severity.ERROR)
                reports[position].findings[index] = finding

    return reports
