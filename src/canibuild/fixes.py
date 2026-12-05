"""Concrete commands that make a finding go away, for each packaging tool."""

from __future__ import annotations

import re
from collections.abc import Sequence

from packaging.requirements import InvalidRequirement, Requirement

from .model import Finding, Fix


def _split(constraint: str) -> tuple[str, str]:
    try:
        requirement = Requirement(constraint)
    except InvalidRequirement:
        return constraint, ""
    return requirement.name, str(requirement.specifier)


def _upgrade_fix(package: str, version: str, tools: Sequence[str], reason: str) -> Fix:
    lines: list[str] = []
    for tool in tools:
        if tool == "uv":
            line = f"uv lock --upgrade-package '{package}>={version}'"
        elif tool in {"uv pip", "pip"}:
            line = f"{package}>={version}  # in requirements"
        elif tool == "poetry":
            line = f"poetry add '{package}>={version}'"
        else:
            continue
        if line not in lines:
            lines.append(line)
    return Fix(
        tool="any",
        summary=(
            f"Upgrade {package} to {version}, the first newer release with a wheel for this target"
            if reason == "wheel"
            else f"Upgrade {package} to {version}, the first newer release whose sdist "
            "has none of these problems"
        ),
        snippet="\n".join(lines),
    )


def _build_constraint_fixes(
    finding: Finding, constraint: str, tools: Sequence[str], lockfile: str
) -> list[Fix]:
    package = finding.package
    name, operator = _split(constraint)
    requested = set(tools)
    fixes: list[Fix] = []
    if "uv" in requested:
        fixes.append(
            Fix(
                tool="uv",
                summary=f"Constrain {name} in {package}'s build (pyproject.toml)",
                snippet=(f'[tool.uv.extra-build-dependencies]\n{package} = ["{constraint}"]'),
            )
        )
        fixes.append(
            Fix(
                tool="uv",
                summary="Or constrain it for every build (pyproject.toml)",
                snippet=(f'[tool.uv]\nbuild-constraint-dependencies = ["{constraint}"]'),
            )
        )
    if "uv pip" in requested:
        fixes.append(
            Fix(
                tool="uv pip",
                summary="Pass a build constraints file",
                snippet=(
                    f"echo '{constraint}' > build-constraints.txt\n"
                    f"uv pip install -b build-constraints.txt -r {lockfile}"
                ),
            )
        )
    if "pip" in requested:
        fixes.append(
            Fix(
                tool="pip",
                summary="Pass a build constraints file (pip 25.3+)",
                snippet=(
                    f"echo '{constraint}' > build-constraints.txt\n"
                    "pip install --build-constraint build-constraints.txt "
                    f"-r {lockfile}"
                ),
            )
        )
        fixes.append(
            Fix(
                tool="pip",
                summary=(
                    "pip older than 25.3: use PIP_CONSTRAINT (ignored for builds since pip 26.2)"
                ),
                snippet=(
                    f"echo '{constraint}' > build-constraints.txt\n"
                    f"PIP_CONSTRAINT=build-constraints.txt pip install -r {lockfile}"
                ),
            )
        )
    if "poetry" in requested:
        fixes.append(
            Fix(
                tool="poetry",
                summary=(
                    f"Constrain {name} in {package}'s build "
                    "(Poetry 2.3+, pyproject.toml), then poetry lock"
                ),
                snippet=(
                    f'[tool.poetry.build-constraints]\n{package} = {{ {name} = "{operator}" }}'
                ),
            )
        )
    return fixes


def _missing_requirement_fixes(finding: Finding, missing: str, tools: Sequence[str]) -> list[Fix]:
    package = finding.package
    version = finding.version or ""
    requested = set(tools)
    fixes: list[Fix] = []
    if "uv" in requested:
        fixes.append(
            Fix(
                tool="uv",
                summary=f"Add {missing} to {package}'s build (pyproject.toml)",
                snippet=(f'[tool.uv.extra-build-dependencies]\n{package} = ["{missing}"]'),
            )
        )
    for tool, command in (("pip", "pip install"), ("uv pip", "uv pip install")):
        if tool in requested:
            fixes.append(
                Fix(
                    tool=tool,
                    summary=f"Install {missing} first and build without isolation",
                    snippet=(
                        f"{command} {missing} && "
                        f"{command} --no-build-isolation {package}=={version}"
                    ),
                )
            )
    return fixes


def fixes_for(
    finding: Finding,
    *,
    upgrade_to: str | None,
    tools: Sequence[str],
    lockfile: str = "requirements.txt",
    upgrade_reason: str = "wheel",
) -> tuple[Fix, ...]:
    """Return the fixes to show for one finding, upgrade first when relevant."""

    fixes: list[Fix] = []
    if upgrade_to is not None:
        if finding.via:
            version = finding.version or finding.package
            fixes.append(
                Fix(
                    tool="any",
                    summary=(
                        f"{finding.package} {upgrade_to} would install cleanly, but "
                        f"{finding.via} pins {finding.package}=={version}"
                    ),
                    snippet="",
                )
            )
        else:
            fixes.append(_upgrade_fix(finding.package, upgrade_to, tools, upgrade_reason))
    if finding.rule == "no-build":
        fixes.append(
            Fix(
                tool="any",
                summary=f"Allow building {finding.package} from source",
                snippet=f"remove {finding.package} from no-build / --only-binary",
            )
        )
        return tuple(fixes)
    if finding.rule == "c-api-removed":
        match = re.search(r"calls (\w+)", finding.message)
        symbol = match.group(1) if match is not None else "the removed C API"
        fixes.append(
            Fix(
                tool="any",
                summary=(
                    "Use a Python version before 3.15 for this package, or a release "
                    f"that no longer calls {symbol}"
                ),
                snippet="",
            )
        )
        return tuple(fixes)
    if finding.rule == "free-threading-limited-api":
        fixes.append(
            Fix(
                tool="any",
                summary=(
                    "Use the regular (GIL) build of Python for this package, or "
                    "Python 3.15t, where the limited API works"
                ),
                snippet="",
            )
        )
        return tuple(fixes)
    if finding.build_constraint is not None:
        fixes.extend(_build_constraint_fixes(finding, finding.build_constraint, tools, lockfile))
    if finding.missing_requirement is not None:
        fixes.extend(_missing_requirement_fixes(finding, finding.missing_requirement, tools))
    return tuple(fixes)
