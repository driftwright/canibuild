#!/usr/bin/env bash
# Runs canibuild for the composite action. Inputs arrive as CANIBUILD_* variables.
set -euo pipefail

if [[ -n "$CANIBUILD_VERSION" ]]; then
  source_spec="canibuild==$CANIBUILD_VERSION"
else
  source_spec="$CANIBUILD_ACTION_PATH"
fi

read -r -a lockfiles <<< "$(echo "$CANIBUILD_LOCKFILES" | tr '\n' ' ')"
if [[ ${#lockfiles[@]} -eq 0 ]]; then
  shopt -s nullglob
  lockfiles=(uv.lock pylock*.toml requirements*.txt)
  shopt -u nullglob
  existing=()
  for f in "${lockfiles[@]}"; do [[ -f "$f" ]] && existing+=("$f"); done
  lockfiles=("${existing[@]+"${existing[@]}"}")
fi
if [[ ${#lockfiles[@]} -eq 0 ]]; then
  echo "::error::canibuild: no lockfile found; set the lockfiles input"
  exit 2
fi

args=(--fail-on "$CANIBUILD_FAIL_ON")
[[ -n "$CANIBUILD_PYTHON" ]] && args+=(--python "$CANIBUILD_PYTHON")
[[ -n "$CANIBUILD_PLATFORM" ]] && args+=(--platform "$CANIBUILD_PLATFORM")
for tool in $CANIBUILD_TOOL; do args+=(--tool "$tool"); done
[[ "$CANIBUILD_VERIFY" == "true" ]] && args+=(--verify)

report="${RUNNER_TEMP:-/tmp}/canibuild-report.json"
text="${RUNNER_TEMP:-/tmp}/canibuild-report.txt"
echo "report=$report" >> "${GITHUB_OUTPUT:-/dev/null}"

run() { uvx --no-config --from "$source_spec" canibuild "$@"; }

# The JSON report never fails the step; the text run decides the exit code.
json_args=("${lockfiles[@]}" "${args[@]}" --format json --fail-on never)
run "${json_args[@]}" > "$report.one"
if [[ ${#lockfiles[@]} -eq 1 ]]; then
  { echo "["; cat "$report.one"; echo "]"; } > "$report"
else
  mv "$report.one" "$report"
fi
rm -f "$report.one"

status=0
run "${lockfiles[@]}" "${args[@]}" > "$text" || status=$?
cat "$text"

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  {
    echo "### canibuild"
    echo
    echo '```'
    cat "$text"
    echo '```'
  } >> "$GITHUB_STEP_SUMMARY"
fi
exit "$status"
