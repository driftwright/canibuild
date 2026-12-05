"""Tests for fetching direct git sources."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from canibuild.sources import fetch_git

GIT = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "setup.py").write_text("import pkg_resources\n")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)

    git("init", "-q")
    git("add", ".")
    git("-c", "user.email=test@example.test", "-c", "user.name=test", "commit", "-qm", "init")
    git("tag", "v1")
    return repo, git("rev-parse", "HEAD").stdout.strip()


@GIT
def test_fetch_git_by_commit_and_tag(tmp_path: Path) -> None:
    repo, commit = make_repo(tmp_path)

    for revision in (commit, "v1"):
        dest = tmp_path / f"checkout-{revision[:6]}"
        assert fetch_git(str(repo), revision, dest) == commit
        assert (dest / "setup.py").read_text() == "import pkg_resources\n"


def test_fetch_git_disables_hooks(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def runner(argv: list[str], cwd: Path) -> None:
        calls.append(list(argv))

    fetch_git("https://example.test/repo.git", "v1", tmp_path / "dest", run=runner)

    for argv in calls:
        if "fetch" in argv or "checkout" in argv:
            assert any(item.startswith("core.hooksPath=") for item in argv)
    assert not any("--recurse-submodules" in argv for argv in calls)
