#!/usr/bin/env bash
#
# What a `testenv --suites unit` run does before its first test (sp-s2bcjl):
# seconds from container start, and bytes the container wrote, until pytest's first
# progress line. Usage: scripts/measure_testenv_setup.sh <branch> [repo-name]
#
# The first progress line is a line of pytest's `.sFEx` characters in the container's
# log (testenv prints a tier's output only when it ends); nothing the tier ran before it
# prints one. Writes are `podman stats` BlockOutput, sampled every 0.2 s, so the figure
# is the last sample taken before that line appeared.

set -euo pipefail
branch="${1:?usage: measure_testenv_setup.sh <branch> [repo-name]}"
repo="${2:-deckdumpster}"
out="$(mktemp)"
trap 'rm -f "$out"' EXIT

testenv --suites unit "$branch" "$repo" >"$out" 2>&1 &
pid=$!
cid=""
started=""
bytes=""
while kill -0 "$pid" 2>/dev/null; do
    if [ -z "$cid" ]; then
        cid="$(podman ps -q --filter 'name=testenv-foreign.*-unit' | head -1)"
        [ -n "$cid" ] && started="$(date +%s.%N)"
    else
        raw="$(podman stats --no-stream --format '{{.BlockOutput}}' "$cid" 2>/dev/null | head -1 || true)"
        [ -n "$raw" ] && bytes="${raw%% /*}"
        if podman logs "$cid" 2>&1 | grep -qE '^[.sFEx]{3,}'; then
            now="$(date +%s.%N)"
            printf 'seconds_to_first_test=%.1f\nbytes_written_before_first_test=%s\n' \
                "$(echo "$now - $started" | bc)" "${bytes:-unknown}"
            break
        fi
        sleep 0.2
    fi
done
wait "$pid" || true
tail -1 "$out"
