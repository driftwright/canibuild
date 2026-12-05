# Validation on real lockfiles

Run on 2026-12-05 with canibuild 0.1.0. For each lockfile, canibuild was run with
`--platform linux-x86_64` and the Python shown. Separately, every package the lockfile
would build from source was installed on its own with
`uv pip install --no-deps --no-cache` (uv 0.13.10, which builds in an isolated
environment with the newest setuptools, 84.2.1) to record whether the build really fails.

## Lockfiles

| Lockfile | Repository and commit | Python |
| --- | --- | --- |
| `uv.lock` | [geosp/mcp-bible](https://github.com/geosp/mcp-bible) `904dc66` (before its flatdict fix) | 3.12 |
| `uv.lock` | [vndee/local-talking-llm](https://github.com/vndee/local-talking-llm) `0f538c0` | 3.12 |
| `uv.lock` | [kyutai-labs/moshi-finetune](https://github.com/kyutai-labs/moshi-finetune) `2acc879` | 3.12 |
| `uv.lock` | [podly-pure-podcasts/podly_pure_podcasts](https://github.com/podly-pure-podcasts/podly_pure_podcasts) `718514a` | 3.11 |
| `uv.lock` | [okta/okta-mcp-server](https://github.com/okta/okta-mcp-server) `5acdcde` | 3.13 |
| `requirements.txt` | [wenet-e2e/wenet](https://github.com/wenet-e2e/wenet) `be6ad97` | 3.12 |
| `requirements.txt` | [shashikg/WhisperS2T](https://github.com/shashikg/WhisperS2T) `078cdb6` | 3.12 |
| `RAG/src/chain_server/requirements.txt` | [NVIDIA/GenerativeAIExamples](https://github.com/NVIDIA/GenerativeAIExamples) `203b0de` | 3.12 |
| `hail/python/pinned-requirements.txt` | [hail-is/hail](https://github.com/hail-is/hail) `64e1993` | 3.12 |
| `requirements.txt` | [broadinstitute/gnomad-browser](https://github.com/broadinstitute/gnomad-browser) `8990f19` | 3.12 |
| `requirements.txt` | [ajwdewit/pcse_notebooks](https://github.com/ajwdewit/pcse_notebooks) `da1a1bd` (before its salib fix) | 3.12 |
| `requirements.txt` | [Ma-Zhuang/OmniNWM](https://github.com/Ma-Zhuang/OmniNWM) `8e2333e` | 3.11 |
| `requirements.txt` | [jhj0517/Whisper-WebUI](https://github.com/jhj0517/Whisper-WebUI) `c3bb3b1` (before its pkg_resources fix) | 3.12 |

## Results

Every package any of these lockfiles would build from source:

| Lockfile | Package | Real build | canibuild |
| --- | --- | --- | --- |
| mcp-bible | flatdict 4.0.1 | fails: `No module named 'pkg_resources'` | error `pkg-resources` |
| local-talking-llm | openai-whisper 20240930 | fails: `pkg_resources` | error `pkg-resources` |
| local-talking-llm | antlr4-python3-runtime 4.9.3 | builds | builds from source |
| local-talking-llm | s3tokenizer 0.1.7 | builds | builds from source |
| moshi-finetune | openai-whisper 20240930 | fails: `pkg_resources` | error `pkg-resources` |
| moshi-finetune | fire 0.7.0 | builds | builds from source |
| podly | cd 1.1.0 | builds | builds from source |
| podly | flask-apscheduler 1.13.1 | builds | builds from source |
| podly | openai-whisper 20250625 | builds | builds from source |
| podly | pyrss2gen 1.1 | builds | builds from source |
| podly | sgmllib3k 1.0.0 | builds | builds from source |
| wenet | openai-whisper 20231117 | fails: `pkg_resources` | error `pkg-resources` |
| wenet | deepspeed 0.20.2 | builds | builds from source (native code) |
| wenet | langid 1.1.6 | builds | builds from source |
| wenet | textgrid 1.6.1 | builds | builds from source |
| WhisperS2T | openai-whisper 20231117 | fails: `pkg_resources` | error `pkg-resources` |
| NVIDIA chain_server | flatdict 4.0.1 | fails: `pkg_resources` | error `pkg-resources` |
| NVIDIA chain_server | faiss-cpu 1.7.4 | no wheel for cp312 and no sdist | error `no-installable-file` |
| hail | pyspark 4.1.2 | builds | builds from source |
| gnomad-browser | pyspark 3.3.4 | builds | builds from source |
| pcse_notebooks | salib 1.3.12 | fails: `pkg_resources` | error `pkg-resources` |
| pcse_notebooks | traitlets-pcse 5.0.0.dev | builds | builds from source |
| OmniNWM | mmcv 2.2.0 | fails: `pkg_resources` | error `pkg-resources` |
| OmniNWM | flash-attn 2.8.3.post2 (unpinned) | fails: `No module named 'torch'` | error `missing-build-requires` (torch) |
| OmniNWM | colossalai 0.5.0 (unpinned) | builds | builds from source (native code) |
| OmniNWM | pandarallel 1.6.5 (unpinned) | builds | builds from source |

okta-mcp-server builds nothing from source. Whisper-WebUI's failing dependency is a git
URL, which canibuild doesn't check (it lists it as not checked). WhisperS2T also pins
`torch==2.1.2+cu121` from the PyTorch index, which is listed as not checked.

Totals: 26 source builds, 10 real failures, 10 reported with the right cause, 0 false
reports among the 16 clean builds.

## The fixes

Each distinct `pkg_resources` failure was built again with a build constraints file
containing `setuptools<82` (`uv pip install --no-deps -b build-constraints.txt`):
flatdict 4.0.1, openai-whisper 20231117 and 20240930, salib 1.3.12 and mmcv 2.2.0 all
build. jproperties 2.1.2 built from source (`--no-binary jproperties`) fails because its
`setup_requires` pins setuptools-scm 3.x, which imports `pkg_resources`; canibuild
reports `build-tool-needs-pkg-resources`, and the same constraint fixes the build.

The upgrade suggestions were checked too: `uv lock --upgrade-package 'flatdict>=4.1.0'`
on mcp-bible moves flatdict to 4.1.0, which has a wheel, and openai-whisper 20250625
(suggested for 20231117) builds.

## With `--verify`

Run on 2026-12-05 with canibuild 0.2.0 and uv 0.13.10, same lockfiles and targets.
`--verify` built every package with an error or warning and confirmed each prediction:

| Lockfile | Package | `--verify` result | Build with `setuptools<82` |
| --- | --- | --- | --- |
| mcp-bible | flatdict 4.0.1 | confirmed: `No module named 'pkg_resources'` | builds |
| local-talking-llm | openai-whisper 20240930 | confirmed: `No module named 'pkg_resources'` | builds |
| moshi-finetune | openai-whisper 20240930 | confirmed: `No module named 'pkg_resources'` | builds |
| nvidia-chain-server | flatdict 4.0.1 | confirmed: `No module named 'pkg_resources'` | builds |
| nvidia-chain-server | faiss-cpu 1.7.4 | not built (no file to install) | |
| omninwm | flash_attn 2.8.3.post2 | confirmed: `No module named 'torch'` | |
| omninwm | mmcv 2.2.0 | confirmed: `No module named 'pkg_resources'` | builds |
| pcse-notebooks | salib 1.3.12 | confirmed: `No module named 'pkg_resources'` | builds |
| wenet | openai-whisper 20231117 | confirmed: `No module named 'pkg_resources'` | builds |
| whisper-s2t | openai-whisper 20231117 | confirmed: `No module named 'pkg_resources'` | builds |

## Git, path and URL dependencies

Run on 2026-12-05 with canibuild 0.3.0. Every direct dependency in the lockfiles above,
plus a uv project that locks `flatdict` from git, `jproperties` from an sdist URL and a
local directory, was checked and then built with `uv pip install --no-deps` from the same
reference:

| Lockfile | Dependency | Real build | canibuild |
| --- | --- | --- | --- |
| Whisper-WebUI | `git+https://github.com/jhj0517/jhj0517-whisper.git` (unpinned, checked at `197244318d5d`) | fails: `No module named 'pkg_resources'` | error `pkg-resources` |
| Whisper-WebUI | `git+https://github.com/jhj0517/ultimatevocalremover_api.git` | builds | builds from source |
| Whisper-WebUI | `git+https://github.com/jhj0517/pyrubberband.git` | builds | builds from source |
| mcp-bible | mcp-weather, git `cdcae1b61322` | builds | builds from source |
| moshi-finetune | moshi, git `061cc4c630d9`, subdirectory `moshi` | builds | builds from source |
| uv sample | flatdict 4.0.1, git `f86186671944` | fails: `pkg_resources` | error `pkg-resources`, confirmed by `--verify`; builds with `setuptools<82` |
| uv sample | jproperties 2.1.1, sdist URL | fails: `pkg_resources` (via setuptools-scm 3.5) | error `build-tool-needs-pkg-resources`, confirmed; builds with `setuptools<82` |
| uv sample | localpkg, local directory | builds | builds from source |

`flash-attn` 2.8.3.post2 (OmniNWM) with `torch` added to its build through
`extra-build-dependencies` gets past the missing import and then fails on
`CUDA_HOME environment variable is not set`, which `--verify` now reports.

## Python 3.15 and free-threaded 3.14t

Run on 2026-12-05 with the 0.4.0 code, with uv-managed CPython 3.15.2 and
3.14.10+freethreaded, GCC 14, on linux-x86_64.

The 13 lockfiles above, checked with `--python 3.15` and `--python 3.14t`:

| Target | `no-wheel-for-python` | `c-api-removed` | `free-threading-limited-api` |
| --- | --- | --- | --- |
| 3.15 | 55 pins (PyYAML 6.0.1, aiohttp 3.11.16, cffi 1.17.1, greenlet 3.3.1, numpy 1.26.4, pydantic-core 2.33.2, ...) | psycopg2-binary 2.9.9 (nvidia-chain-server) | n/a |
| 3.14t | 59 pins (the above plus bcrypt 5.0.0, hf-xet 1.2.0, regex 2024.11.6, ...) | n/a | none |

Real builds of the C findings, and of packages that look similar but are fine:

| Package | Target | canibuild | Real build |
| --- | --- | --- | --- |
| pygame 2.6.1 | 3.15 | `c-api-removed` (`PyWeakref_GetObject`, `src_c/surface.c`) | fails: `implicit declaration of function 'PyWeakref_GetObject'`, confirmed by `--verify` |
| psycopg2-binary 2.9.9 | 3.15 | `c-api-removed` (`psycopg/connection_int.c:1050`) | fails with the same error, confirmed |
| pycryptodome 3.19.0 | 3.14t | `free-threading-limited-api` (`py-limited-api = cp35` in `setup.cfg`) | fails: setuptools `` `Py_LIMITED_API` is incompatible with `Py_GIL_DISABLED` ``, confirmed |
| sentencepiece 0.2.0 | 3.15 | builds from source (SWIG code under `#ifdef SWIGPYTHON_BUILTIN`) | builds |
| psycopg2 2.9.13, pycurl 7.49.0, PyQt5-sip 12.20.1, msgpack 1.2.4 | 3.15 | builds from source (calls behind `PY_VERSION_HEX` checks) | build |
| psutil 7.2.2, pycryptodome 3.23.0, gssapi 1.12.0 | 3.14t | builds from source (limited API only when `Py_GIL_DISABLED` is unset) | not built; the settings are visibly conditional |

The sentencepiece run and a first version that also reported cffi 1.17.1 (a header it
ships for generated modules) and sip 6.17.3 (C templates in a pure-Python package) led
to the rules for optional `#ifdef` branches, included headers and pure-Python builds.
With those, 32 current releases of common C-extension packages, forced to build with
`--no-binary :all:`, produce no C findings on either target.

Not caught statically: other reasons a build fails on a new Python. numpy 1.26.4, for
example, is only reported as building from source; since 0.5.0, `--verify` builds it
and shows that it builds on 3.15 but fails on 3.14t (see below).

## Command-only branches and source builds (0.5.0)

Run on 2026-12-05.

Skipping setup.py branches a build never takes removed pygame 2.6.1's false Cython and
msilib findings; `--verify` had shown both as "fails-differently". The 13 lockfiles
above give exactly the same findings at their ground-truth Python versions as with
0.4.0, so none of the 10 known build failures is hidden. The setup.py files of 70
popular sdists (numpy, lxml, psycopg2, pycurl, gevent, Twisted, grpcio, ...) were
scanned for branches now treated as dead. Each one was checked by hand: commands such
as `clean`, `test`, `--help`, `manifest`, `bdist_msi` or `--legacy`, and file checks
that match the sdist (pycurl's generated `src/docstrings.c`, pymssql's missing
`_mssql.c`, pycryptodome's absent `.separate_namespace`). Only pygame, bitarray (`import
bitarray` for `test`) and pymssql had imports in those branches.

`--verify` on packages that only lack a wheel for the target:

| Package | 3.15 | 3.14t |
| --- | --- | --- |
| cffi 1.17.1 | builds | builds |
| greenlet 3.3.1 | builds | (has a cp314t wheel) |
| markupsafe 3.0.2 | builds | builds |
| msgpack 1.1.0 | builds | fails: `unknown type name '__pyx_vectorcallfunc'` |
| numpy 1.26.4 | builds | fails: `'PyObject' has no member named 'ob_refcnt'` |
| PyYAML 6.0.1 | builds-without-extension: `fatal error: yaml.h: No such file or directory` (no libyaml headers on the machine) | builds-without-extension (same) |
| Pillow 11.0.0 | builds-without-extension: `PIL._imagingcms` missing against the cp313 wheel (no lcms2 headers) | not tried |

## `--verify` on Python 3.15 and 3.14t (0.8.0)

Run on 2026-12-05 with canibuild 0.7.1.dev0 (the 0.8.0 code), uv-managed CPython
3.15.2 and 3.14.10+freethreaded, GCC 14, rustc 1.85.1, on Debian 13 linux-x86_64.
The machine had a C/C++ toolchain, cmake, ninja, pkg-config, and headers for
libffi, zlib, libjpeg, OpenSSL and libpq. It did not have libyaml, lcms2,
FreeType, libwebp, libavif, a BLAS library or gfortran.

The same 13 lockfiles were checked with `--python 3.15` and `--python 3.14t`,
`--platform current` and `--verify` (up to 3 builds at once, 1500s per build).
Every run finished; none timed out. Counts below are unique
`(package, version, rule)` pairs; a pin that appears in several lockfiles is
counted once.

### Finding counts by rule

| Rule | 3.15 | 3.14t |
| --- | ---: | ---: |
| `no-wheel-for-python` | 56 | 60 |
| `pkg-resources` | 8 | 7 |
| `c-api-removed` | 1 | 0 |
| `missing-build-requires` | 1 | 1 |
| `setuptools-test-command` | 1 | 1 |
| `no-installable-file` | 14 | 14 |
| `native-extension` (info) | 63 | 65 |
| `builds-from-source` (info) | 20 | 20 |

`uvloop` 0.22.1 is in the 3.15 `pkg-resources` count only: it has a `cp314t`
wheel, so 3.14t does not build it from source. Those unique counts are from
0.8.0, before the loop check dropped the uvloop warning. `psycopg2-binary`
2.9.9 is the `c-api-removed` finding on 3.15 in that run (`PyWeakref_GetObject`);
on 3.14t that API is still present. From 0.9.0 the same pin is also
`c-api-removed` for `_PyInterpreterState_Get` on 3.13 and later, including
3.14t.

Info findings (`native-extension`, `builds-from-source`) and
`no-installable-file` (nothing to build) are not passed to `--verify`.

### `--verify` status

| Status | 3.15 | 3.14t |
| --- | ---: | ---: |
| confirmed | 8 | 7 |
| refuted | 2 | 1 |
| fails-differently | 1 | 1 |
| builds | 25 | 25 |
| builds-without-extension | 6 | 6 |
| fails | 25 | 29 |

Confirmed, with the same causes as in earlier sections: `flatdict` 4.0.1,
`openai-whisper` 20231117 and 20240930, `salib` 1.3.12, `mmcv` 2.2.0 and
`jhj0517-whisper` (`pkg-resources`; `setuptools<82` still gets past the import,
then some of those packages fail on a later `KeyError: '__version__'`);
`flash_attn` 2.8.3.post2 (`missing-build-requires`: `torch`, and with `torch`
added, `CUDA_HOME` is unset); and on 3.15 only, `psycopg2-binary` 2.9.9
(`c-api-removed`: `PyWeakref_GetObject` in `psycopg/connection_int.c`).

`builds-without-extension`, all with the right missing modules and, where the
header is known, a system-package hint:

| Package | 3.15 | 3.14t |
| --- | --- | --- |
| PyYAML 6.0.1, 6.0.2 and 6.0.3 | no `yaml._yaml` (`yaml.h`; hint: `libyaml-dev`) | same |
| Pillow 11.2.1 | missing `PIL._imagingcms`, `PIL._imagingft`, `PIL._webp` (hints: lcms2, FreeType, libwebp, libavif) | same |
| Pillow 11.3.0 | those four, plus `PIL._avif` | not built from source (has a `cp314t` wheel) |
| zeroconf 0.149.16 | installed none of 18 compiled modules; from 0.9.1, the Cython error in `_cache.py` and a hint that it was ignored | same |
| numba 0.63.1 | fails (see below) | missing `numba.np.ufunc.tbbpool` (1 of 14) |

### False positives and misses

`SQLAlchemy` 1.4.50 was reported as an error for importing
`setuptools.command.test` (setuptools 72) and `--verify` refuted it: the sdist
builds on both targets. setuptools 84.2.1 still ships the module (the test
command is disabled; the import only warns). From 0.8.0 this is a warning, not
an error. `setuptools.command.easy_install` also still imports on 84.2.1; that
rule was not hit in these lockfiles. `setuptools.package_index` and
`setuptools.dep_util` really are gone.

`uvloop` 0.22.1 (`pkg-resources`, warning, 3.15 only) was refuted. The import
sits inside `if need_cythonize:` in a loop that first substitutes the shipped
`.c` files for `.pyx` sources; this sdist already has the `.c` files, so the
import never runs. `asyncpg` 0.29.0 uses the same pattern, but `--verify`
classified it as `fails-differently` because the C compile failed first (the
detail now shows the compiler's error, not setuptools' `Command ['cc', ...]`
line). From 0.9.0 the static check follows that loop, and neither package is
flagged when the generated `.c` files are present.

### Source builds that fail, or fail only on one target

These are `no-wheel-for-python` findings that `--verify` actually built. Some
failures are the package on that Python; some are this machine.

Real target problems (the same source builds on the other interpreter, or fails
for a Python/API reason):

| Package | 3.15 | 3.14t |
| --- | --- | --- |
| numpy 1.26.4 | builds | fails: `'PyObject' has no member named 'ob_refcnt'` |
| zstandard 0.23.0 | builds | fails: same `ob_refcnt` error |
| msgpack 1.1.0 | builds | fails: `unknown type name '__pyx_vectorcallfunc'` |
| aiohttp 3.11.16 | builds | fails: same `__pyx_vectorcallfunc` error |
| pydantic-core 2.41.5, rpds-py 0.30.0, tiktoken 0.12.0, fastuuid 0.14.0 | fail: PyO3 supports up to 3.14 | build |
| numba 0.63.1 | fails: only `>=3.10,<3.15` | builds without `tbbpool` |
| numba 0.61.0 and 0.61.2 | fail: only `<3.14` | same version gate |

Other failures that `--verify` reported, with their cause:

- PyO3 too old for the target: on 3.15, `orjson` 3.10.18 and 3.11.5,
  `pydantic-core` 2.33.2, `rpds-py` 0.28.0, `sphn` 0.1.12, `tiktoken` 0.9.0;
  on 3.14t, `pydantic-core` 2.33.2, `safetensors` 0.5.3, `sphn` 0.1.12 and
  `tiktoken` 0.9.0 (PyO3 supports only up to 3.13).
- `llvmlite` 0.44.0 and 0.46.0: `Popen.__init__() got an unexpected keyword
  argument 'dry_run'` on both targets.
- `psycopg2-binary` 2.9.9 on 3.14t: implicit declaration of
  `_PyInterpreterState_Get`. From 0.9.0 this is a `c-api-removed` finding
  (the call left the public C API in 3.13; see below).
- `opencv-python` 4.8.0.74 on 3.14t (abi3 wheels do not install on 3.14t):
  `No module named 'distutils'`. From 0.9.0 this is a `distutils` error,
  because the build pins setuptools 59.2.0, which is older than 60.
- Environment-limited, not a canibuild miss: `numpy` 1.26 and 1.26.0 need BLAS
  (`No BLAS library detected`); `scipy` 1.15.2 and 1.15.3 need gfortran on
  3.15, and on 3.14t those and 1.11.4 fail with `Compiler cython cannot
  compile programs` (1.11.4 does that on 3.15 too); `matplotlib` 3.8.1 tries
  to download qhull over plain HTTP; `pydantic-core` 2.46.4 needs rustc 1.88
  and `orjson` 3.13.0 on 3.14t needs rustc 1.95 (this machine has 1.85.1);
  `grpcio` 1.71.0 builds on 3.15 but was killed by the OOM killer on 3.14t
  (`cc1plus`).
- Weak extracted errors in the 0.8.0 run, still correctly marked `fails`:
  `tokenizers` 0.15.2 and 0.20.3 (`Failed to download and build`), `av` 13.1.0
  (`Failed to build`), and `hf-xet` 1.1.2 and 1.2.0 on 3.14t (maturin returned
  1). From 0.9.1, targeted `--verify` of those same pins reports the real
  reasons: uv cannot
  parse the tokenizers sdists' `pyproject.toml` (no `project.version`), av
  fails because pkg-config cannot find libavformat and the other FFmpeg
  libraries, and hf-xet's maturin build fails because `python-source` points
  at a module that is not in the sdist.

25 packages on 3.15 and 25 on 3.14t built from the sdist with their compiled
modules intact, including `cffi` 1.17.1, `greenlet` 3.3.1, `markupsafe` 3.0.2
and 3.0.3, `numpy` 2.1.3 and 2.3.5, `sentencepiece` 0.2.0 and `onnx` 1.18.0.
On 3.14t, `tokenizers` 0.22.2, `tiktoken` 0.12.0 and `pydantic-core` 2.41.5
are in that set too (they fail on 3.15, as above).

## Fixes checked in 0.9.0

The unique counts and `--verify` statuses above are from the 0.8.0 run and
were not repeated. The leftover cases were re-checked with the 0.9.0 static
rules against the same cached sdists:

| Package | Target | 0.8.0 | 0.9.0 |
| --- | --- | --- | --- |
| uvloop 0.22.1 | 3.15 | `pkg-resources` warning, `--verify` refuted | no `pkg-resources` finding (loop over shipped `.c` files) |
| asyncpg 0.29.0 | 3.15 | `pkg-resources` warning, `--verify` fails-differently on the C compile | no `pkg-resources` finding (same loop pattern) |
| opencv-python 4.8.0.74 | 3.14t and 3.15 | miss: isolated build fails on `distutils` | `distutils` error (`setuptools==59.2.0`, older than 60) |
| psycopg2-binary 2.9.9 | 3.14t | miss: `_PyInterpreterState_Get` implicit declaration | `c-api-removed` at `psycopg/utils.c:397` (public API gone in 3.13, [gh-106320](https://github.com/python/cpython/issues/106320)); the `#if PY_VERSION_HEX >= 0x03080000` guard still runs |
| psycopg2-binary 2.9.9 | 3.15 | `c-api-removed` for `PyWeakref_GetObject` only | that finding, plus `_PyInterpreterState_Get` in `utils.c` |
| psycopg2-binary 2.9.9 | 3.12 | not flagged | still not flagged |

Those weak error summaries and the missing zeroconf hint are fixed in 0.9.1,
as checked with targeted `--verify` of the same pins (see the 0.8.0 source-build
section). The unique counts below replace the 0.8.0 figures.

## Unique counts in 0.9.2

Run on 2026-12-05 with canibuild 0.9.2.dev0, on the same machine, interpreters
and toolchain as the 0.8.0 run. Every one of the 13 lockfiles finished
`--verify` on 3.15 and 3.14t; none timed out. A later static pass at the
`#elif` / `PY_MINOR_VERSION` guard change did not add or drop any finding in
this set. Counts are unique `(package, version, rule)` pairs.

### Finding counts by rule

| Rule | 3.15 | 3.14t |
| --- | ---: | ---: |
| `no-wheel-for-python` | 58 | 59 |
| `pkg-resources` | 6 | 6 |
| `c-api-removed` | 1 | 1 |
| `distutils` | 0 | 1 |
| `missing-build-requires` | 1 | 1 |
| `setuptools-test-command` | 1 | 1 |
| `no-installable-file` | 14 | 14 |
| `native-extension` (info) | 63 | 65 |
| `builds-from-source` (info) | 20 | 20 |

### `--verify` status

| Status | 3.15 | 3.14t |
| --- | ---: | ---: |
| confirmed | 8 | 9 |
| refuted | 1 | 1 |
| builds | 26 | 25 |
| builds-without-extension | 6 | 6 |
| fails | 26 | 28 |

### Changes since 0.8.0

On 3.15, the `pkg-resources` warnings for `uvloop` 0.22.1 and `asyncpg` 0.29.0
are gone (the 0.9.0 loop check; both sdists already ship the generated `.c`
files). Those pins are now `no-wheel-for-python` only. `--verify` builds
uvloop, and asyncpg fails on an implicit declaration of
`_PyInterpreterState_GetConfig` (previously `fails-differently` under the
`pkg-resources` finding). That is why `no-wheel-for-python` went from 56 to 58,
`pkg-resources` from 8 to 6, and `builds` from 25 to 26, and why 3.15 no
longer has a `refuted` uvloop or a `fails-differently` result.

On 3.14t, asyncpg's `pkg-resources` warning is gone for the same reason and
the pin is `no-wheel-for-python` (`fails`, same compile error).
`opencv-python` 4.8.0.74 is a confirmed `distutils` error instead of a
`no-wheel-for-python` failure, and `psycopg2-binary` 2.9.9 is a confirmed
`c-api-removed` finding for `_PyInterpreterState_Get` instead of an unflagged
compile failure. So `pkg-resources` is 6 rather than 7, `confirmed` is 9
rather than 7, and `no-wheel-for-python` is 59 rather than 60.
`psycopg2-binary` 2.9.9 is still one unique `c-api-removed` pair on 3.15; the
same pin also has a second finding for `_PyInterpreterState_Get`, which
`--verify` reports as `fails-differently` because `PyWeakref_GetObject`
already fails the build.

`SQLAlchemy` 1.4.50 is still refuted, as a warning rather than an error
(`setuptools-test-command` since 0.8.0). The 0.9.1 error-text fixes hold in
this full run: tokenizers 0.15.2 and 0.20.3 show the missing
`project.version` TOML error, av 13.1.0 shows the pkg-config FFmpeg line with
a `libavformat-dev` hint, hf-xet 1.1.2 and 1.2.0 show the missing
`python-source` module, and zeroconf 0.149.16 includes the Cython diagnostic.

Two verify details changed for reasons that are not new static findings.
`matplotlib` 3.8.1 in the 0.9.1 rerun showed only "Edit mplsetup.cfg to change
the build options", because `error: Failed to download any of the following`
was treated as uv's "Failed to download and build" wrapper; 0.9.2 reports the
failed qhull download again. `grpcio` 1.71.0 on 3.14t was killed by the OOM
killer in the 0.8.0 run and, with less load, failed on
`__pyx_vectorcallfunc` instead. `orjson` 3.11.5 on 3.14t still only reports
"Failed to build a native library through cargo".
