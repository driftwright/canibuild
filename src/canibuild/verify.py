"""Verify findings by really building the flagged source distributions."""

from __future__ import annotations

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
_EXEMPT_RULES = {"no-installable-file", "not-checked"}
_EXPECTED_TEXT = {
    "pkg-resources": ("No module named 'pkg_resources'",),
    "build-tool-needs-pkg-resources": ("No module named 'pkg_resources'",),
    "setuptools-easy-install": ("setuptools.command.easy_install", "setuptools.package_index"),
    "setuptools-test-command": ("setuptools.command.test",),
    "setuptools-dep-util": ("setuptools.dep_util",),
    "setuptools-use-2to3": ("use_2to3",),
    "numpy-distutils": ("numpy.distutils",),
    "distutils": ("No module named 'distutils'",),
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


def _classify(finding: Finding, result: RunResult, timeout: float) -> Verification:
    if result.returncode is None:
        return Verification("timeout", f"no result after {int(timeout)}s")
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
    fix_cache: dict[tuple[str, str, str], bool],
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
                    f"{target.python[0]}.{target.python[1]}",
                    str(venv),
                ],
                timeout,
                env,
            )
        except OSError as exc:
            return [Verification("skipped", str(exc)) for _ in findings]

        if created.returncode != 0:
            detail = (
                f"could not create a Python {target.python[0]}.{target.python[1]} "
                f"environment: {_last_line(created.output)}"
            )
            return [Verification("skipped", detail) for _ in findings]

        argv = _install_argv(uv, python, package, version, index_url, source)
        try:
            result = runner(argv, timeout, env)
        except OSError as exc:
            return [Verification("skipped", str(exc)) for _ in findings]

        verifications: list[Verification] = []
        for finding in findings:
            verification = _classify(finding, result, timeout)
            constraint = finding.build_constraint
            if verification.status == "confirmed" and constraint is not None:
                key = (package, version, constraint)
                if key not in fix_cache:
                    constraints = Path(temporary) / "build-constraints.txt"
                    try:
                        constraints.write_text(constraint + "\n", encoding="utf-8")
                        fixed = runner(
                            argv + ["--reinstall", "-b", str(constraints)],
                            timeout,
                            env,
                        )
                        fix_cache[key] = fixed.returncode == 0
                    except OSError:
                        fix_cache[key] = False
                verification = replace(verification, fix_builds=fix_cache[key])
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
        detail = f"target platform {target.platform} is not this machine"
        skipped = Verification("skipped", detail)
        for index in candidates:
            findings[index] = replace(findings[index], verification=skipped)
        return replace(report, findings=findings)

    groups: dict[tuple[str, str, str | None], list[int]] = {}
    for index in candidates:
        finding = findings[index]
        if finding.version is None:
            findings[index] = replace(
                finding,
                verification=Verification("skipped", "package is not pinned to a version"),
            )
            continue
        key = (finding.package, finding.version, finding.source)
        groups.setdefault(key, []).append(index)

    fix_cache: dict[tuple[str, str, str], bool] = {}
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
            findings[index] = replace(findings[index], verification=verification)

    return replace(report, findings=findings)
