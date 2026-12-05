"""Tests for the PyPI JSON client."""

from __future__ import annotations

import json
from pathlib import Path

from packaging.version import Version

from canibuild.pypi import FetchError, Index, default_cache_dir

BASE = "https://example.test/pypi"


def file_record(
    filename: str,
    *,
    packagetype: str = "sdist",
    yanked: bool = False,
    requires_python: str | None = None,
) -> dict[str, object]:
    return {
        "filename": filename,
        "url": f"https://files.test/{filename}",
        "packagetype": packagetype,
        "yanked": yanked,
        "requires_python": requires_python,
    }


def release_response(releases: dict[str, list[dict[str, object]]]) -> bytes:
    return json.dumps({"releases": releases}).encode()


class FakeFetcher:
    def __init__(self, responses: dict[str, bytes]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        try:
            return self.responses[url]
        except KeyError:
            raise FetchError(f"{url}: HTTP 404") from None


def test_releases_parses_files_and_memoizes() -> None:
    fetch = FakeFetcher(
        {
            f"{BASE}/demo/json": release_response(
                {
                    "1.0": [
                        file_record("demo-1.0.tar.gz", requires_python=">=3.8"),
                        file_record("demo-1.0-py3-none-any.whl", packagetype="bdist_wheel"),
                    ],
                    "2.0": [],
                }
            )
        }
    )
    index = Index(fetch=fetch, base_url=BASE)

    releases = index.releases("Demo")

    assert list(releases) == ["1.0", "2.0"]
    assert releases["1.0"][0].filename == "demo-1.0.tar.gz"
    assert releases["1.0"][0].requires_python == ">=3.8"
    assert releases["1.0"][1].packagetype == "bdist_wheel"
    assert index.releases("demo") is releases
    assert fetch.calls == [f"{BASE}/demo/json"]


def test_releases_returns_empty_on_404() -> None:
    index = Index(fetch=FakeFetcher({}), base_url=BASE)

    assert index.releases("missing") == {}


def test_versions_skips_yanked_empty_invalid_and_prereleases() -> None:
    fetch = FakeFetcher(
        {
            f"{BASE}/demo/json": release_response(
                {
                    "1.0": [file_record("demo-1.0.tar.gz")],
                    "1.1rc1": [file_record("demo-1.1rc1.tar.gz")],
                    "2.0": [file_record("demo-2.0.tar.gz", yanked=True)],
                    "3.0": [],
                    "not-a-version": [file_record("demo-bad.tar.gz")],
                }
            )
        }
    )
    index = Index(fetch=fetch, base_url=BASE)

    assert index.versions("demo") == [Version("1.0")]
    assert index.versions("demo", include_prereleases=True) == [
        Version("1.1rc1"),
        Version("1.0"),
    ]


def test_release_files_falls_back_to_version_endpoint() -> None:
    fetch = FakeFetcher(
        {
            f"{BASE}/demo/json": release_response({"1.0": []}),
            f"{BASE}/demo/2.0/json": json.dumps(
                {"urls": [file_record("demo-2.0.tar.gz")]}
            ).encode(),
        }
    )
    index = Index(fetch=fetch, base_url=BASE)

    files = index.release_files("demo", "2.0")

    assert [item.filename for item in files] == ["demo-2.0.tar.gz"]
    assert fetch.calls[-1] == f"{BASE}/demo/2.0/json"
    assert index.release_files("demo", "3.0") == []


def test_download_caches_to_disk(tmp_path: Path) -> None:
    fetch = FakeFetcher({"https://files.test/demo-1.0.tar.gz": b"archive"})
    index = Index(fetch=fetch, cache_dir=tmp_path, base_url=BASE)

    assert index.download("https://files.test/demo-1.0.tar.gz", "demo-1.0.tar.gz") == b"archive"
    assert index.download("https://files.test/demo-1.0.tar.gz", "demo-1.0.tar.gz") == b"archive"

    assert fetch.calls == ["https://files.test/demo-1.0.tar.gz"]
    assert (tmp_path / "files" / "demo-1.0.tar.gz").read_bytes() == b"archive"


def test_default_cache_dir_honours_environment(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("CANIBUILD_CACHE_DIR", str(tmp_path))  # type: ignore[attr-defined]

    assert default_cache_dir() == tmp_path


def test_release_requires_reads_and_memoizes_requires_dist() -> None:
    fetch = FakeFetcher(
        {
            f"{BASE}/xmlmerge/1.1.4/json": json.dumps(
                {"info": {"requires_dist": ["pandas (==1.3.4)"]}}
            ).encode(),
        }
    )
    index = Index(fetch=fetch, base_url=BASE)

    assert index.release_requires("XMLMerge", "1.1.4") == ("pandas (==1.3.4)",)
    assert index.release_requires("xmlmerge", "1.1.4") == ("pandas (==1.3.4)",)
    assert fetch.calls == [f"{BASE}/xmlmerge/1.1.4/json"]


def test_release_requires_none_on_missing_or_unreadable() -> None:
    fetch = FakeFetcher({f"{BASE}/demo/1.0/json": b"not-json"})
    index = Index(fetch=fetch, base_url=BASE)

    assert index.release_requires("missing", "1.0") is None
    assert index.release_requires("demo", "1.0") is None


def test_release_requires_empty_tuple_when_no_dependencies() -> None:
    fetch = FakeFetcher(
        {f"{BASE}/demo/1.0/json": json.dumps({"info": {"requires_dist": []}}).encode()}
    )
    index = Index(fetch=fetch, base_url=BASE)

    assert index.release_requires("demo", "1.0") == ()
