"""Tests for the command-line interface."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from canibuild import __version__, cli
from canibuild.lockfiles import LockfileError
from canibuild.model import BuildPolicy, Finding, Report, Severity, Verification
from canibuild.target import Target
from canibuild.verify import default_jobs


def sample(report: Report, *findings: Finding) -> Report:
    report.findings = list(findings)
    return report


def finding(severity: Severity, rule: str = "test") -> Finding:
    return Finding(
        package="demo",
        version="1.0",
        severity=severity,
        rule=rule,
        message="demo message",
        evidence=("setup.py:1: import pkg_resources",),
    )


def report(tmp_path: Path) -> Report:
    return Report(lockfile=str(tmp_path / "uv.lock"), target="CPython 3.12 on linux-x86_64")


@pytest.fixture
def lockfile(tmp_path: Path) -> Path:
    path = tmp_path / "uv.lock"
    path.write_text("version = 1\n")
    return path


def install_check(
    monkeypatch: pytest.MonkeyPatch,
    result: Report | None = None,
    error: Exception | None = None,
) -> dict[str, object]:
    calls: dict[str, object] = {}

    def fake_check(path: Path, target: Target, index: object, **kwargs: object) -> Report:
        calls["path"] = path
        calls["target"] = target
        calls["kwargs"] = kwargs
        if error is not None:
            raise error
        assert result is not None
        return result

    monkeypatch.setattr(cli, "check", fake_check)
    return calls


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out


def test_no_findings_exits_zero(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main([str(lockfile)]) == 0


def test_error_exits_one_by_default(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    install_check(monkeypatch, sample(report(tmp_path), finding(Severity.ERROR)))

    assert cli.main([str(lockfile)]) == 1


def test_check_subcommand(monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main(["check", str(lockfile)]) == 0


def test_fail_on_warning_and_never(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    install_check(monkeypatch, sample(report(tmp_path), finding(Severity.WARNING)))

    assert cli.main([str(lockfile)]) == 0
    assert cli.main(["--fail-on", "warning", str(lockfile)]) == 1

    install_check(monkeypatch, sample(report(tmp_path), finding(Severity.ERROR)))
    assert cli.main(["--fail-on", "never", str(lockfile)]) == 0


def test_json_output_has_the_expected_keys(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_check(monkeypatch, sample(report(tmp_path), finding(Severity.ERROR)))

    assert cli.main(["--format", "json", str(lockfile)]) == 1
    payload = json.loads(capsys.readouterr().out)

    assert payload["canibuild"] == __version__
    assert set(payload) == {
        "canibuild",
        "lockfile",
        "target",
        "summary",
        "findings",
        "build_settings",
        "skipped",
    }
    assert payload["summary"]["errors"] == 1
    assert set(payload["summary"]) == {
        "packages",
        "checked",
        "builds_from_source",
        "errors",
        "warnings",
    }
    assert payload["findings"][0]["rule"] == "test"
    assert payload["findings"][0]["missing_requirement"] is None


def test_tool_all_is_expanded(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    calls = install_check(monkeypatch, report(tmp_path))

    assert cli.main(["--tool", "all", str(lockfile)]) == 0
    assert calls["kwargs"] == {
        "tools": ("uv", "uv pip", "pip", "poetry"),
        "jobs": 8,
        "policy": BuildPolicy(),
    }


def test_build_policy_flags_merge_with_the_file_policy(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    calls = install_check(monkeypatch, report(tmp_path))
    file_policy = BuildPolicy(
        no_build=frozenset({"numpy"}),
        origins=("pyproject.toml [tool.uv]",),
    )
    monkeypatch.setattr(cli.lockfiles, "build_policy", lambda path: file_policy)

    assert (
        cli.main(
            [
                "--no-binary",
                "foo,Bar",
                "--no-binary",
                "baz",
                "--no-build",
                ":all:",
                str(lockfile),
            ]
        )
        == 0
    )

    policy = calls["kwargs"]["policy"]  # type: ignore[index]
    assert isinstance(policy, BuildPolicy)
    assert policy.no_binary == frozenset({"foo", "bar", "baz"})
    assert policy.no_build_all is True
    assert policy.no_build == frozenset({"numpy"})
    assert policy.origins == (
        "pyproject.toml [tool.uv]",
        "--no-binary",
        "--no-build",
    )


def test_no_binary_all_flag(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    calls = install_check(monkeypatch, report(tmp_path))

    assert cli.main(["--no-binary", ":all:", str(lockfile)]) == 0

    policy = calls["kwargs"]["policy"]  # type: ignore[index]
    assert isinstance(policy, BuildPolicy)
    assert policy.no_binary_all is True
    assert policy.origins == ("--no-binary",)


def test_build_policy_error_exits_two(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(path: Path) -> BuildPolicy:
        raise LockfileError("bad build settings")

    monkeypatch.setattr(cli.lockfiles, "build_policy", fail)

    assert cli.main([str(lockfile)]) == 2
    assert "bad build settings" in capsys.readouterr().err


def test_bad_platform_exits_two(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main(["--platform", "nonsense", str(lockfile)]) == 2
    captured = capsys.readouterr()
    assert "unknown platform" in captured.err
    assert "Traceback" not in captured.err


def test_bad_python_exits_two(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main(["--python", "two", str(lockfile)]) == 2


def test_no_lockfile_exits_two() -> None:
    assert cli.main([]) == 2


def test_missing_file_exits_two(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main([str(tmp_path / "missing.lock")]) == 2


def test_lockfile_error_exits_two(
    monkeypatch: pytest.MonkeyPatch, lockfile: Path, tmp_path: Path
) -> None:
    install_check(monkeypatch, error=LockfileError("bad lockfile"))

    assert cli.main([str(lockfile)]) == 2


def test_python_dash_m_runs() -> None:
    env = dict(os.environ)
    root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(root / "src")

    result = subprocess.run(
        [sys.executable, "-m", "canibuild", "--version"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )

    assert result.returncode == 0
    assert __version__ in result.stdout


def test_target_follows_the_lockfiles_requires_python(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "uv.lock"
    path.write_text('version = 1\nrequires-python = "==3.9.*"\n')
    calls = install_check(monkeypatch, report(tmp_path))

    assert cli.main([str(path), "--platform", "linux-x86_64"]) == 0

    target = calls["target"]
    assert isinstance(target, Target)
    assert target.python == (3, 9)
    assert "oldest version allowed by requires-python" in capsys.readouterr().err


def test_explicit_python_outside_requires_python_warns(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "uv.lock"
    path.write_text('version = 1\nrequires-python = "==3.9.*"\n')
    calls = install_check(monkeypatch, report(tmp_path))

    assert cli.main([str(path), "--python", "3.12"]) == 0

    assert calls["target"].python == (3, 12)  # type: ignore[attr-defined]
    assert "outside this lockfile's requires-python" in capsys.readouterr().err


def test_several_lockfiles_fail_if_any_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = tmp_path / "a" / "requirements.txt"
    broken = tmp_path / "b" / "requirements.txt"
    for path in (clean, broken):
        path.parent.mkdir()
        path.write_text("")

    def fake_check(path: Path, target: Target, index: object, **kwargs: object) -> Report:
        result = Report(lockfile=str(path), target="t")
        if path == broken:
            result.findings = [finding(Severity.ERROR)]
        return result

    monkeypatch.setattr(cli, "check", fake_check)

    assert cli.main([str(clean), str(broken), "--format", "json"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert [item["lockfile"] for item in payload] == [str(clean), str(broken)]


def test_verify_calls_verify_and_prints_progress(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    result = sample(report(tmp_path), finding(Severity.ERROR))
    install_check(monkeypatch, result)
    calls: dict[str, object] = {}

    def fake_verify(items: list[tuple[Report, Target]], **kwargs: object) -> list[Report]:
        [(calls["report"], calls["target"])] = items
        calls["kwargs"] = kwargs
        progress = kwargs.get("progress")
        assert callable(progress)
        progress("building demo 1.0 to verify...")
        return [report for report, _ in items]

    monkeypatch.setattr(cli, "verify_all", fake_verify)

    assert cli.main(["--verify", str(lockfile)]) == 1
    assert calls["report"] is result
    assert calls["kwargs"]["timeout"] == 900.0  # type: ignore[index]
    assert calls["kwargs"]["jobs"] == default_jobs()  # type: ignore[index]
    assert "canibuild: building demo 1.0 to verify..." in capsys.readouterr().err


def test_refuted_finding_does_not_fail_the_run(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
) -> None:
    refuted = Finding(
        package="demo",
        version="1.0",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="m",
        verification=Verification("refuted", "built without errors"),
    )
    install_check(monkeypatch, sample(report(tmp_path), refuted))

    assert cli.main([str(lockfile)]) == 0
    assert cli.main(["--fail-on", "warning", str(lockfile)]) == 0


def test_verify_timeout_must_be_positive(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_check(monkeypatch, report(tmp_path))

    assert cli.main(["--verify", "--verify-timeout", "0", str(lockfile)]) == 2
    assert "--verify-timeout must be greater than 0" in capsys.readouterr().err


def test_json_report_is_written_next_to_text_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    lockfile = tmp_path / "requirements.txt"
    lockfile.write_text("")
    out = tmp_path / "report.json"

    def fake_check(path: Path, target: Target, index: object, **kwargs: object) -> Report:
        return Report(lockfile=str(path), target="t", findings=[finding(Severity.ERROR)])

    monkeypatch.setattr(cli, "check", fake_check)

    assert cli.main([str(lockfile), "--json-report", str(out)]) == 1
    assert "SEVERITY" in capsys.readouterr().out
    payload = json.loads(out.read_text())
    assert [item["lockfile"] for item in payload] == [str(lockfile)]


def test_verify_jobs_is_passed_on_and_must_be_positive(
    monkeypatch: pytest.MonkeyPatch,
    lockfile: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_check(monkeypatch, report(tmp_path))
    jobs: list[object] = []

    def fake_verify(items: list[tuple[Report, Target]], **kwargs: object) -> list[Report]:
        jobs.append(kwargs["jobs"])
        return [report for report, _ in items]

    monkeypatch.setattr(cli, "verify_all", fake_verify)

    assert cli.main(["--verify", "--verify-jobs", "3", str(lockfile)]) == 0
    assert jobs == [3]
    assert cli.main(["--verify", "--verify-jobs", "0", str(lockfile)]) == 2
    assert "--verify-jobs must be at least 1" in capsys.readouterr().err


def test_verify_runs_once_for_all_lockfiles(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("demo==1.0\n", encoding="utf-8")
    second.write_text("demo==1.0\n", encoding="utf-8")
    install_check(monkeypatch, report(tmp_path))
    calls: list[int] = []

    def fake_verify(items: list[tuple[Report, Target]], **kwargs: object) -> list[Report]:
        calls.append(len(items))
        return [report for report, _ in items]

    monkeypatch.setattr(cli, "verify_all", fake_verify)

    assert cli.main(["--verify", str(first), str(second)]) == 0
    assert calls == [2]
