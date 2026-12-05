# canibuild

Find the dependencies in your lockfile that will fail to build from source, before you
run `pip install`, `uv sync` or `poetry install`. For each one, canibuild tells you why
and gives you the one-line fix for your tool.

setuptools 82 removed `pkg_resources`. Every sdist whose `setup.py` still imports it now
fails in a fresh isolated build with `ModuleNotFoundError: No module named 'pkg_resources'`,
and pinning setuptools in your own environment doesn't help, because the build gets its
own, newest setuptools. canibuild reads your lockfile, works out which packages have no
wheel for your Python and platform, opens their sdists without running them, and reports
what will break.

```console
$ pip install canibuild
$ canibuild uv.lock
```

## Example

This is the `uv.lock` of a public project ([geosp/mcp-bible](https://github.com/geosp/mcp-bible)
at `904dc66`), whose `uv sync` broke on `flatdict` 4.0.1:

```console
$ canibuild check uv.lock --python 3.12 --platform linux-x86_64
canibuild: uv.lock for CPython 3.12 on linux-x86_64
81 packages checked, 1 builds from source, 1 will fail, 0 may fail

SEVERITY  PACKAGE   VERSION  RULE           PROBLEM
ERROR     flatdict  4.0.1    pkg-resources  setup.py imports pkg_resources, which setuptools 82 removed; a fresh build gets setuptools 84.2.1

flatdict 4.0.1: setup.py imports pkg_resources, which setuptools 82 removed; a fresh build gets setuptools 84.2.1
  at setup.py:1: import pkg_resources
  fix (any): Upgrade flatdict to 4.1.0, the first newer release with a wheel for this target
      uv lock --upgrade-package 'flatdict>=4.1.0'
  fix (uv): Constrain setuptools in flatdict's build (pyproject.toml)
      [tool.uv.extra-build-dependencies]
      flatdict = ["setuptools<82"]
  fix (uv): Or constrain it for every build (pyproject.toml)
      [tool.uv]
      build-constraint-dependencies = ["setuptools<82"]

Not checked: 1 (mcp-weather: git source, not checked)
```

The run took under a second with a warm cache. It exits with status 1, so it can gate CI.

For a `requirements.txt` that pins `openai-whisper==20231117`, which has no wheels at all:

```console
$ canibuild requirements.txt --python 3.12 --platform linux-x86_64
...
openai-whisper 20231117: setup.py imports pkg_resources, which setuptools 82 removed; a fresh build gets setuptools 84.2.1
  at setup.py:5: import pkg_resources
  fix (any): Upgrade openai-whisper to 20250625, the first newer release whose sdist has none of these problems
      openai-whisper>=20250625  # in requirements
  fix (uv pip): Pass a build constraints file
      echo 'setuptools<82' > build-constraints.txt
      uv pip install -b build-constraints.txt -r requirements.txt
  fix (pip): Pass a build constraints file (pip 25.3+)
      echo 'setuptools<82' > build-constraints.txt
      pip install --build-constraint build-constraints.txt -r requirements.txt
  fix (pip): pip older than 25.3: use PIP_CONSTRAINT (ignored for builds since pip 26.2)
      echo 'setuptools<82' > build-constraints.txt
      PIP_CONSTRAINT=build-constraints.txt pip install -r requirements.txt

Builds from source with no known problem: deepspeed 0.20.2 (compiles native code), langid 1.1.6, textgrid 1.6.1
```

## What it checks

canibuild only looks at packages that will be built from source: those with no wheel
matching the target interpreter and platform. For each of them it downloads the sdist
(cached), reads `pyproject.toml`, `setup.py`, `setup.cfg` and the local modules `setup.py`
imports, and parses them with `ast`. It never runs code from a package.

| Rule | Fails when |
| --- | --- |
| `pkg-resources` | `setup.py` (or a local module it imports) imports `pkg_resources` and the build would get setuptools 82 or newer |
| `build-tool-needs-pkg-resources` | `setup_requires` or `build-system.requires` pins setuptools-scm older than 6.3 or pbr older than 7.0, which import `pkg_resources` themselves |
| `setuptools-easy-install`, `setuptools-dep-util`, `setuptools-use-2to3` | `setup.py` uses a setuptools API that was removed (in 80.3, 70 and 58) and the build gets a newer setuptools |
| `setuptools-test-command` | `setup.py` imports `setuptools.command.test`, which setuptools 72 disabled. The module still imports on setuptools 84, so the install may succeed; reported as a warning |
| `numpy-distutils` | `setup.py` imports `numpy.distutils`, which doesn't exist on Python 3.12+ or with NumPy 2 |
| `distutils` | `setup.py` imports `distutils` on Python 3.12+ and setuptools isn't in the build, or the build pins setuptools older than 60, which is the first release that provides distutils after it left the standard library |
| `missing-build-requires` | `setup.py` imports a module at top level (such as `torch` or `numpy`) that the sdist doesn't declare in `build-system.requires`, so the isolated build can't import it |
| `no-installable-file` | there is no wheel for the target and no sdist |
| `c-api-removed` | A C or C++ source uses a symbol that no longer compiles on the target: APIs [Python 3.15 removed](https://docs.python.org/3.15/whatsnew/3.15.html#removed-c-apis), such as `PyWeakref_GetObject`; `_PyInterpreterState_Get` and `PyFutureFeatures`, which [left the public C API in 3.13](https://github.com/python/cpython/issues/106320); or `PyArena`, which [left in 3.10](https://github.com/python/cpython/issues/87410). When several are present, the finding cites the type or header use first, because that is the compiler error you actually see |
| `free-threading-limited-api` | free-threaded 3.13t or 3.14t: the build enables the limited C API (`py_limited_api` in `setup.cfg` or `setup.py`, or `Py_LIMITED_API` defined in a source file or `define_macros`), which [these builds reject](https://github.com/python/cpython/issues/111506); or `bdist_wheel.get_tag()` hard-codes an `abi3` tag even when the limited API is skipped, so the wheel is built but will not install on 3.13t, 3.14t, or 3.15t |

An import inside a `try: ... except ImportError` is ignored. An import inside a function
or an `except` block is reported as a warning, since it fails only if that code runs
during the build. cryptography 38.0.1, for example, imports `pkg_resources` only to
print debug assistance after `setup()` fails. An import in a branch that a pip/uv
build never takes is ignored too: a test on `sys.argv`
for a command other than the ones setuptools' build backend runs (`egg_info`,
`dist_info`, `bdist_wheel`, `sdist`, `editable_wheel`), directly or through a helper
like pygame's `consume_arg("cython")`, or a check for a file the sdist doesn't contain
(`os.path.exists`, `glob.glob`, `Path.exists()`), followed through simple flag variables
and through paths built from the setup script's own location
(`HERE = os.path.dirname(os.path.abspath(__file__))`, `os.path.join(HERE, ...)`,
`Path(__file__).parent / ...`). pygame 2.6.1,
for example, only imports Cython when its generated C files are missing, and msilib for
`bdist_msi`. A loop over `Extension(...).sources` is followed when those paths are
literals: uvloop 0.22.1 and asyncpg 0.29.0 import `pkg_resources` only if a `.pyx`
source has no matching `.c`, so the import is ignored when the sdist already ships
the generated C (including when that loop lives in `build_ext.finalize_options`).
When a condition can't be worked out, the import is reported as before.
Packages that build from source with no known problem are listed as such, with a note
when they compile native code. When such a package has compiled wheels, just none for
the target (say, wheels up to `cp313` but not `cp315` or `cp314t`), it is reported as a
`no-wheel-for-python` warning, since the build is probably unexpected and needs a
compiler; the fix names the first newer release with a matching wheel.

### New Python versions and free-threaded builds

Pass `--python 3.15` to check a new Python before its wheels are out, and
`--python 3.14t` (or `cp314t`) for the free-threaded build. Wheel matching follows the
interpreter: `abi3` wheels don't install on free-threaded 3.13t and 3.14t, and on 3.15t
only `abi3t` wheels ([PEP 803](https://peps.python.org/pep-0803/)) do.

Two checks read the C sources of packages that would be built:

- `c-api-removed` looks for unguarded uses of C APIs that no longer compile on the
  target. That includes the functions listed under "Removed C APIs" in What's New in
  Python 3.15, `_PyInterpreterState_Get`, which Python 3.13 removed from the public
  C API ([gh-106320](https://github.com/python/cpython/issues/106320); use
  `PyInterpreterState_Get`), `PyFutureFeatures`, also gone from the public headers
  in 3.13 ([gh-117411](https://github.com/python/cpython/issues/117411)), and
  `PyArena`, which left the public headers in 3.10
  ([bpo-43244](https://github.com/python/cpython/issues/87410)). The
  `_PyInterpreterState_GET` macro is not the same name and is not flagged. With
  GCC 14+ or Clang 16+ a removed function fails with an implicit declaration error;
  a removed type fails with "unknown type name". Older compilers may build a module
  that fails on import. When more than one of these symbols is present, the finding
  cites a type in a header first, then lists the others, so the cited name matches
  the first compiler error (typed-ast 1.4.1 fails on `PyArena`, 1.5.4 on
  `PyFutureFeatures`, not on `PyImport_ImportModuleNoBlock`). Uses are skipped when
  they sit inside an `#if` on `PY_MINOR_VERSION`, `Py_LIMITED_API`,
  `PYPY_VERSION` or a Cython switch (or a macro defined from one of those), when a
  `PY_VERSION_HEX` comparison is false or cannot be decided for the whole target
  minor, when the package defines the name itself (a compat header or a vendored
  `typedef`), and under `tests/`, `docs/` and `examples/`. A comparison that holds
  on every build of the target, such as `#if PY_VERSION_HEX >= 0x03080000` on 3.13,
  is still reported. Comments and strings are ignored.
- `free-threading-limited-api` flags builds that turn on the limited API for 3.13t or
  3.14t. CPython 3.13 and 3.14 stop the compile with `#error "The limited API is not
  currently supported in the free-threaded build"`, and setuptools refuses
  `py_limited_api` there. Settings behind a `Py_GIL_DISABLED` check are not reported
  as a compile failure. If `bdist_wheel.get_tag()` in `setup.py` still hard-codes an
  `abi3` tag (and does not itself check `Py_GIL_DISABLED`), the same rule reports
  that the wheel will be tagged `abi3` and will not install on 3.13t, 3.14t, or
  3.15t (3.15t needs `abi3t`). Several tree-sitter 0.25-era sdists skip
  `Py_LIMITED_API` on the free-threaded build, compile, and then fail at install
  for this reason.

For example, `pygame==2.6.1` on 3.15 (it calls `PyWeakref_GetObject` in
`src_c/surface.c`), `psycopg2-binary==2.9.9` from 3.13 onward (it calls
`_PyInterpreterState_Get` in `psycopg/utils.c`), and `pycryptodome==3.19.0` on 3.14t
(`py-limited-api = cp35` in `setup.cfg`); `--verify` confirms these.

### Git, path and URL dependencies

Dependencies that installers fetch directly are always built from source, so canibuild
checks them with the same rules:

- **git** (`source = { git = ... }` in `uv.lock`, `[package.source] type = "git"` in
  `poetry.lock`, `vcs` in `pylock.toml`,
  `name @ git+https://...@rev` or `-e git+...` in requirements): fetched with
  `git fetch --depth 1` at the locked commit (or the branch or tag the requirement names),
  with hooks disabled and no submodules, then read like an sdist. Checkouts of a pinned
  commit are cached. When the requirement names a branch or tag, or nothing, the report
  says which commit was checked.
- **path** (`directory`, `path` and non-root `editable` sources, `./dir`, `file:` URLs):
  the local directory or archive is read in place, relative to the lockfile.
- **URL** (`source = { url = ... }`, `[package.source] type = "url"` in `poetry.lock`,
  `archive` in `pylock.toml`, `name @ https://...`):
  sdists are downloaded and read; a wheel URL is only checked against the target's tags.

Findings for these show where the code came from, and `--verify` builds them from the same
reference (`name @ git+URL@commit`), so a git build needs access to that git host.

### Forcing or forbidding source builds

Some projects build certain packages from source on purpose, or forbid source builds
entirely. canibuild reads those settings and checks accordingly:

| Setting | Where canibuild reads it | Effect |
| --- | --- | --- |
| no-binary | `[tool.uv]` `no-binary = true` / `no-binary-package = [...]` (pyproject.toml or uv.toml next to `uv.lock`); `[tool.uv.pip]` `no-binary = [...]`; `--no-binary` lines in requirements files; `--no-binary PKGS` on the command line | Wheels are ignored for those packages, so their sdists are inspected even when a wheel exists. |
| no-build | `[tool.uv]` `no-build` / `no-build-package`; `[tool.uv.pip]` `no-build` and `only-binary`; `--only-binary` lines in requirements files; `--no-build PKGS` on the command line | A package with no matching wheel is an error (`no-build`), with the first newer release that has a wheel as the fix. |

`PKGS` is a comma-separated list of names or `:all:`; requirements files also accept
`:none:`, and later lines override earlier ones as in pip. A package named explicitly in
one setting beats `:all:` in the other. The report shows the settings in effect and where
they came from:

```console
$ canibuild examples/broken/requirements.txt --python 3.12 --no-build :all:
canibuild: examples/broken/requirements.txt for CPython 3.12 on linux-x86_64
2 packages checked, 0 build from source, 1 will fail, 0 may fail
build settings: no-build: :all: (from --no-build)
```

The setuptools version a build would get is worked out from the sdist's own
`build-system.requires` (or pip's and uv's default of `setuptools>=40.8.0` when it has
none) and the setuptools releases on PyPI, so a package that already caps
`setuptools<82` isn't flagged.

### Declared pins

Packages already in the input are also checked for exact pins they declare.
`Requires-Dist` is taken from the index when it has it, otherwise from the chosen
wheel's METADATA, and only then from the sdist (`PKG-INFO`, `[project].dependencies`,
`[tool.poetry.dependencies]`, or `install_requires` in `setup.cfg` or `setup.py`).
A bare Poetry version such as `1.3.4` means `^1.3.4`, not an exact pin; only
`==` / `===` / `=` are followed. `xmlmerge==1.1.4` pins
`pandas==1.3.4`; even when xmlmerge itself has a wheel, canibuild inspects that
pandas release and reports the finding as coming via xmlmerge, not as a direct
requirement. Unpinned ranges, extras, and anything those declared packages themselves
depend on are not followed. A lockfile still gives the full tree.

## Fixes

Every finding comes with fixes for the tool that matches your lockfile (`uv.lock` gets
uv, `poetry.lock` gets Poetry, `pylock.toml` and requirements files get pip and `uv pip`).
Pass `--tool` to choose (`uv`, `uv-pip`, `pip`, `poetry` or `all`).

| Tool | Fix for a build that needs `setuptools<82` |
| --- | --- |
| uv | `[tool.uv.extra-build-dependencies]` `pkg = ["setuptools<82"]`, or `[tool.uv] build-constraint-dependencies = ["setuptools<82"]` |
| uv pip | `uv pip install -b build-constraints.txt ...` |
| pip 25.3+ | `pip install --build-constraint build-constraints.txt ...` (or `PIP_BUILD_CONSTRAINT`) |
| pip older than 25.3 | `PIP_CONSTRAINT=build-constraints.txt pip install ...` (pip 26.2 stopped applying this to builds) |
| Poetry 2.3+ | `[tool.poetry.build-constraints]` `pkg = { setuptools = "<82" }`, then `poetry lock` |

Each of these was checked against `flatdict==4.0.1` with uv 0.13, pip 26.3 and 25.1, and
Poetry 2.5: the install fails without the fix and succeeds with it. When a newer release
of the package has a wheel for your target, or an sdist without the problem, canibuild
suggests upgrading to the oldest such release first.

Note that uv's own hint for this error suggests adding `pkg_resources` to
`extra-build-dependencies`. That can't work: `pkg_resources` isn't a package on PyPI.

## Confirming a prediction with a real build

The checks above are static. `--verify` goes one step further: for every package with an
error or warning, it builds that sdist in a throwaway environment with uv
(`uv pip install --no-deps --no-binary PKG`, from PyPI only, isolated from your uv config),
and records whether the build really fails the way canibuild said. When the finding has a
build constraint such as `setuptools<82`, it builds once more with that constraint to show
whether the fix works. For a missing build requirement such as `torch`, it builds once more
with the requirement added through uv's `extra-build-dependencies`, and shows the next error
if the build still fails (for `flash-attn` that is `CUDA_HOME` not being set).

```console
$ canibuild examples/broken/requirements.txt --python 3.12 --verify --tool uv-pip
canibuild: building flatdict 4.0.1 to verify...
canibuild: examples/broken/requirements.txt for CPython 3.12 on linux-x86_64
2 packages checked, 1 builds from source, 1 will fail, 0 may fail, 1 confirmed by a real build

SEVERITY  PACKAGE   VERSION  RULE           PROBLEM
ERROR     flatdict  4.0.1    pkg-resources  setup.py imports pkg_resources, which setuptools 82 removed; a fresh build gets setuptools 84.2.1

flatdict 4.0.1: setup.py imports pkg_resources, which setuptools 82 removed; a fresh build gets setuptools 84.2.1
  at setup.py:1: import pkg_resources
  verified: confirmed (ModuleNotFoundError: No module named 'pkg_resources')
  with setuptools<82 in the build: builds
  fix (any): Upgrade flatdict to 4.1.0, the first newer release with a wheel for this target
      flatdict>=4.1.0  # in requirements
  fix (uv pip): Pass a build constraints file
      echo 'setuptools<82' > build-constraints.txt
      uv pip install -b build-constraints.txt -r requirements.txt
```

Each finding gets one of these results:

| Result | Meaning |
| --- | --- |
| `confirmed` | The build failed with the error the finding predicts. |
| `fails-differently` | The build failed, but not with that error. The first real compiler, pkg-config, Cargo or backend error is shown, not uv's 'Failed to build' summary. |
| `refuted` | The build succeeded. The finding no longer counts toward `--fail-on`. |
| `timeout` | No result within `--verify-timeout` seconds (default 900). |
| `skipped` | uv isn't installed, the target platform isn't this machine (the detail names both), or uv couldn't create an environment for the target Python. |
| `builds` | For `no-wheel-for-python`: the sdist built on the target Python. It stays a warning, since the install still needs a compiler. |
| `builds-without-extension` | For `no-wheel-for-python`: the build finished, but compiled modules are missing. canibuild compares the installed files with the release's closest wheel for this machine (same platform, newest CPython) and lists the extension modules the build left out; with no such wheel, it reports a build that installed no compiled modules at all. The build's reason is shown when it printed one, such as a missing header followed by "falling back to pure Python", or a Cython compile error the package ignored before installing the pure-Python modules. |
| `fails` | For `no-wheel-for-python`: the source build failed; the first real error it printed is shown (a compiler or pkg-config line, a TOML parse error, or maturin/Cargo's own reason), not uv's 'Failed to build' summary, and the finding becomes an error. |

For example, msgpack 1.1.0 and numpy 1.26.4 build from source on 3.15 but fail on
free-threaded 3.14t (`unknown type name '__pyx_vectorcallfunc'` and `'PyObject' has no
member named 'ob_refcnt'`). Without the libyaml and lcms2 headers on the machine,
PyYAML 6.0.1 installs as pure Python on 3.15 and Pillow 11.0.0 installs without one of
its seven extensions:

```
pillow 11.0.0: has compiled wheels for cp39, cp310, cp311, cp312, cp313, cp313t, pypy39_pp73, pypy310_pp73 but none for CPython 3.15 on linux-x86_64; pip/uv will build it from the sdist
  verified: builds-without-extension (missing 1 of the 7 compiled modules in pillow-11.0.0-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl: PIL._imagingcms)

pyyaml 6.0.1: has compiled wheels for cp36m, cp37m, cp38, cp39, cp310, cp311, cp312 but none for CPython 3.15 on linux-x86_64; pip/uv will build it from the sdist
  verified: builds-without-extension (yaml/_yaml.h:2:10: fatal error: yaml.h: No such file or directory; Error compiling module, falling back to pure Python (installed without yaml._yaml, which PyYAML-6.0.1-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl has))
  hint: yaml.h is missing: install libyaml-dev (apt), libyaml-devel (dnf) or yaml-dev (apk)
```

When the compiler reports a missing header that one well-known library provides, the
result gets a `hint` with the package to install: the apt, dnf and apk names on Linux,
the Homebrew formula on macOS. The table is deliberately small:

| Header | apt | dnf | apk | Homebrew |
| --- | --- | --- | --- | --- |
| `yaml.h` | libyaml-dev | libyaml-devel | yaml-dev | libyaml |
| `ffi.h` | libffi-dev | libffi-devel | libffi-dev | libffi |
| `zlib.h` | zlib1g-dev | zlib-devel | zlib-dev | zlib |
| `libpq-fe.h` | libpq-dev | libpq-devel | libpq-dev | libpq |
| `jpeglib.h` | libjpeg-dev | libjpeg-turbo-devel | libjpeg-turbo-dev | jpeg-turbo |
| `ft2build.h` | libfreetype-dev | freetype-devel | freetype-dev | freetype |
| `openssl/*.h` | libssl-dev | openssl-devel | openssl-dev | openssl |
| `libxml/*.h` | libxml2-dev | libxml2-devel | libxml2-dev | libxml2 |
| `libxslt/*.h`, `libexslt/*.h` | libxslt1-dev | libxslt-devel | libxslt-dev | libxslt |

Some builds look for a library before compiling and say so in their own words. Only
these exact messages get a hint:

| Message | Package (apt / dnf / apk / Homebrew) |
| --- | --- |
| Pillow: `*** LITTLECMS2 support not available` | liblcms2-dev / lcms2-devel / lcms2-dev / little-cms2 |
| Pillow: `*** FREETYPE2 support not available` | libfreetype-dev / freetype-devel / freetype-dev / freetype |
| Pillow: `*** WEBP support not available` | libwebp-dev / libwebp-devel / libwebp-dev / webp |
| Pillow: `*** LIBAVIF support not available` | libavif-dev / libavif-devel / libavif-dev / libavif |
| Pillow: `could not be found for zlib, a required dependency` | the `zlib.h` row above |
| Pillow: `could not be found for jpeg, a required dependency` | the `jpeglib.h` row above |
| psycopg2: `Error: pg_config executable not found` | libpq-dev / libpq-devel / libpq-dev / libpq (then put `$(brew --prefix libpq)/bin` on `PATH`) |

Pillow's other optional libraries (libtiff, OpenJPEG, libimagequant, raqm, XCB) don't
add an extension module of their own, so leaving them out is not reported.

Builds run in parallel, `--verify-jobs` at a time (default: half the CPUs, at most 4);
output keeps the report's order whichever build finishes first. With several lockfiles,
all their builds share that pool, and a package pinned at the same version (or source)
for the same target in more than one lockfile is built once. Large native packages
can take minutes. uv may download the target Python if it isn't installed.
Missing-file and not-checked findings are not built.

## Tested on real lockfiles

canibuild was run on 13 lockfiles from public repositories (5 `uv.lock`, 8 requirements
files). Then every sdist those lockfiles would build was actually built, in a fresh
environment with `uv pip install --no-deps`, to see which builds really fail.

- 26 packages would build from source (23 distinct package versions).
- 10 of them really fail: `flatdict` 4.0.1 (2 lockfiles), `openai-whisper` 20231117 (2)
  and 20240930 (2), `salib` 1.3.12 and `mmcv` 2.2.0 import `pkg_resources`; `flash-attn`
  2.8.3.post2 imports `torch` without declaring it; `faiss-cpu` 1.7.4 has no wheel for
  Python 3.12 and no sdist.
- canibuild reported all 10 with the right cause, and none of the 16 that built fine.
- With the suggested `setuptools<82` build constraint, all five distinct `pkg_resources`
  failures build. `jproperties` 2.1.2 built from source (its `setup_requires` pins
  setuptools-scm 3.x) is caught by `build-tool-needs-pkg-resources`, fails for real, and
  builds with the same constraint.

Running the same lockfiles with `--verify` confirmed all 9 build failures it could build
(`faiss-cpu` has nothing to build), and the `setuptools<82` constraint made all 8
`pkg_resources` cases build.

The lockfiles, their commits and the per-package results are in
[`docs/validation.md`](docs/validation.md). The same 13 lockfiles were also checked
with `--verify` on CPython 3.15.2 and 3.14.10+freethreaded; that section of the
validation notes records confirmed failures, source builds that still work, packages
that install without an optional extension, and the remaining false positives and
misses.

## Usage

```
canibuild [check] LOCKFILE... [--python X.Y] [--platform P] [--format text|json]
                              [--fail-on error|warning|never] [--tool TOOL] [--jobs N]
                              [--no-binary PKGS] [--no-build PKGS]
                              [--verify] [--verify-timeout SECONDS] [--verify-jobs N]
                              [--json-report PATH]
                              [--cache-dir DIR] [--no-cache] [-v]
```

- `LOCKFILE`: one or more of `uv.lock`, `poetry.lock`, `pylock.toml` (or `pylock.NAME.toml`),
  or a requirements file.
  Requirements files may include other files with `-r`. Unpinned requirements are checked
  at the newest release that matches and supports the target Python.
  `poetry.lock` files with `lock-version` 1.x or 2.x are supported (Poetry writes 2.1
  today). Every group is checked, including dev and optional extras. Package markers (a
  string, Poetry 1.0's singular `marker` field, or a 2.1 table of per-group markers)
  are applied when a target is given; a package is kept if any group's marker matches.
  When a Poetry entry has no marker, a package whose files are all wheels for another
  OS and that has no sdist is skipped on the current target, rather than reported as
  uninstallable. `python-versions` on a package is applied
  when it can be expressed as a PEP 440 specifier. Git, directory, file and URL sources
  are handled like the other formats; Mercurial, Subversion and Bazaar sources are listed
  as not checked. `content-hash` is not verified. Locks without a `lock-version`, or with
  version 3 or newer, are rejected.
- `--python`: the target Python, such as `3.12`, `3.15`, or `3.14t` for a free-threaded
  build. Defaults to the running interpreter, or
  to the oldest version a `uv.lock`, `poetry.lock` or `pylock.toml` allows when the running
  one is outside its `requires-python`. For `poetry.lock`, `metadata.python-versions` is
  used when it can be converted to PEP 440 (including caret and tilde constraints, but
  not unions with `||`).
- `--platform`: `linux-x86_64`, `linux-aarch64`, `musllinux-x86_64`, `musllinux-aarch64`,
  `macos-arm64`, `macos-x86_64`, `windows-amd64`, `windows-arm64`, `windows-x86`, or a raw
  platform tag such as `manylinux_2_28_x86_64`. Defaults to the current machine.
- `--format json`: machine-readable output with every finding and fix (a list when you
  pass several lockfiles).
- `--json-report PATH`: also write the JSON report, always as a list, while printing text.
- `--no-binary`, `--no-build`: force or forbid source builds (see above); added to the
  settings found in the project's files.
- `--verify`, `--verify-timeout`, `--verify-jobs`: build flagged sdists to confirm the
  findings (see above).
- `--fail-on`: exit with 1 on errors (the default), on warnings too, or never.
  With several lockfiles, the run fails if any of them does. Usage errors and unreadable
  lockfiles exit with 2.

Downloaded sdists, and the file lists `--verify` reads from wheels, are cached in the user
cache directory (`~/.cache/canibuild` on Linux, or `$CANIBUILD_CACHE_DIR`).

## GitHub Action

```yaml
- uses: actions/checkout@v4
- uses: driftwright/canibuild@v0.9.10
  with:
    lockfiles: uv.lock          # default: every uv.lock, poetry.lock, pylock*.toml, requirements*.txt
    python: "3.12"              # default: as for --python below
    # platform: linux-x86_64    # default: the runner
    # fail-on: error            # error, warning or never
    # tool: uv                  # tools to show fixes for
    # no-binary: ":all:"        # build these from source even when a wheel exists
    # no-build: numpy           # these must install from a wheel
    # verify: "true"            # build flagged sdists to confirm the findings
    # verify-jobs: "2"          # builds at once (default: half the CPUs, at most 4)
```

The action installs uv, runs canibuild with the code of the tag you pinned (or the PyPI
release given in `version`), prints the report, adds it to the job summary, and fails the
step when something will fail to build. The JSON report's path is in the `report` output.
`no-wheel-for-python` is a warning, so a job with the default `fail-on: error` still
passes when a pin has no wheel for the target but no known build-breaking import. Use
`fail-on: warning` if you want that to fail CI, which is usually what you want when
checking 3.15 or 3.14t.

A complete workflow that checks 3.12, 3.15 and 3.14t is in
[`examples/github-action.yml`](examples/github-action.yml). Copy it to
`.github/workflows/canibuild.yml`. `verify` only builds when `platform` is the runner's
own.

## pre-commit

```yaml
repos:
  - repo: https://github.com/driftwright/canibuild
    rev: v0.9.10
    hooks:
      - id: canibuild
        # args: [--python, "3.12"]
```

The hook runs when `uv.lock`, `poetry.lock`, a `pylock*.toml` or a `requirements*.txt`
changes, and needs network access to PyPI.

## Limits

- Versions from other indexes (such as `torch==2.1.2+cu121`) and non-git version control
  (Mercurial, Subversion, Bazaar) are listed as not checked. Private git repositories work
  only if `git` can reach them without a prompt.
- The checks are static. A `setup.py` that fails for a reason not in the table above, or
  that needs a compiler or system library you don't have, isn't caught. The C checks only
  cover the removed 3.15 functions and the limited-API conflict; other free-threading
  problems (thread safety, `Py_mod_gil`) and C files over 512 KiB are not inspected.
- Requirements files and lockfiles are not resolved: only the packages they list, plus
  one level of exact pins those packages declare, are checked. Unpinned ranges and deeper
  dependencies are not followed. Use a lockfile (`uv.lock`, `poetry.lock`, `pylock.toml`, or
  `pip-compile` output) for the full tree.

## License

MIT
