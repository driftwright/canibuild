"""Tests for fetching direct git sources."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from canibuild.model import DirectSource, Pin
from canibuild.sources import SourceError, Sources, fetch_git, remove_tree


class FakeIndex:
    def download(self, url: str, filename: str) -> bytes:
        raise AssertionError("no downloads expected")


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

    def runner(argv: list[str], cwd: Path) -> str:
        calls.append(list(argv))
        return ""

    fetch_git("https://example.test/repo.git", "v1", tmp_path / "dest", run=runner)

    for argv in calls:
        if "fetch" in argv or "checkout" in argv:
            assert any(item.startswith("core.hooksPath=") for item in argv)
    assert not any("--recurse-submodules" in argv for argv in calls)


@GIT
def test_failed_git_fetch_leaves_no_cache_entry(tmp_path: Path) -> None:
    missing = "0" * 40
    sources = Sources(FakeIndex(), tmp_path / "cache", base=tmp_path)
    pin = Pin(
        name="demo",
        version=None,
        source="git",
        direct=DirectSource("git", str(tmp_path / "no-such-repo"), missing),
    )

    with pytest.raises(SourceError):
        sources.info(pin)
    assert not (tmp_path / "cache" / "git").exists() or not any(
        path.name.endswith(missing) for path in (tmp_path / "cache" / "git").iterdir()
    )


@GIT
def test_git_checkout_is_cached_by_commit(tmp_path: Path) -> None:
    repo, commit = make_repo(tmp_path)
    sources = Sources(FakeIndex(), tmp_path / "cache", base=tmp_path)
    pin = Pin(
        name="demo", version=None, source="git", direct=DirectSource("git", str(repo), commit)
    )

    first, _ = sources.info(pin)
    remove_tree(repo)
    second, _ = sources.info(pin)

    assert first is not None and second is not None
    assert second.setup_py is not None
    assert second.setup_py.strip() == "import pkg_resources"
    assert second.commit == commit
