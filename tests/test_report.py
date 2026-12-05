"""Tests for the text report."""

from __future__ import annotations

import json

from canibuild.model import Finding, Report, Severity, Verification
from canibuild.report import render_json, render_text


def make(package: str, severity: Severity, rule: str, evidence: tuple[str, ...] = ()) -> Finding:
    return Finding(
        package=package,
        version="1.0",
        severity=severity,
        rule=rule,
        message="m",
        evidence=evidence,
    )


def test_clean_source_builds_are_listed_once_and_failing_ones_left_out() -> None:
    report = Report(lockfile="uv.lock", target="CPython 3.12 on linux-x86_64", builds_from_source=3)
    report.findings = [
        make("bad", Severity.ERROR, "pkg-resources", ("setup.py:1: import pkg_resources",)),
        make("bad", Severity.INFO, "native-extension"),
        make("fast", Severity.INFO, "native-extension"),
        make("fast", Severity.INFO, "builds-from-source"),
        make("plain", Severity.INFO, "builds-from-source"),
    ]

    text = render_text(report)

    assert (
        "Builds from source with no known problem: fast 1.0 (compiles native code), plain 1.0"
        in text
    )
    assert "  at setup.py:1: import pkg_resources" in text


def test_notes_are_not_shown_as_locations() -> None:
    report = Report(lockfile="r.txt", target="t", builds_from_source=1)
    report.findings = [
        make("x", Severity.ERROR, "pkg-resources", ("x is not pinned; checked 2.0",)),
    ]

    assert "  note: x is not pinned; checked 2.0" in render_text(report)


def test_verification_and_fix_result_are_shown() -> None:
    finding = make("bad", Severity.ERROR, "pkg-resources", ("setup.py:1: import pkg_resources",))
    finding = Finding(
        package=finding.package,
        version=finding.version,
        severity=finding.severity,
        rule=finding.rule,
        message=finding.message,
        evidence=finding.evidence,
        build_constraint="setuptools<82",
        verification=Verification(
            "confirmed",
            "No module named 'pkg_resources'",
            True,
            fix="setuptools<82 in the build",
        ),
    )
    report = Report(lockfile="uv.lock", target="t", findings=[finding])

    text = render_text(report)

    assert "  verified: confirmed (No module named 'pkg_resources')" in text
    assert "  with setuptools<82 in the build: builds" in text
    assert "1 confirmed by a real build" in text


def test_summary_counts_source_builds_that_worked() -> None:
    def tried(package: str, status: str) -> Finding:
        base = make(package, Severity.WARNING, "no-wheel-for-python", ())
        return Finding(
            package=base.package,
            version=base.version,
            severity=Severity.WARNING if status == "builds" else Severity.ERROR,
            rule=base.rule,
            message=base.message,
            verification=Verification(status, "detail"),
        )

    report = Report(
        lockfile="uv.lock",
        target="t",
        findings=[
            tried("a", "builds"),
            tried("b", "fails"),
            tried("c", "builds-without-extension"),
        ],
    )

    text = render_text(report)

    assert "1 of 3 source builds worked, 1 built with compiled modules missing" in text
    assert "  verified: fails (detail)" in text


def test_text_says_when_the_fix_still_fails() -> None:
    finding = Finding(
        package="bad",
        version="1.0",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="m",
        build_constraint="setuptools<82",
        verification=Verification(
            "confirmed",
            "boom",
            False,
            fix="setuptools<82 in the build",
            fix_detail="OSError: CUDA_HOME is not set",
        ),
    )
    report = Report(lockfile="uv.lock", target="t", findings=[finding])

    assert (
        "  with setuptools<82 in the build: still fails (OSError: CUDA_HOME is not set)"
        in render_text(report)
    )


def test_json_has_the_direct_source() -> None:
    finding = Finding(
        package="demo",
        version="1.0",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="m",
        source="demo @ git+https://example.test/repo.git@abc123",
    )
    report = Report(lockfile="uv.lock", target="t", findings=[finding])

    payload = json.loads(render_json(report))

    assert payload["findings"][0]["source"] == ("demo @ git+https://example.test/repo.git@abc123")


def test_build_settings_follow_the_summary_in_text() -> None:
    report = Report(
        lockfile="uv.lock",
        target="t",
        policy="no-binary: :all:; no-build: numpy (from pyproject.toml [tool.uv])",
    )

    lines = render_text(report).splitlines()

    assert lines[0] == "canibuild: uv.lock for t"
    assert lines[1].startswith("0 packages checked")
    assert lines[2] == (
        "build settings: no-binary: :all:; no-build: numpy (from pyproject.toml [tool.uv])"
    )


def test_json_has_build_settings() -> None:
    report = Report(lockfile="uv.lock", target="t", policy="no-binary: :all:")

    payload = json.loads(render_json(report))

    assert payload["build_settings"] == "no-binary: :all:"


def test_json_has_verification() -> None:
    verified = Finding(
        package="bad",
        version="1.0",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="m",
        verification=Verification("confirmed", "boom", True, fix="setuptools<82 in the build"),
    )
    plain = make("other", Severity.ERROR, "pkg-resources")
    report = Report(lockfile="uv.lock", target="t", findings=[verified, plain])

    payload = json.loads(render_json(report))

    assert payload["findings"][0]["verification"] == {
        "status": "confirmed",
        "detail": "boom",
        "fix_builds": True,
        "fix": "setuptools<82 in the build",
        "fix_detail": "",
        "hint": "",
    }
    assert payload["findings"][1]["verification"] is None


def test_text_shows_the_header_hint() -> None:
    finding = Finding(
        package="pyyaml",
        version="6.0.1",
        severity=Severity.WARNING,
        rule="no-wheel-for-python",
        message="m",
        verification=Verification(
            "builds-without-extension",
            "fatal error: yaml.h: No such file or directory",
            hint="yaml.h is missing: install libyaml-dev (apt)",
        ),
    )

    text = render_text(Report(lockfile="uv.lock", target="t", findings=[finding]))

    assert "  hint: yaml.h is missing: install libyaml-dev (apt)\n" in text + "\n"


def test_via_is_in_the_text_label_and_json() -> None:
    finding = Finding(
        package="pandas",
        version="1.3.4",
        severity=Severity.ERROR,
        rule="pkg-resources",
        message="setup.py imports pkg_resources",
        evidence=("pinned by xmlmerge==1.1.4 as pandas (==1.3.4)",),
        via="xmlmerge==1.1.4",
    )
    report = Report(
        lockfile="requirements.txt",
        target="t",
        findings=[finding],
        builds_from_source=1,
    )

    text = render_text(report)
    assert "pandas 1.3.4 (via xmlmerge==1.1.4): setup.py imports pkg_resources" in text
    assert "  note: pinned by xmlmerge==1.1.4 as pandas (==1.3.4)" in text

    payload = json.loads(render_json(report))
    assert payload["findings"][0]["via"] == "xmlmerge==1.1.4"
