"""Verify findings by really building the flagged source distributions."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from .model import Finding, Report, Severity, Verification
from .target import Target, _current_platform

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
_EXTENSION_SUFFIXES = (".so", ".pyd")
# uv's own summary lines, which come before the backend's output.
_UV_WRAPPER = re.compile(r"^\s*(?:error: Failed to (?:build|download)|cause:|hint:|help:|×|╰─▶)")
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
        match = re.search(r"calls (\w+)", finding.message)
        if match is not None:
            return (match.group(1),)
    return None


def _last_line(output: str) -> str:
    for line in reversed(output.splitlines()):
        if line.strip():
            return line.strip()
    return ""


def _error_line(output: str) -> str:
    lines = output.splitlines()
    for line in reversed(lines):
        if re.search(r"(Error|error):", line):
            return line.strip()[:200]
    return _last_line(output)[:200]


def _backend_lines(output: str) -> list[str]:
    """Output lines with uv's verbose "DEBUG " prefix removed."""
    return [re.sub(r"^\s*DEBUG\s+", "", line) for line in output.splitlines()]


def _first_error_line(output: str) -> str:
    """The first error the build printed, such as the compiler's, not uv's summary."""
    for line in _backend_lines(output):
        if _UV_WRAPPER.match(line):
            continue
        if re.search(r"\b(?:error|Error|ERROR)\b:|^\s*\w*Error\b", line):
            return line.strip()[:200]
    return _error_line(output)


def _installed_compiled(venv: Path, package: str) -> bool | None:
    """Whether the installed distribution has compiled modules, or None if not found.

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
        paths = [line.split(",", 1)[0] for line in record.splitlines()]
        return any(path.lower().endswith(_EXTENSION_SUFFIXES) for path in paths)
    return None


def _skipped_extension(output: str) -> str:
    """Why an optional extension was left out, from the build log."""
    lines = _backend_lines(output)
    for index, line in enumerate(lines):
        if _FALLBACK_MARKERS.search(line):
            for earlier in lines[max(0, index - 20) : index]:
                if re.search(r"\b(?:error|Error)\b:", earlier) and not _UV_WRAPPER.match(earlier):
                    return f"{earlier.strip()[:160]}; {line.strip()[:80]}"
            return line.strip()[:200]
    return ""


def _check_extension(
    verification: Verification, result: RunResult, venv: Path, package: str
) -> Verification:
    """Turn "builds" into "builds-without-extension" when the compiled code is missing.

    Only used for packages whose wheels for other Pythons are compiled, so a wheel
    without any extension module means the build left it out.
    """
    if verification.status != "builds":
        return verification
    compiled = _installed_compiled(venv, package)
    if compiled is None or compiled:
        return verification
    reason = _skipped_extension(result.output)
    detail = "installed with no compiled modules, though its wheels for other Pythons have them"
    if reason:
        detail = f"{reason} ({detail})"
    return Verification("builds-without-extension", detail)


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
    return Verification("fails-differently", _error_line(result.output))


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
    fix_cache: dict[tuple[str, str, str], tuple[bool, str]],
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

    key = (package, finding.version or "", description)
    if key not in fix_cache:
        path = workdir / name
        try:
            path.write_text(content, encoding="utf-8")
            fixed = runner(argv + ["--reinstall", *extra, str(path)], timeout, env)
        except OSError as exc:
            fix_cache[key] = (False, str(exc))
        else:
            if fixed.returncode == 0:
                fix_cache[key] = (True, "")
            elif fixed.returncode is None:
                fix_cache[key] = (False, f"no result after {int(timeout)}s")
            else:
                fix_cache[key] = (False, _error_line(fixed.output))
    builds, detail = fix_cache[key]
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
    progress: Callable[[str], None] | None,
    fix_cache: dict[tuple[str, str, str], tuple[bool, str]],
) -> list[Verification]:
    if progress is not None:
        progress(f"building {package} {version} to verify...")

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
                verification = _check_extension(verification, result, venv, package)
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
) -> Report:
    """Build each flagged source distribution and record what really happened."""

    if runner is None:
        runner = subprocess_runner
    findings = list(report.findings)
    candidates = [index for index, finding in enumerate(findings) if _candidate(finding)]
    if not candidates:
        return replace(report, findings=findings)

    uv_path = uv or shutil.which("uv")
    if uv_path is None:
        skipped = Verification("skipped", "uv not found; install uv to verify builds")
        for index in candidates:
            findings[index] = replace(findings[index], verification=skipped)
        return replace(report, findings=findings)

    current = _current_platform()
    if target.platform != "current" and target.platform != current:
        detail = (
            f"not built: --verify builds on this machine ({current}), "
            f"but the target platform is {target.platform}"
        )
        skipped = Verification("skipped", detail)
        for index in candidates:
            findings[index] = replace(findings[index], verification=skipped)
        return replace(report, findings=findings)

    groups: dict[tuple[str, str, str | None], list[int]] = {}
    for index in candidates:
        finding = findings[index]
        if finding.version is None and finding.source is None:
            findings[index] = replace(
                finding,
                verification=Verification("skipped", "package is not pinned to a version"),
            )
            continue
        key = (finding.package, finding.version or "", finding.source)
        groups.setdefault(key, []).append(index)

    fix_cache: dict[tuple[str, str, str], tuple[bool, str]] = {}
    for (package, version, source), indexes in groups.items():
        verifications = _verify_group(
            [findings[index] for index in indexes],
            package=package,
            version=version,
            source=source,
            target=target,
            uv=uv_path,
            runner=runner,
            timeout=timeout,
            index_url=index_url,
            progress=progress,
            fix_cache=fix_cache,
        )
        for index, verification in zip(indexes, verifications, strict=True):
            finding = replace(findings[index], verification=verification)
            if finding.rule in _BUILD_ONLY_RULES and verification.status == "fails":
                # The source build really fails on the target: no longer just a warning.
                finding = replace(finding, severity=Severity.ERROR)
            findings[index] = finding

    return replace(report, findings=findings)
