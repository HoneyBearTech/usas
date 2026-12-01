#!/usr/bin/env bash
# Runs every fuzz target for FUZZ_SECONDS (default 60) each, FUZZ_JOBS (default: one per CPU) at a time. Needs
# Linux x86-64 and Python 3.12-3.14 with requirements-ci.txt and requirements-fuzz.txt installed (atheris has
# wheels only for that platform). A finding prints the failing input and saves it as crash-<hash> in the
# current directory.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
seconds="${FUZZ_SECONDS:-60}"
max_jobs="${FUZZ_JOBS:-$(getconf _NPROCESSORS_ONLN)}"
logs="$(mktemp -d)"
trap 'rm -rf "$logs"' EXIT

# Each target writes its own log and, when it finds something, a .failed marker; the results are shown in
# order once all have run.
run_target() {
  if ! python3 "$1" -max_total_time="$seconds" -rss_limit_mb=2048 -print_final_stats=1 >"$logs/$1.log" 2>&1; then
    touch "$logs/$1.failed"
  fi
}

targets=(fuzz_*.py)
echo "=== ${#targets[@]} targets, ${seconds}s each, $max_jobs at a time"
for target in "${targets[@]}"; do
  while [ "$(jobs -rp | wc -l)" -ge "$max_jobs" ]; do sleep 1; done
  run_target "$target" &
done
wait

failed=0
for target in "${targets[@]}"; do
  echo "=== $target"
  if [ -e "$logs/$target.failed" ]; then
    cat "$logs/$target.log"
    echo "ERROR: $target found a failing input" >&2
    failed=1
  else
    grep -E 'stat::number_of_executed_units|stat::new_units_added' "$logs/$target.log" || true
  fi
done
if [ "$failed" -ne 0 ]; then exit 1; fi
echo "=== All fuzz targets ran without a finding"
