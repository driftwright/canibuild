# Changelog

## 0.2.0 (2026-12-05)

- `--verify` builds each flagged sdist in a throwaway uv environment and reports, per
  finding, whether the failure is confirmed, fails differently, is refuted, or timed out,
  and whether the suggested build constraint makes it build. Refuted findings no longer
  fail the run. `--verify-timeout` limits each build (default 900 seconds).
- Several lockfiles can be checked in one run; the run fails if any of them does.
- `--json-report PATH` writes the JSON report while printing text.
- A composite GitHub Action (`uses: driftwright/canibuild@v0.2.0`) that writes the report
  to the job summary, and a pre-commit hook (`id: canibuild`).
- Example lockfiles in `examples/`, used by the integration tests.
- The summary line uses the singular for counts of one.

## 0.1.0 (2026-12-05)

First release.

- Reads `uv.lock`, `pylock.toml` and requirements files (with `-r` includes), keeping
  only the packages the target Python and platform need.
- Finds the packages with no wheel for the target, inspects their sdists without running
  them, and reports builds that will fail: `pkg_resources` with setuptools 82+, old
  setuptools-scm and pbr pins, removed setuptools APIs, `numpy.distutils`, `distutils` on
  Python 3.12+, undeclared build imports such as `torch`, and releases with nothing to
  install.
- Gives fixes for uv, uv pip, pip and Poetry, and suggests the oldest newer release that
  installs cleanly.
- Text and JSON output; exits with 1 when something will fail.
