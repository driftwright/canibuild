"""Tests for verifying findings with real builds."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from canibuild import verify as verify_module
from canibuild.headers import header_hint
from canibuild.model import Finding, Report, Severity, Verification
from canibuild.target import Target
from canibuild.verify import RunResult, verify, verify_all


class FakeRunner:
    def __init__(self, results: list[RunResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], float, dict[str, str]]] = []

    def __call__(self, argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
        self.calls.append((argv, timeout, env))
        return self.results.pop(0)


def make_finding(
    rule: str,
    *,
    package: str = "demo",
    version: str = "1.0",
    severity: Severity = Severity.ERROR,
    message: str = "m",
    build_constraint: str | None = None,
    source: str | None = None,
) -> Finding:
    return Finding(
        package=package,
        version=version,
        severity=severity,
        rule=rule,
        message=message,
        build_constraint=build_constraint,
        source=source,
    )


def sample(*findings: Finding) -> Report:
    return Report(lockfile="uv.lock", target="t", findings=list(findings))


def target() -> Target:
    return Target.parse(python="3.12", platform="current")


def install_calls(runner: FakeRunner) -> list[list[str]]:
    return [argv for argv, _, _ in runner.calls if argv[1] == "pip"]


def test_confirmed_pkg_resources_runs_the_fix_with_a_constraint() -> None:
    runner = FakeRunner(
        [
            RunResult(0, ""),
            RunResult(1, "No module named 'pkg_resources'"),
            RunResult(0, "built"),
        ]
    )
    report = sample(
        make_finding("pkg-resources", build_constraint="setuptools<82"),
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv", timeout=30.0)

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "confirmed"
    assert verification.detail == "No module named 'pkg_resources'"
    assert verification.fix_builds is True

    calls = install_calls(runner)
    assert len(calls) == 2
    assert "-b" not in calls[0]
    assert "-b" in calls[1]
    assert "--reinstall" in calls[1]
    assert all("demo==1.0" in call for call in calls)
    assert runner.calls[0][0][:2] == ["/usr/bin/uv", "venv"]
    assert runner.calls[0][2] == {"UV_NO_CONFIG": "1"}


def test_install_argv_has_the_expected_options() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, "No module named 'pkg_resources'")])
    report = sample(make_finding("pkg-resources"))

    verify(report, target(), runner=runner, uv="/usr/bin/uv", index_url="https://example/simple")

    argv = install_calls(runner)[0]
    assert "--no-binary" in argv
    assert "demo" in argv
    assert "--index-url" in argv
    assert "https://example/simple" in argv
    assert "--no-deps" in argv


def test_finding_with_source_installs_the_direct_requirement() -> None:
    source = "demo @ git+https://example.test/repo.git@abc123"
    runner = FakeRunner([RunResult(0, ""), RunResult(1, "No module named 'pkg_resources'")])
    report = sample(make_finding("pkg-resources", source=source))

    verify(report, target(), runner=runner, uv="/usr/bin/uv")

    argv = install_calls(runner)[0]
    assert source in argv
    assert "demo==1.0" not in argv
    assert "--no-binary" not in argv
    assert "--no-deps" in argv


def test_refuted_when_the_build_succeeds() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "installed")])
    report = sample(make_finding("pkg-resources", build_constraint="setuptools<82"))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "refuted"
    assert verification.detail == "built without errors"
    assert verification.fix_builds is None
    assert len(install_calls(runner)) == 1


def test_fails_differently_reports_the_last_error_line() -> None:
    runner = FakeRunner(
        [RunResult(0, ""), RunResult(1, "some output\nERROR: something Error: other\nend")]
    )
    report = sample(make_finding("pkg-resources"))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails-differently"
    assert verification.detail == "ERROR: something Error: other"


def test_timeout_is_reported() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(None, "")])
    report = sample(make_finding("pkg-resources"))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv", timeout=12.5)

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "timeout"
    assert verification.detail == "no result after 12s"


def test_missing_build_requires_uses_the_imported_module() -> None:
    runner = FakeRunner(
        [
            RunResult(0, ""),
            RunResult(1, "ModuleNotFoundError: No module named 'torch'"),
        ]
    )
    report = sample(
        make_finding(
            "missing-build-requires",
            message="setup.py imports torch, but the sdist doesn't list it",
        )
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "confirmed"
    assert verification.detail == "ModuleNotFoundError: No module named 'torch'"


def test_missing_uv_skips_every_candidate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verify_module.shutil, "which", lambda name: None)
    runner = FakeRunner([])
    report = sample(make_finding("pkg-resources"))

    result = verify(report, target(), runner=runner)

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "skipped"
    assert verification.detail == "uv not found; install uv to verify builds"
    assert runner.calls == []


def test_foreign_platform_is_skipped_without_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(verify_module, "_current_platform", lambda: "linux-x86_64")
    runner = FakeRunner([])
    report = sample(make_finding("pkg-resources"))
    foreign = Target.parse(python="3.12", platform="windows-amd64")

    result = verify(report, foreign, runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "skipped"
    assert verification.detail.startswith("not built: --verify builds on this machine (")
    assert verification.detail.endswith("but the target platform is windows-amd64")
    assert runner.calls == []


def test_two_findings_for_one_package_build_once() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, "No module named 'pkg_resources'")])
    report = sample(
        make_finding("pkg-resources"),
        make_finding("setuptools-test-command"),
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    assert len(runner.calls) == 2
    assert all(item.verification is not None for item in result.findings)


def test_no_installable_file_is_left_untouched() -> None:
    runner = FakeRunner([])
    report = sample(make_finding("no-installable-file"))

    result = verify(report, Target.current(), runner=runner, uv="/usr/bin/uv")

    assert result.findings[0].verification is None
    assert runner.calls == []


PYGAME_315_OUTPUT = """\
error: Failed to build `pygame==2.6.1`
  cause: The build backend returned an error
  hint: This usually indicates a problem with the package or the build environment.
       src_c/surface.c:1023:15: error: implicit declaration of function 'PyWeakref_GetObject'
       src_c/surface.c:1023:13: error: assignment to 'PyObject *' from 'int'
       error: Command ['cc', '-c', 'src_c/surface.c'] returned non-zero exit status 1.
"""


def test_missing_wheel_build_that_works_is_reported_as_builds() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "built")])
    report = sample(make_finding("no-wheel-for-python", severity=Severity.WARNING))

    result = verify(report, Target.current(), runner=runner, uv="/usr/bin/uv")

    finding = result.findings[0]
    assert finding.verification is not None
    assert finding.verification.status == "builds"
    assert finding.severity is Severity.WARNING
    assert "--no-binary" in install_calls(runner)[0]


def test_missing_wheel_build_that_fails_shows_the_first_error() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, PYGAME_315_OUTPUT)])
    report = sample(make_finding("no-wheel-for-python", severity=Severity.WARNING))

    result = verify(report, Target.current(), runner=runner, uv="/usr/bin/uv")

    finding = result.findings[0]
    assert finding.verification is not None
    assert finding.verification.status == "fails"
    assert finding.verification.detail == (
        "src_c/surface.c:1023:15: error: implicit declaration of function 'PyWeakref_GetObject'"
    )
    assert finding.severity is Severity.ERROR


PYYAML_LOG = """\
DEBUG building 'yaml._yaml' extension
DEBUG cc -pthread -fPIC -c yaml/_yaml.c -o build/temp.linux-x86_64-cpython-315/yaml/_yaml.o
DEBUG yaml/_yaml.h:2:10: fatal error: yaml.h: No such file or directory
DEBUG compilation terminated.
DEBUG Error compiling module, falling back to pure Python
DEBUG adding 'yaml/__init__.py'
"""


class InstallingRunner(FakeRunner):
    """Writes the installed distribution's RECORD into the venv, as uv would."""

    def __init__(self, results: list[RunResult], record: list[str]) -> None:
        super().__init__(results)
        self.record = record

    def __call__(self, argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
        result = super().__call__(argv, timeout, env)
        if argv[1] == "pip" and result.returncode == 0:
            python = Path(argv[argv.index("--python") + 1])
            site = python.parent.parent / "lib" / "python3.15" / "site-packages"
            dist_info = site / "PyYAML-6.0.1.dist-info"
            dist_info.mkdir(parents=True)
            (dist_info / "RECORD").write_text(
                "".join(f"{path},sha256=x,1\n" for path in self.record), encoding="utf-8"
            )
        return result


def test_build_that_drops_its_optional_extension_is_reported() -> None:
    runner = InstallingRunner(
        [RunResult(0, ""), RunResult(0, PYYAML_LOG)],
        ["yaml/__init__.py", "_yaml/__init__.py", "PyYAML-6.0.1.dist-info/RECORD"],
    )
    finding = make_finding("no-wheel-for-python", package="pyyaml", severity=Severity.WARNING)

    result = verify(sample(finding), Target.current(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "builds-without-extension"
    assert verification.detail.startswith(
        "yaml/_yaml.h:2:10: fatal error: yaml.h: No such file or directory; "
        "Error compiling module, falling back to pure Python"
    )
    assert verification.hint == header_hint(PYYAML_LOG)
    assert result.findings[0].severity is Severity.WARNING
    assert "-v" in install_calls(runner)[0]


def test_build_with_its_extension_module_is_reported_as_builds() -> None:
    runner = InstallingRunner(
        [RunResult(0, ""), RunResult(0, "")],
        ["yaml/__init__.py", "yaml/_yaml.cpython-315-x86_64-linux-gnu.so"],
    )
    finding = make_finding("no-wheel-for-python", package="pyyaml", severity=Severity.WARNING)

    result = verify(sample(finding), Target.current(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "builds"


def test_missing_extension_without_a_log_marker_still_says_what_is_missing() -> None:
    runner = InstallingRunner([RunResult(0, ""), RunResult(0, "")], ["yaml/__init__.py"])
    finding = make_finding("no-wheel-for-python", package="pyyaml", severity=Severity.WARNING)

    result = verify(sample(finding), Target.current(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "builds-without-extension"
    assert verification.detail == (
        "installed with no compiled modules, though its wheels for other Pythons have them"
    )


def test_failure_findings_are_built_without_verbose_output() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, "No module named 'pkg_resources'")])

    verify(sample(make_finding("pkg-resources")), target(), runner=runner, uv="/usr/bin/uv")

    assert "-v" not in install_calls(runner)[0]


def test_not_checked_is_left_untouched() -> None:
    runner = FakeRunner([])
    report = sample(make_finding("not-checked", severity=Severity.WARNING))

    result = verify(report, Target.current(), runner=runner, uv="/usr/bin/uv")

    assert result.findings[0].verification is None
    assert runner.calls == []


def test_no_build_is_left_untouched() -> None:
    runner = FakeRunner([])
    report = sample(make_finding("no-build"))

    result = verify(report, Target.current(), runner=runner, uv="/usr/bin/uv")

    assert result.findings[0].verification is None
    assert runner.calls == []


def test_venv_python_path_differs_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    venv = Path("/tmp/venv")

    monkeypatch.setattr(verify_module.os, "name", "nt")
    assert verify_module._venv_python(venv) == venv / "Scripts" / "python.exe"

    monkeypatch.setattr(verify_module.os, "name", "posix")
    assert verify_module._venv_python(venv) == venv / "bin" / "python"


def test_progress_is_reported_per_build() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "installed")])
    messages: list[str] = []
    report = sample(make_finding("pkg-resources", package="demo", version="2.0"))

    verify(report, target(), runner=runner, uv="/usr/bin/uv", progress=messages.append)

    assert messages == ["building demo 2.0 to verify..."]


def test_runner_oserror_is_skipped() -> None:
    def runner(argv: list[str], timeout: float, env: dict[str, str]) -> Any:
        raise OSError("no uv")

    report = sample(make_finding("pkg-resources"))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "skipped"
    assert verification.detail == "no uv"


def test_missing_build_requirement_is_retried_with_it_added(tmp_path: Path) -> None:
    configs: list[str] = []

    class Recording(FakeRunner):
        def __call__(self, argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
            if "--config-file" in argv:
                configs.append(Path(argv[argv.index("--config-file") + 1]).read_text())
            return super().__call__(argv, timeout, env)

    runner = Recording(
        [
            RunResult(0, ""),
            RunResult(1, "ModuleNotFoundError: No module named 'torch'"),
            RunResult(1, "OSError: CUDA_HOME environment variable is not set."),
        ]
    )
    finding = Finding(
        package="flash-attn",
        version="2.8.3",
        severity=Severity.ERROR,
        rule="missing-build-requires",
        message="setup.py imports torch, which the build does not install",
        missing_requirement="torch",
    )

    result = verify(sample(finding), target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "confirmed"
    assert verification.fix == "torch added to flash-attn's build"
    assert verification.fix_builds is False
    assert verification.fix_detail == "OSError: CUDA_HOME environment variable is not set."
    assert configs == ['[extra-build-dependencies]\n"flash-attn" = ["torch"]\n']


def test_direct_source_without_version_is_still_built() -> None:
    source = "demo @ git+https://example.test/repo.git"
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "")])
    finding = make_finding("pkg-resources", source=source)
    finding = Finding(**{**finding.__dict__, "version": None})

    result = verify(sample(finding), target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None and verification.status == "refuted"
    assert install_calls(runner)[0][-1] == source


def test_c_api_removed_expects_the_symbol_from_the_message() -> None:
    finding = make_finding(
        "c-api-removed",
        message=(
            "src/ext.c calls PyWeakref_GetObject, which Python 3.15 removed (use PyWeakref_GetRef)"
        ),
    )

    assert verify_module._expected_texts(finding) == ("PyWeakref_GetObject",)


def test_c_api_removed_expects_every_cited_symbol() -> None:
    finding = make_finding(
        "c-api-removed",
        message=(
            "ast27/Include/asdl.h uses PyArena, which Python 3.10 removed from the "
            "public C API (use a local typedef or the internal C API); also uses "
            "PyFutureFeatures, which Python 3.13 removed from the public C API "
            "(use _PyFutureFeatures); also calls PyImport_ImportModuleNoBlock, "
            "which Python 3.15 removed (use PyImport_ImportModule)"
        ),
    )

    assert verify_module._expected_texts(finding) == (
        "PyArena",
        "PyFutureFeatures",
        "PyImport_ImportModuleNoBlock",
    )


def test_free_threading_limited_api_expects_the_error_text() -> None:
    finding = make_finding("free-threading-limited-api")

    assert verify_module._expected_texts(finding) == (
        "limited API is not currently supported",
        "incompatible with `Py_GIL_DISABLED`",
        "is not compatible with the current Python",
    )


def test_c_api_removed_is_confirmed_by_the_symbol_in_the_output() -> None:
    finding = make_finding(
        "c-api-removed",
        message="src/ext.c calls PyWeakref_GetObject, which Python 3.15 removed",
    )
    runner = FakeRunner(
        [
            RunResult(0, ""),
            RunResult(
                1,
                "src/ext.c:1: error: implicit declaration of function 'PyWeakref_GetObject'\n",
            ),
        ]
    )

    result = verify(sample(finding), target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "confirmed"


class ConcurrentRunner:
    """Installs block until `width` builds run at once; the first package is the slowest."""

    def __init__(self, width: int) -> None:
        self.barrier = threading.Barrier(width, timeout=10)
        self.lock = threading.Lock()
        self.installs: list[str] = []

    def __call__(self, argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
        if argv[1] != "pip":
            return RunResult(0, "")
        spec = argv[-1]
        self.barrier.wait()
        if spec.startswith("alpha=="):
            time.sleep(0.2)
        with self.lock:
            self.installs.append(spec)
        return RunResult(1, f"No module named 'pkg_resources' in {spec}")


def test_builds_run_in_parallel_with_deterministic_results() -> None:
    runner = ConcurrentRunner(width=2)
    messages: list[str] = []
    report = sample(
        make_finding("pkg-resources", package="alpha"),
        make_finding("pkg-resources", package="beta"),
    )

    result = verify(
        report, target(), runner=runner, uv="/usr/bin/uv", progress=messages.append, jobs=2
    )

    # beta finished first, but progress and findings keep the report's order.
    assert runner.installs == ["beta==1.0", "alpha==1.0"]
    assert messages == ["building alpha 1.0 to verify...", "building beta 1.0 to verify..."]
    details = [f.verification.detail for f in result.findings if f.verification is not None]
    assert details == [
        "No module named 'pkg_resources' in alpha==1.0",
        "No module named 'pkg_resources' in beta==1.0",
    ]


def test_one_job_builds_one_at_a_time() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, ""), RunResult(0, ""), RunResult(0, "")])
    report = sample(
        make_finding("pkg-resources", package="alpha"),
        make_finding("pkg-resources", package="beta"),
    )

    verify(report, target(), runner=runner, uv="/usr/bin/uv", jobs=1)

    specs = [argv[-1] for argv in install_calls(runner)]
    assert specs == ["alpha==1.0", "beta==1.0"]


def test_default_jobs_is_half_the_cpus_capped_at_four(monkeypatch: pytest.MonkeyPatch) -> None:
    for cpus, expected in [(None, 1), (1, 1), (2, 1), (4, 2), (8, 4), (64, 4)]:
        monkeypatch.setattr(verify_module.os, "cpu_count", lambda cpus=cpus: cpus)
        assert verify_module.default_jobs() == expected


def test_failed_build_with_a_known_missing_header_gets_a_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(verify_module, "header_hint", lambda output: f"hint for {len(output)}")
    log = "c/_cffi_backend.c:15:10: fatal error: ffi.h: No such file or directory"
    runner = FakeRunner([RunResult(0, ""), RunResult(1, log)])
    report = sample(make_finding("no-wheel-for-python", package="cffi", severity=Severity.WARNING))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails"
    assert verification.hint == f"hint for {len(log)}"


def test_successful_build_gets_no_hint() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "fatal error: yaml.h: No such file")])
    report = sample(make_finding("pkg-resources"))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "refuted"
    assert verification.hint == ""


WHEEL = "pkg-1.0-cp313-cp313-manylinux_2_17_x86_64.whl"


def partial_build(
    record: list[str], modules: list[str]
) -> tuple[Verification, list[tuple[str, str]]]:
    lookups: list[tuple[str, str]] = []

    def reference(package: str, version: str) -> tuple[str, frozenset[str]]:
        lookups.append((package, version))
        return WHEEL, frozenset(modules)

    runner = InstallingRunner([RunResult(0, ""), RunResult(0, "")], record)
    finding = make_finding("no-wheel-for-python", package="pyyaml", severity=Severity.WARNING)
    result = verify(
        sample(finding), Target.current(), runner=runner, uv="/usr/bin/uv", reference=reference
    )
    verification = result.findings[0].verification
    assert verification is not None
    return verification, lookups


def test_modules_missing_against_the_reference_wheel_are_reported() -> None:
    verification, lookups = partial_build(
        ["PIL/__init__.py", "PIL/_imaging.cpython-315-x86_64-linux-gnu.so"],
        ["PIL._imaging", "PIL._imagingcms", "PIL._webp"],
    )

    assert lookups == [("pyyaml", "1.0")]
    assert verification.status == "builds-without-extension"
    assert verification.detail == (
        f"missing 2 of the 3 compiled modules in {WHEEL}: PIL._imagingcms, PIL._webp"
    )


def test_all_reference_modules_installed_is_builds() -> None:
    verification, _ = partial_build(
        ["PIL/_imaging.cpython-315-x86_64-linux-gnu.so", "PIL/_webp.abi3.so"],
        ["PIL._imaging", "PIL._webp"],
    )

    assert verification.status == "builds"


def test_extra_installed_modules_do_not_matter() -> None:
    verification, _ = partial_build(
        ["a/_one.cpython-315-x86_64-linux-gnu.so", "a/_two.cpython-315-x86_64-linux-gnu.so"],
        ["a._one"],
    )

    assert verification.status == "builds"


def test_single_module_missing_against_the_reference_wheel() -> None:
    verification, _ = partial_build(["yaml/__init__.py"], ["yaml._yaml"])

    assert verification.status == "builds-without-extension"
    assert verification.detail == f"installed without yaml._yaml, which {WHEEL} has"


def test_reference_with_no_modules_falls_back_to_any_compiled_module() -> None:
    verification, _ = partial_build(["yaml/__init__.py"], [])

    assert verification.status == "builds-without-extension"
    assert verification.detail.startswith("installed with no compiled modules")


def test_a_package_in_several_reports_is_built_once() -> None:
    runner = FakeRunner(
        [RunResult(0, ""), RunResult(1, "No module named 'pkg_resources'"), RunResult(0, "")]
        + [RunResult(0, ""), RunResult(0, "")]
    )
    shared = make_finding("pkg-resources", build_constraint="setuptools<82")
    other_target = Target.parse(python="3.13", platform="current")

    first, second, third = verify_all(
        [(sample(shared), target()), (sample(shared), target()), (sample(shared), other_target)],
        runner=runner,
        uv="/usr/bin/uv",
    )

    # One build and one fix build for 3.12, shared by two reports; 3.13 is its own build.
    assert len(install_calls(runner)) == 3
    for report in (first, second):
        verification = report.findings[0].verification
        assert verification is not None
        assert verification.status == "confirmed"
        assert verification.fix_builds is True
    verification = third.findings[0].verification
    assert verification is not None
    assert verification.status == "refuted"


def test_reports_for_another_platform_are_skipped_alone() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(0, "")])
    finding = make_finding("pkg-resources")
    elsewhere = Target.parse(python="3.12", platform="windows-arm64")
    if verify_module._current_platform() == "windows-arm64":
        elsewhere = Target.parse(python="3.12", platform="linux-x86_64")

    here, there = verify_all(
        [(sample(finding), target()), (sample(finding), elsewhere)],
        runner=runner,
        uv="/usr/bin/uv",
    )

    assert here.findings[0].verification is not None
    assert here.findings[0].verification.status == "refuted"
    assert there.findings[0].verification is not None
    assert there.findings[0].verification.status == "skipped"


def test_fails_detail_takes_an_exception_message_from_the_next_line() -> None:
    log = (
        'DEBUG   File "<string>", line 1042, in <module>\n'
        "DEBUG RequiredDependencyException:\n"
        "DEBUG\n"
        "DEBUG The headers or library files could not be found for zlib,\n"
        "error: Failed to build `pillow==11.0.0`\n"
    )
    runner = FakeRunner([RunResult(0, ""), RunResult(1, log)])
    report = sample(
        make_finding("no-wheel-for-python", package="pillow", severity=Severity.WARNING)
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.detail == (
        "RequiredDependencyException: The headers or library files could not be found for zlib,"
    )


def test_cargo_build_script_failure_includes_its_own_error() -> None:
    log = (
        "DEBUG error: failed to run custom build command for `pyo3-ffi v0.27.1`\n"
        "DEBUG Caused by:\n"
        "DEBUG   process didn't exit successfully: `build-script-build` (exit status: 1)\n"
        "DEBUG   --- stderr\n"
        "DEBUG   error: the configured Python version (3.15) is newer than PyO3's maximum "
        "supported version (3.14)\n"
        "error: Failed to build `rpds-py==0.28.0`\n"
    )
    runner = FakeRunner([RunResult(0, ""), RunResult(1, log)])
    report = sample(
        make_finding("no-wheel-for-python", package="rpds-py", severity=Severity.WARNING)
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert (
        verification.detail
        == (
            "error: failed to run custom build command for `pyo3-ffi v0.27.1`: the configured "
            "Python version (3.15) is newer than PyO3's maximum supported version (3.14)"
        )[:200]
    )


def test_fails_differently_shows_the_compiler_error_not_the_command_line() -> None:
    log = (
        "      asyncpg/pgproto/pgproto.c:1667:39: error: implicit declaration of function "
        "'_PyInterpreterState_GetConfig'\n"
        "      error: command '/usr/bin/cc' failed with exit code 1\n"
    )
    runner = FakeRunner([RunResult(0, ""), RunResult(1, log)])

    result = verify(
        sample(make_finding("pkg-resources")), target(), runner=runner, uv="/usr/bin/uv"
    )

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails-differently"
    assert verification.detail.startswith("asyncpg/pgproto/pgproto.c:1667:39: error: implicit")


def test_fails_differently_skips_the_setuptools_command_line_when_it_comes_first() -> None:
    log = (
        "error: Command ['cc', '-pthread', '-fno-omit-frame-pointer', '-c', "
        "'asyncpg/pgproto/pgproto.c'] returned non-zero exit status 1.\n"
        "      asyncpg/pgproto/pgproto.c:1667:39: error: implicit declaration of function "
        "'_PyInterpreterState_GetConfig'\n"
    )
    runner = FakeRunner([RunResult(0, ""), RunResult(1, log)])

    result = verify(
        sample(make_finding("pkg-resources")), target(), runner=runner, uv="/usr/bin/uv"
    )

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails-differently"
    assert verification.detail.startswith("asyncpg/pgproto/pgproto.c:1667:39: error: implicit")


def _fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")


def test_tokenizers_toml_parse_error_is_the_detail() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, _fixture("tokenizers-toml.log"))])
    report = sample(
        make_finding("no-wheel-for-python", package="tokenizers", severity=Severity.WARNING)
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails"
    assert verification.detail == (
        "TOML parse error at line 1, column 1: `pyproject.toml` is using the "
        "`[project]` table, but the required `project.version` field is neither "
        "set nor present in the `project.dynamic` list"
    )


def test_av_pkgconfig_error_is_the_detail_not_failed_to_build() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, _fixture("av-pkgconfig.log"))])
    report = sample(make_finding("no-wheel-for-python", package="av", severity=Severity.WARNING))

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails"
    assert verification.detail == (
        "pkg-config could not find libraries ['avformat', 'avcodec', 'avdevice', "
        "'avutil', 'avfilter', 'swscale', 'swresample']"
    )
    assert verification.hint == header_hint(_fixture("av-pkgconfig.log"))


def test_matplotlib_qhull_error_is_the_detail_not_the_setup_hint() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, _fixture("matplotlib-qhull.log"))])
    report = sample(
        make_finding("no-wheel-for-python", package="matplotlib", severity=Severity.WARNING)
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails"
    assert verification.detail.startswith(
        "error: Failed to download any of the following: "
        "['http://www.qhull.org/download/qhull-2020-src-8.0.2.tgz']"
    )
    assert "mplsetup.cfg" not in verification.detail


def test_hf_xet_maturin_caused_by_is_the_detail_not_the_command() -> None:
    runner = FakeRunner([RunResult(0, ""), RunResult(1, _fixture("hf-xet-maturin.log"))])
    report = sample(
        make_finding("no-wheel-for-python", package="hf-xet", severity=Severity.WARNING)
    )

    result = verify(report, target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "fails"
    assert "python-source is set to `hf_xet/python`" in verification.detail
    assert "does not exist" in verification.detail
    assert "/tmp/.tmp" not in verification.detail
    assert "returned non-zero exit status" not in verification.detail


class DistRecordRunner(InstallingRunner):
    """InstallingRunner that writes RECORD under a chosen distribution name."""

    def __init__(self, results: list[RunResult], record: list[str], dist_info: str) -> None:
        super().__init__(results, record)
        self.dist_info = dist_info

    def __call__(self, argv: list[str], timeout: float, env: dict[str, str]) -> RunResult:
        result = FakeRunner.__call__(self, argv, timeout, env)
        if argv[1] == "pip" and result.returncode == 0:
            python = Path(argv[argv.index("--python") + 1])
            site = python.parent.parent / "lib" / "python3.15" / "site-packages"
            info = site / self.dist_info
            info.mkdir(parents=True)
            (info / "RECORD").write_text(
                "".join(f"{path},sha256=x,1\n" for path in self.record), encoding="utf-8"
            )
        return result


def test_zeroconf_cython_error_explains_missing_extensions() -> None:
    runner = DistRecordRunner(
        [RunResult(0, ""), RunResult(0, _fixture("zeroconf-cython.log"))],
        ["zeroconf/__init__.py", "zeroconf/_cache.py"],
        "zeroconf-0.149.16.dist-info",
    )
    finding = make_finding("no-wheel-for-python", package="zeroconf", severity=Severity.WARNING)

    result = verify(sample(finding), Target.current(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None
    assert verification.status == "builds-without-extension"
    assert verification.detail.startswith(
        "src/zeroconf/_cache.py:325:4: Signature not compatible with previous declaration"
    )
    assert "compiled modules" in verification.detail
    assert verification.hint == (
        "the package ignored a Cython compile error and installed without the compiled modules"
    )


def test_c_api_removed_is_confirmed_by_a_secondary_cited_type() -> None:
    finding = make_finding(
        "c-api-removed",
        message=(
            "ast27/Include/compile.h uses PyFutureFeatures, which Python 3.13 removed "
            "from the public C API (use _PyFutureFeatures); also calls "
            "PyImport_ImportModuleNoBlock, which Python 3.15 removed "
            "(use PyImport_ImportModule)"
        ),
    )
    runner = FakeRunner(
        [
            RunResult(0, ""),
            RunResult(
                1,
                "ast27/Include/compile.h:12:12: error: unknown type name 'PyFutureFeatures'\n",
            ),
        ]
    )

    result = verify(sample(finding), target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None and verification.status == "confirmed"
    assert "PyFutureFeatures" in (verification.detail or "")


def test_forced_abi3_tag_is_confirmed_by_an_incompatible_wheel() -> None:
    finding = make_finding(
        "free-threading-limited-api",
        message=(
            "tags the built wheel as abi3 (bdist_wheel.get_tag in setup.py) even "
            "on the free-threaded build, so the wheel is not installable on "
            "free-threaded Python 3.13, 3.14, or 3.15 (3.15t needs abi3t)"
        ),
    )
    runner = FakeRunner(
        [
            RunResult(0, ""),
            RunResult(
                1,
                "The built wheel `tree_sitter_bash-0.25.0-cp310-abi3-linux_x86_64.whl` "
                "is not compatible with the current Python 3.14t on Linux x86_64\n",
            ),
        ]
    )

    result = verify(sample(finding), target(), runner=runner, uv="/usr/bin/uv")

    verification = result.findings[0].verification
    assert verification is not None and verification.status == "confirmed"
    assert "not compatible" in (verification.detail or "")
