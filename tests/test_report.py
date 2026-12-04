"""Tests for the text report."""

from __future__ import annotations

from canibuild.model import Finding, Report, Severity
from canibuild.report import render_text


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
