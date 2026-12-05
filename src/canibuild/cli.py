"""Command-line interface for canibuild."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name

from . import __version__, lockfiles
from .check import check
from .model import BuildPolicy, Report, Severity
from .pypi import Index, default_cache_dir
from .report import render_json, render_text
from .target import Target
from .verify import default_jobs, verify_all
from .wheels import index_reference

_TOOL_NAMES = {"uv": "uv", "uv-pip": "uv pip", "pip": "pip", "poetry": "poetry"}
_ALL_TOOLS = ("uv", "uv pip", "pip", "poetry")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="canibuild",
        description="Check a lockfile for dependencies that will fail to build.",
    )
    parser.add_argument("lockfiles", nargs="*", metavar="LOCKFILE")
    parser.add_argument(
        "--python",
        metavar="X.Y",
        help="target Python, such as 3.13, 3.15 or 3.14t (free-threaded)",
    )
    parser.add_argument("--platform", metavar="P")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument("--fail-on", choices=["error", "warning", "never"], default="error")
    parser.add_argument(
        "--tool",
        action="append",
        choices=["uv", "uv-pip", "pip", "poetry", "all"],
        help="tool to write fixes for (repeatable)",
    )
    parser.add_argument("--cache-dir", metavar="DIR")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--jobs", type=int, default=8, metavar="N")
    parser.add_argument(
        "--no-binary",
        action="append",
        metavar="PKGS",
        help="force these packages to build from source (comma-separated names or :all:)",
    )
    parser.add_argument(
        "--no-build",
        action="append",
        metavar="PKGS",
        help="forbid building these packages (comma-separated names or :all:)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help=(
            "build each package with a finding using uv and record the result; "
            "a finding the build refutes no longer counts toward --fail-on"
        ),
    )
    parser.add_argument("--verify-timeout", type=float, default=900.0, metavar="SECONDS")
    parser.add_argument(
        "--verify-jobs",
        type=int,
        default=default_jobs(),
        metavar="N",
        help=f"builds to run at once with --verify (default: {default_jobs()} on this machine)",
    )
    parser.add_argument(
        "--json-report",
        metavar="PATH",
        help="also write the JSON report (a list with one entry per lockfile) to PATH",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--version", action="version", version=f"canibuild {__version__}")
    return parser


def _tools(values: Sequence[str] | None) -> tuple[str, ...] | None:
    if not values:
        return None
    result: list[str] = []
    for value in values:
        names = _ALL_TOOLS if value == "all" else (_TOOL_NAMES[value],)
        for name in names:
            if name not in result:
                result.append(name)
    return tuple(result)


def _cli_policy(no_binary: Sequence[str] | None, no_build: Sequence[str] | None) -> BuildPolicy:
    """Build the policy requested by repeated --no-binary / --no-build flags."""
    binary_all = False
    binary: set[str] = set()
    build_all = False
    build: set[str] = set()

    def apply(option: str, value: str) -> None:
        nonlocal binary_all, build_all
        for item in value.split(","):
            name = item.strip()
            if not name:
                continue
            lowered = name.lower()
            if option == "--no-binary":
                if lowered == ":all:":
                    binary_all = True
                elif lowered == ":none:":
                    binary_all = False
                    binary.clear()
                else:
                    key = str(canonicalize_name(name))
                    binary.add(key)
                    build.discard(key)
            else:
                if lowered == ":all:":
                    build_all = True
                elif lowered == ":none:":
                    build_all = False
                    build.clear()
                else:
                    key = str(canonicalize_name(name))
                    build.add(key)
                    binary.discard(key)

    for value in no_binary or ():
        apply("--no-binary", value)
    for value in no_build or ():
        apply("--no-build", value)

    origins: list[str] = []
    if no_binary:
        origins.append("--no-binary")
    if no_build:
        origins.append("--no-build")
    return BuildPolicy(
        no_binary_all=binary_all,
        no_binary=frozenset(binary),
        no_build_all=build_all,
        no_build=frozenset(build),
        origins=tuple(origins),
    )


def _failed(report: Report, fail_on: str) -> bool:
    if fail_on == "never":
        return False
    threshold = Severity.ERROR if fail_on == "error" else Severity.WARNING
    return any(
        finding.severity.rank >= threshold.rank
        and not (finding.verification is not None and finding.verification.status == "refuted")
        for finding in report.findings
    )


def _within_requires_python(path: Path, target: Target, *, explicit: bool) -> Target:
    """Keep the target inside the lockfile's requires-python.

    uv only records wheels for the Python versions a project supports, so checking
    another version would report every compiled package as a source build.
    """
    spec_text = lockfiles.requires_python(path)
    if not spec_text:
        return target
    try:
        spec = SpecifierSet(spec_text)
    except InvalidSpecifier:
        return target
    if spec.contains(target.python_full, prereleases=True):
        return target
    if explicit:
        print(
            f"canibuild: warning: Python {target.python_full} is outside this lockfile's "
            f"requires-python ({spec_text})",
            file=sys.stderr,
        )
        return target
    for minor in range(8, 20):
        if spec.contains(f"3.{minor}.0", prereleases=True):
            platform = None if target.platform == "current" else target.platform
            chosen = Target.parse(f"3.{minor}", platform)
            print(
                f"canibuild: checking for Python 3.{minor}, the oldest version allowed by "
                f"requires-python ({spec_text}); pass --python to choose another",
                file=sys.stderr,
            )
            return chosen
    return target


def _json_list(reports: list[Report]) -> str:
    return "[\n" + ",\n".join(render_json(r) for r in reports) + "\n]"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command-line interface and return an exit code."""

    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "check":
        args_list = args_list[1:]
    parser = _parser()
    try:
        args = parser.parse_args(args_list)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0

    if not args.lockfiles:
        parser.print_usage(sys.stderr)
        print(
            "canibuild: error: the following arguments are required: LOCKFILE",
            file=sys.stderr,
        )
        return 2
    if args.jobs < 1:
        print("canibuild: --jobs must be at least 1", file=sys.stderr)
        return 2
    if args.verify_jobs < 1:
        print("canibuild: --verify-jobs must be at least 1", file=sys.stderr)
        return 2
    if args.verify_timeout <= 0:
        print("canibuild: --verify-timeout must be greater than 0", file=sys.stderr)
        return 2
    try:
        base_target = Target.parse(args.python, args.platform)
    except ValueError as exc:
        print(f"canibuild: {exc}", file=sys.stderr)
        return 2
    cli_policy = _cli_policy(args.no_binary, args.no_build)

    if args.no_cache:
        cache_dir = None
    elif args.cache_dir is not None:
        cache_dir = Path(args.cache_dir)
    else:
        cache_dir = default_cache_dir()
    index = Index(cache_dir=cache_dir)

    checked: list[tuple[Report, Target]] = []
    for name in args.lockfiles:
        path = Path(name)
        if not path.is_file():
            print(f"canibuild: {path}: no such file", file=sys.stderr)
            return 2
        try:
            policy = lockfiles.build_policy(path).merge(cli_policy)
            target = _within_requires_python(path, base_target, explicit=args.python is not None)
            report = check(
                path,
                target,
                index,
                tools=_tools(args.tool),
                jobs=args.jobs,
                policy=policy,
            )
        except lockfiles.LockfileError as exc:
            print(f"canibuild: {exc}", file=sys.stderr)
            return 2
        checked.append((report, target))

    if args.verify:
        # One pool for all lockfiles, so a package pinned in several is built once.
        reports = verify_all(
            checked,
            timeout=args.verify_timeout,
            jobs=args.verify_jobs,
            references=lambda target: index_reference(index, target),
            progress=lambda message: print(f"canibuild: {message}", file=sys.stderr),
        )
    else:
        reports = [report for report, _ in checked]

    if args.json_report:
        Path(args.json_report).write_text(_json_list(reports) + "\n", encoding="utf-8")
    if args.format == "json":
        print(render_json(reports[0]) if len(reports) == 1 else _json_list(reports))
    else:
        print("\n\n".join(render_text(r, verbose=args.verbose) for r in reports))
    return 1 if any(_failed(r, args.fail_on) for r in reports) else 0
