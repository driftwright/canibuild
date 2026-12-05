# Changelog

## 0.3.0 (2026-12-05)

- Git, path and URL dependencies are now checked instead of listed as not checked.
  Git sources are fetched at the locked commit (shallow, hooks disabled, no submodules)
  and cached by commit; local directories and archives are read in place; URL sdists are
  downloaded and wheel URLs are matched against the target. Package code is never run.
  Findings say where the code came from, and `--verify` builds them from the same
  reference.
- no-binary and no-build settings are honoured: from `[tool.uv]`, `[tool.uv.pip]`,
  `uv.toml`, requirements-file `--no-binary` / `--only-binary` lines, and the new
  `--no-binary` / `--no-build` options. A package that needs a build while builds are
  forbidden is reported with the new `no-build` rule. The report shows the settings in
  effect. The GitHub Action has matching `no-binary` and `no-build` inputs.
- `--verify` retries a confirmed missing build requirement with it added through uv's
  `extra-build-dependencies`, and shows the next error when the build still fails.
- `--verify` explains why it skipped a foreign target platform.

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
