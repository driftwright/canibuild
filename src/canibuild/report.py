"""Render a check report as text or JSON."""

from __future__ import annotations

import json
import re

from . import __version__
from .model import Finding, Report, Severity

_HEADER = ("SEVERITY", "PACKAGE", "VERSION", "RULE", "PROBLEM")


def _label(finding: Finding) -> str:
    version = finding.version or ""
    label = f"{finding.package} {version}".strip()
    if finding.via:
        label += f" (via {finding.via})"
    return label


def _table(findings: list[Finding]) -> list[str]:
    rows = [
        (
            finding.severity.value.upper(),
            finding.package,
            finding.version or "",
            finding.rule,
            finding.message,
        )
        for finding in findings
    ]
    widths = [
        max([len(_HEADER[index])] + [len(row[index]) for row in rows])
        for index in range(len(_HEADER))
    ]

    def format_row(row: tuple[str, ...]) -> str:
        cells = [row[index].ljust(widths[index]) for index in range(len(row) - 1)]
        return "  ".join(cells + [row[-1]]).rstrip()

    return [format_row(_HEADER)] + [format_row(row) for row in rows]


_LOCATION = re.compile(r"^[\w./-]+(?::\d+)?: ")


def render_text(report: Report, *, verbose: bool = False) -> str:
    """Render the human-readable report."""

    errors = [f for f in report.findings if f.severity is Severity.ERROR]
    warnings = [f for f in report.findings if f.severity is Severity.WARNING]
    problems = [f for f in report.findings if f.severity is not Severity.INFO]
    infos = [f for f in report.findings if f.severity is Severity.INFO]
    builds = report.builds_from_source
    checked = report.checked + builds
    confirmed = sum(
        1
        for finding in report.findings
        if finding.verification is not None and finding.verification.status == "confirmed"
    )

    summary = (
        f"{checked} {'package' if checked == 1 else 'packages'} checked, "
        f"{builds} {'builds' if builds == 1 else 'build'} from source, "
        f"{len(errors)} will fail, {len(warnings)} may fail"
    )
    if confirmed:
        summary += f", {confirmed} confirmed by a real build"
    tried = [
        finding.verification.status
        for finding in report.findings
        if finding.verification is not None
        and finding.verification.status in {"builds", "builds-without-extension", "fails"}
    ]
    if tried:
        built = tried.count("builds")
        noun = "build" if len(tried) == 1 else "builds"
        summary += f", {built} of {len(tried)} source {noun} worked"
        partial = tried.count("builds-without-extension")
        if partial:
            summary += f", {partial} built with compiled modules missing"

    lines = [
        f"canibuild: {report.lockfile} for {report.target}",
        summary,
    ]
    if report.policy:
        lines.append(f"build settings: {report.policy}")

    if problems or (verbose and infos):
        lines.append("")
        lines.extend(_table(problems + (infos if verbose else [])))

    for finding in problems:
        lines.append("")
        lines.append(f"{_label(finding)}: {finding.message}")
        for evidence in finding.evidence:
            prefix = "at" if _LOCATION.match(evidence) else "note:"
            lines.append(f"  {prefix} {evidence}")
        if finding.verification is not None:
            verification = finding.verification
            lines.append(f"  verified: {verification.status} ({verification.detail})")
            if verification.hint:
                lines.append(f"  hint: {verification.hint}")
            if verification.fix_builds is not None and verification.fix:
                outcome = "builds" if verification.fix_builds else "still fails"
                if not verification.fix_builds and verification.fix_detail:
                    outcome += f" ({verification.fix_detail})"
                lines.append(f"  with {verification.fix}: {outcome}")
        for fix in finding.fixes:
            lines.append(f"  fix ({fix.tool}): {fix.summary}")
            for snippet_line in fix.snippet.splitlines():
                lines.append(f"      {snippet_line}")

    if infos and not verbose:
        failing = {(f.package, f.version) for f in problems}
        native = {(f.package, f.version) for f in infos if f.rule == "native-extension"}
        clean: list[str] = []
        for finding in infos:
            key = (finding.package, finding.version)
            if key in failing:
                continue
            label = _label(finding) + (" (compiles native code)" if key in native else "")
            if label not in clean:
                clean.append(label)
        if clean:
            lines.append("")
            lines.append("Builds from source with no known problem: " + ", ".join(clean))

    if report.skipped:
        lines.append("")
        if verbose:
            lines.append(f"Not checked: {len(report.skipped)}")
            lines.extend(f"  {entry}" for entry in report.skipped)
        else:
            lines.append(f"Not checked: {len(report.skipped)} ({', '.join(report.skipped)})")

    if not problems:
        lines.append("")
        lines.append("No build failures found.")

    return "\n".join(lines)


def render_json(report: Report) -> str:
    """Render the machine-readable report."""

    errors = sum(1 for finding in report.findings if finding.severity is Severity.ERROR)
    warnings = sum(1 for finding in report.findings if finding.severity is Severity.WARNING)
    payload = {
        "canibuild": __version__,
        "lockfile": report.lockfile,
        "target": report.target,
        "build_settings": report.policy,
        "summary": {
            "packages": report.checked + report.builds_from_source,
            "checked": report.checked,
            "builds_from_source": report.builds_from_source,
            "errors": errors,
            "warnings": warnings,
        },
        "findings": [
            {
                "package": finding.package,
                "version": finding.version,
                "severity": finding.severity.value,
                "rule": finding.rule,
                "message": finding.message,
                "evidence": list(finding.evidence),
                "build_constraint": finding.build_constraint,
                "missing_requirement": finding.missing_requirement,
                "source": finding.source,
                "via": finding.via,
                "verification": (
                    {
                        "status": finding.verification.status,
                        "detail": finding.verification.detail,
                        "fix_builds": finding.verification.fix_builds,
                        "fix": finding.verification.fix,
                        "fix_detail": finding.verification.fix_detail,
                        "hint": finding.verification.hint,
                    }
                    if finding.verification is not None
                    else None
                ),
                "fixes": [
                    {
                        "tool": fix.tool,
                        "summary": fix.summary,
                        "snippet": fix.snippet,
                    }
                    for fix in finding.fixes
                ],
            }
            for finding in report.findings
        ],
        "skipped": list(report.skipped),
    }
    return json.dumps(payload, indent=2)
