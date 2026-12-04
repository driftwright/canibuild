# Changelog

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
