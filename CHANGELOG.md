# Changelog

## Unreleased

## 0.9.10 (2026-12-05)

- Poetry 1.0 locks store a singular `marker` field; it is now applied the same way as
  the later `markers` field, so Windows-only pins such as eventgen's `pywin32==228`
  are no longer reported on linux or macOS.
- When a Poetry lock entry has no marker, a package whose files are all wheels for
  another OS, with no sdist, is skipped on the current target instead of being
  reported as `no-installable-file`. A matching wheel on that OS is still checked,
  and a requirements or `uv.lock` pin without a marker is still reported.


## 0.9.9 (2026-12-05)

- `c-api-removed` also flags the `PyArena` type, removed from the public C API in
  3.10, and `PyFutureFeatures`, removed in 3.13. When several removed symbols are
  present, the finding cites a type in a header first and lists the others, so
  `--verify` matches the first compiler error. typed-ast 1.4.1 was
  `fails-differently` on 3.15 because it failed on `PyArena`, not the cited
  `PyImport_ImportModuleNoBlock`; 1.5.4 failed on `PyFutureFeatures`. A vendored
  `typedef` still counts as the package providing the name.
- `free-threading-limited-api` also reports a `bdist_wheel.get_tag()` that
  hard-codes an `abi3` tag even when the limited API is skipped on the
  free-threaded build. That finding also applies on 3.15t, where `abi3` is still
  not installable (`abi3t` is). tree-sitter 0.25-era sdists compiled on 3.14t and
  then failed to install the `cp310-abi3` wheel; `--verify` confirms that against
  "is not compatible with the current Python".

## 0.9.8 (2026-12-05)

- An import inside an `except` block is a warning, like an import inside a function,
  instead of an error. cryptography 38.0.1 only imports `pkg_resources` after `setup()`
  fails, to print debug assistance, so a fresh build was a false error.

## 0.9.7 (2026-12-05)

- When a lockfile lists an sdist or wheel by filename only, as `poetry.lock` does,
  the download URL is taken from the index. Packages that needed a source build
  were previously left as `not-checked` with "no download URL".

## 0.9.6 (2026-12-05)

- `poetry.lock` is a first-class input, alongside `uv.lock`, `pylock.toml` and
  requirements files. Lock versions 1.x and 2.x are supported. Git, directory,
  file and URL sources, package markers (including 2.1 per-group marker tables)
  and `python-versions` are handled; `content-hash` is not verified. The GitHub
  Action and pre-commit hook discover `poetry.lock` by default, and findings
  from a Poetry lock get Poetry fixes.
- Exact pins declared only in `[tool.poetry.dependencies]` are followed with
  the same one-level `via` rules as `[project].dependencies`. A bare Poetry
  version is a caret range, not an exact pin.

## 0.9.5 (2026-12-05)

- When the index omits `Requires-Dist`, exact pins are read from the chosen
  wheel's METADATA, and only then from the sdist. A wheel-only or wheel-preferred
  parent no longer stays silent just because the index did not list its pins.

## 0.9.4 (2026-12-05)

- Exact pins declared by a package already in the input (`Requires-Dist`,
  `install_requires`, `[project].dependencies`) are checked too, one level deep.
  Findings are attributed to the package that declared the pin, so
  `xmlmerge==1.1.4` surfaces pandas 1.3.4's build failures as coming via xmlmerge.
  Unpinned ranges and further dependencies are still not followed.


## 0.9.3 (2026-12-05)

- The sdist reader always keeps `setup.py` and `setup.cfg`, even when the
  archive lists them after the first 400 Python files. pandas 1.3.4 and 1.5.3
  were missed this way and only showed `no-wheel-for-python`.

## 0.9.2 (2026-12-05)

- `--verify` prefers a later `error:` line in the backend output over a
  leading help line, so matplotlib 3.8.1 reports the failed qhull download
  instead of "Edit mplsetup.cfg to change the build options".
- `c-api-removed` now evaluates a simple `#elif` / `#else` chain of
  `PY_VERSION_HEX` comparisons, and simple `PY_MAJOR_VERSION` /
  `PY_MINOR_VERSION` comparisons, with the same whole-target-minor rule as
  `#if PY_VERSION_HEX`. Unknown or mixed conditions are still left alone.

## 0.9.1 (2026-12-05)

- `--verify` reports the backend's own error instead of uv's "Failed to build" or
  "Failed to download and build" summary: a TOML parse error (tokenizers 0.15.2 and
  0.20.3), a pkg-config line (av 13.1.0, which also gets a hint for `libavformat-dev`),
  or maturin/Cargo's `Caused by` (hf-xet 1.1.2 and 1.2.0, whose logs only showed
  maturin exiting 1). Temporary uv sdist paths are stripped so the reason fits.
- When a package ignores a Cython compile error and installs without its compiled
  modules, `builds-without-extension` includes the diagnostic, such as zeroconf
  0.149.16's `src/zeroconf/_cache.py:325:4: Signature not compatible with previous
  declaration`, and a hint that the failure was swallowed.

## 0.9.0 (2026-12-05)

- A loop over literal `Extension(...).sources` is followed, including inside
  `build_ext.finalize_options`, so `pkg_resources` imported only to cythonize
  missing `.c` files is ignored when the sdist already ships them. uvloop 0.22.1
  and asyncpg 0.29.0 were false warnings for this.
- On Python 3.12+, a setuptools pin older than 60 is reported as `distutils`,
  even when setup.py does not import it. setuptools 60 made the vendored copy
  the default after the standard library removed distutils. opencv-python
  4.8.0.74 pins `setuptools==59.2.0` and fails an isolated build this way.
- `c-api-removed` also flags unguarded `_PyInterpreterState_Get` from Python
  3.13, when it left the public C API
  ([gh-106320](https://github.com/python/cpython/issues/106320)). The
  `_PyInterpreterState_GET` macro is not flagged. A simple `#if PY_VERSION_HEX`
  comparison that holds for the whole target minor is treated as live, so
  psycopg2-binary 2.9.9's call under `>= 0x03080000` is reported on 3.13 and
  later, including 3.14t.

## 0.8.0 (2026-12-05)

- Hints for libraries a build checks for before compiling, when the message is
  unambiguous: Pillow's optional lcms2, FreeType, libwebp and libavif and its required
  zlib and libjpeg, and psycopg2's missing `pg_config`.
- The file lists `--verify` reads from wheels are cached on disk (`wheel-files/` in the
  cache directory), so repeated runs don't fetch them again.
- A failed build's detail includes an exception's message when it is on the next line,
  such as Pillow's `RequiredDependencyException`, instead of uv's "Failed to build".
- A Cargo build-script failure includes the script's own error, for example PyO3
  rejecting a Python newer than it supports, instead of only "failed to run custom
  build command".
- The setup.py path check follows `sys.path` inserts of directories held in a
  variable, such as grpcio's `PYTHON_STEM = os.path.join("src", "python", "grpcio")`
  then `sys.path.insert(0, os.path.abspath(PYTHON_STEM))`. That removes grpcio 1.71.0's
  false `missing-build-requires` findings.
- `--verify` prefers the compiler's error when a finding fails differently, and skips
  setuptools' `error: Command ['cc', ...]` line so a later compiler error is shown.
- `setuptools-test-command` is a warning, not an error. setuptools 72 disabled the
  test command, but setuptools 84 still ships the module, so a PEP 517 install of
  SQLAlchemy 1.4.50 still succeeds.

## 0.7.0 (2026-12-05)

- `--verify` compares a successful source build with the release's closest compiled
  wheel for this machine (read with HTTP range requests, so only its file list is
  downloaded) and reports `builds-without-extension` when extension modules are missing,
  not only when all of them are. Pillow 11.0.0 on 3.15 without lcms2 now shows
  `PIL._imagingcms` missing instead of `builds`.
- A verified build that fails or drops an extension because a well-known header is
  missing (`yaml.h`, `ffi.h`, `zlib.h`, `libpq-fe.h`, `jpeglib.h`, `ft2build.h`,
  `openssl/`, `libxml/`, `libxslt/`) gets a `hint` naming the system package for apt,
  dnf and apk, or Homebrew on macOS. JSON reports have a `hint` field.
- With several lockfiles, `--verify` uses one build pool and builds a package once when
  more than one lockfile pins it at the same version or source for the same target.

## 0.6.0 (2026-12-05)

- `--verify` reports `builds-without-extension` when a `no-wheel-for-python` package
  builds but installs with no compiled modules, while its wheels for other Pythons have
  them. The detail gives the build's reason when it printed one, such as PyYAML 6.0.1's
  `fatal error: yaml.h: No such file or directory` and "falling back to pure Python".
- The setup.py branch check follows paths built from the script's own location:
  `HERE = os.path.dirname(os.path.abspath(__file__))`, `os.path.join(HERE, ...)`,
  `Path(__file__).parent / ...`, and `.exists()`, `.is_file()`, `.is_dir()` on them, so
  an import behind such a check is ignored when the build can't reach it.
- `--verify` runs builds in parallel: `--verify-jobs N`, by default half the CPUs and at
  most 4. Output stays in the report's order. The action has a `verify-jobs` input.

## 0.5.0 (2026-12-05)

- `--verify` builds packages with a `no-wheel-for-python` warning on the target Python
  and reports `builds`, or `fails` with the first error the build printed; a failing
  build becomes an error. The summary line says how many of these builds worked.
- setup.py imports in branches a pip/uv build never takes are no longer reported: tests
  on `sys.argv` for commands other than the build backend's, helpers such as pygame's
  `consume_arg`, and checks for files missing from the sdist. This removes the false
  Cython and msilib findings for pygame 2.6.1.
- CI runs the tests on Python 3.14t and 3.15, and builds an example on both with
  `--verify`.

## 0.4.0 (2026-12-05)

- Free-threaded targets: `--python 3.14t` (or `cp314t`, or the running free-threaded
  interpreter) matches `cp314t` wheels and no longer counts `abi3` wheels, which don't
  install there; on 3.15t `abi3t` wheels (PEP 803) count. `--verify` builds with the
  free-threaded interpreter.
- New `no-wheel-for-python` warning: the release has compiled wheels, but none for the
  target (for example wheels up to `cp313` when checking 3.15 or 3.14t), so pip/uv will
  build it from the sdist. When the build also has a real problem, the other wheels are
  noted on that finding. Upgrades suggested for it must have a matching wheel.
- New `c-api-removed` rule for Python 3.15+: unguarded calls in C/C++ sources to the
  functions What's New in Python 3.15 lists as removed (`PyWeakref_GetObject`,
  `PyImport_ImportModuleNoBlock`, `Py_GetPrefix` and others).
- New `free-threading-limited-api` rule for 3.13t and 3.14t: builds that enable the
  limited C API, which those interpreters reject.
- `--verify` recognises the compiler and setuptools errors for both new rules.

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
