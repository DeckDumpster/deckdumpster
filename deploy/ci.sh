#!/usr/bin/env bash
#
# What CI runs (de-xz8).
#
# `.github/workflows/ci.yml` checks out the repo and calls this script. It does
# nothing else, and that is the point: a gate wired in here runs in CI *and* by
# hand, and there is no second list of steps to keep in step with this one.
#
# It used to be a dozen inline `run:` steps, so "what CI runs" was only
# expressible as a YAML file: a red CI could not be reproduced locally, and a
# new gate could only be added by editing the workflow. The rig's agent
# instructions already told people to wire gates into `deploy/ci.sh` -- a file
# that did not exist -- and de-3a0 lost a session to the contradiction before
# wiring its gate in as its own inline step instead.
#
# A red tier does not stop the run: every tier that can run does, and the run ends red
# naming each one that failed or could not run (sp-6sku28).
#
# Run it by hand with an instance name of your own:
#
#   INSTANCE=ci-<yourname> bash deploy/ci.sh
#
# The default is `ci-test`, which is the runner's own instance. On the
# deployment box the self-hosted runner and your worktree share a machine, so
# taking the default while CI is running tears down its container mid-job.
#
# The UI tier drives Claude Vision and needs ANTHROPIC_API_KEY in the
# environment; without it `anthropic.Anthropic()` raises and that tier fails
# loudly rather than skipping. CI passes it in as a repository secret.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(dirname "$SCRIPT_DIR")"
cd "$REPO_DIR"

# TMPDIR MUST NOT BE A RAM DISK.
#
# On a systemd distribution /tmp is a tmpfs sized at half of RAM. This suite
# writes gigabytes through it: pytest puts every tmp_path there, and setup.sh
# runs its disk floor against whatever directory it was handed, so six
# tests/test_container_store.py cases failed with
#
#     ERROR: only 3G free on /tmp (floor 10G)
#     tmpfs  3.7G  302M  3.4G  9% /tmp
#
# which is not a disk problem with the box -- / had 79G free at the time. The
# store-isolation gate learned this separately and refuses a tmpfs probe store;
# setting TMPDIR here fixes it once for everything downstream, podman's build
# staging included (de-323).
case "$(stat -f -c %T "${TMPDIR:-/tmp}" 2>/dev/null)" in
    tmpfs|ramfs)
        TMPDIR="${HOME}/.cache/mtgc-tmp"
        mkdir -p "$TMPDIR"
        export TMPDIR
        echo "==> TMPDIR moved to $TMPDIR (/tmp is a RAM disk)"
        ;;
esac

export INSTANCE="${INSTANCE:-ci-test}"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-.uv-cache}"
# Per-phase wall times, one JSON line each: {"tier","outcome","seconds"}. The Spira host
# reads ci-timings/tiers.jsonl from the artifact (sp-hdwmf7). Written on red phases too.
CI_TIMINGS_DIR="${CI_TIMINGS_DIR:-$PWD/ci-timings}"
mkdir -p "$CI_TIMINGS_DIR"
_record_phase() {
    printf '{"tier":"%s","outcome":"%s","seconds":%s}\n' "$1" "$2" "$3" >> "$CI_TIMINGS_DIR/tiers.jsonl"
}
# phase NAME CMD...: run CMD, record its wall time and outcome, return its status.
phase() {
    local name="$1" rc=0 t0=$SECONDS
    shift
    "$@" || rc=$?
    _record_phase "$name" "$([ "$rc" -eq 0 ] && echo pass || echo fail)" "$((SECONDS - t0))"
    return "$rc"
}

# Where runner-deps.sh's `nix profile install` puts flake tools (mcp-conformance, materializer, ruff).
export PATH="$PATH:$HOME/.nix-profile/bin"

# Nothing this job builds belongs on the disk prod runs from (de-3mo). Which
# disk that is on the runner box is host config, not a repo constant, so it
# comes from ~/.config/mtgc/store.env; unconfigured, this is a no-op and
# everything uses Podman's default store exactly as before.
#
# Activating it once here is enough because everything below runs in this
# shell's process tree -- including `uv run pytest`, whose conftests shell out
# to `podman port` and `podman exec` and would otherwise look in the default
# store. As separate workflow steps this needed re-exporting through
# GITHUB_PATH/GITHUB_ENV, since Actions runs each step in a fresh shell.
# shellcheck source=deploy/store-lib.sh
. deploy/store-lib.sh
mtgc_store_load_config
mtgc_store_activate

# The old workflow tore the instance down in an `if: always()` step, so a run
# that failed anywhere still cleaned up. A trap is that, and it also covers a
# hand-run interrupted partway.
GATE_PROBE_FILE=""
GATE_PIDS=()
UNIT_PID=""
UNIT_LOG=""
AUTH_DIR=""
_ci_cleanup() {
    bash deploy/teardown.sh "$INSTANCE" --purge >/dev/null 2>&1 || true
    if [ -s "${GATE_PROBE_FILE:-}" ]; then
        MTGC_STORE_ROOT="$(cat "$GATE_PROBE_FILE")" bash deploy/store-teardown.sh >/dev/null 2>&1 || true
    fi
    [ -z "${GATE_PROBE_FILE:-}" ] || rm -f "$GATE_PROBE_FILE"
    if [ -n "${UNIT_PID:-}" ] && kill -0 "$UNIT_PID" 2>/dev/null; then
        kill "$UNIT_PID" 2>/dev/null || true
    fi
    [ -z "${UNIT_LOG:-}" ] || rm -f "$UNIT_LOG"
    for _p in "${GATE_PIDS[@]:-}"; do [ -z "$_p" ] || kill "$_p" 2>/dev/null || true; done
    [ -z "${AUTH_DIR:-}" ] || rm -rf "$AUTH_DIR"
}
trap _ci_cleanup EXIT

# ---------------------------------------------------------------------------
# Tier selection (db-5sku)
# ---------------------------------------------------------------------------
# DECKDUMP_CI_TIERS: comma-separated set of tiers to run.
# Valid tiers: lint, unit, integration, ui
# Default (absent, empty, or unrecognised): all four tiers.
#
# deploy/compute-tiers.sh derives this value from the diff for pull requests;
# the workflow passes it in via the env block. ci.sh never narrows on its own
# -- absent or empty, it runs everything. An unrecognised tier name is harmless:
# _has_tier() finds no match, so the step is skipped, but the known tiers run.
DECKDUMP_CI_TIERS="${DECKDUMP_CI_TIERS:-lint,unit,integration,ui}"
[[ -z "$DECKDUMP_CI_TIERS" ]] && DECKDUMP_CI_TIERS="lint,unit,integration,ui"

_has_tier() { case ",$DECKDUMP_CI_TIERS," in *",$1,"*) return 0 ;; *) return 1 ;; esac; }
_needs_container() { _has_tier integration || _has_tier ui; }
# unit tier contains three tests that launch Chromium (test_set_browse_grid_cols,
# test_sets_page, test_sheets_page_loads) — the browser must be installed for both.
_needs_browser() { _has_tier unit || _has_tier ui; }

echo "==> Tiers: ${DECKDUMP_CI_TIERS}"

# Before anything else: are the tools this script calls actually here?
#
# podman and uv are called below and installed by neither this script nor the
# repository. That held for as long as CI only ever ran on one hand-built box.
# The first runner built by another route died at `exit code 127` -- a number,
# with no name attached, three steps in, on a VM that no longer existed by the
# time anyone read the log. deploy/runner-deps.sh is now the list, and this
# names what is missing before any of it runs (de-323).
#
# It checks; it does not install. Installing needs sudo, and a test script that
# quietly apt-installs on someone's laptop is worse than the gap it closes.
echo "==> Runner dependencies"
phase runner-deps bash deploy/runner-deps.sh --check

# Before the job writes several gigabytes: is there room? A run that fills the
# disk does not fail as a disk error -- at 697M free a cargo link reported
# `ld terminated with signal 7 [Bus error]`, which reads as a broken
# toolchain. This runs after the store is selected, so it measures the disk
# the build will actually write to (de-yef).
echo "==> Disk floor"
bash deploy/diskcheck.sh --floor "${MTGC_STORE_ROOT:-$HOME}"

# The dependency base image is keyed on uv.lock + Containerfile.deps and pulled
# from / pushed to ghcr by deploy/deps-image.sh (sp-83v558). Push only from CI,
# which hands in a token; a hand run builds locally and publishes nothing.
# The login goes to a file private to this run, never the default auth.json that
# every job running as this user shares (sp-6il9j5). Exported, so deps-image.sh's
# push authenticates with it.
if [ -n "${GHCR_TOKEN:-}" ]; then
    AUTH_DIR="$(mktemp -d)"
    export REGISTRY_AUTH_FILE="$AUTH_DIR/auth.json"
    echo '{}' > "$REGISTRY_AUTH_FILE"
    printf '%s' "$GHCR_TOKEN" | podman login ghcr.io -u "${GHCR_USER:?GHCR_USER required with GHCR_TOKEN}" --password-stdin
    export MTGC_DEPS_PUSH=1
fi

if _needs_container; then
    echo "==> Clean up stale containers and images"
    bash deploy/teardown.sh "$INSTANCE" --purge 2>/dev/null || true
    podman image prune -f 2>/dev/null || true

    # The store-isolation gate (de-3a0) is asserted on the bring-up below, not on
    # a second one: a --test bring-up must put nothing under $HOME, which on the
    # deployment box is the disk prod runs from, and nothing checked that it holds
    # until the gate did. It used to build its own throwaway image just to be
    # measured -- ~230 s of a cold build. --keep runs every assertion against the
    # build this run needs anyway and leaves the instance standing in its probe
    # store; the trap above removes both (sp-s3kd5b).
    GATE_PROBE_FILE="$(mktemp)"
fi

echo "==> Install dependencies"
phase uv-sync uv sync

# rapidocr fetches the English model on first use and does not checksum a fresh
# download, so fetch and verify before a test can be charged with a bad one.
if _has_tier unit; then
    echo "==> OCR models"
    phase ocr-models uv run python deploy/ocr_model.py
fi

if _needs_browser; then
    echo "==> Install Playwright browser"
    phase playwright-install uv run shot-scraper install
fi

# 127.0.0.1, NEVER localhost. `podman port` reports `0.0.0.0:<port>` -- an IPv4
# wildcard bind, with nothing published on ::1. On a host where `localhost`
# resolves to both families curl tries ::1 first, something accepts the
# connection there and immediately resets it, and the result is not a connection
# error but a TLS one:
#
#     * Trying [::1]:35573...
#     * TLSv1.3 (OUT), TLS handshake, Client hello (1):
#     * Send failure: Broken pipe
#     curl: (35) Send failure: Broken pipe
#
# which reads as a broken certificate and is a wrong address (de-323). The
# address is right there in the `podman port` output both this function and the
# two conftests parse; all three used to keep the port and discard it.
#
# THIS FUNCTION MUST EXPLAIN ITSELF WHEN IT GIVES UP.
#
# It used to print exactly `Server failed to start` and return 1 -- no port, no
# curl exit code, no container state, no logs. On the long-lived runner that was
# merely annoying, because the box was still there to poke at afterwards. On an
# ephemeral runner the VM is destroyed seconds later, so that one line was the
# entire record of the failure and there was no way to tell a container that had
# not been created from one that was crash-looping from one that was simply slow.
#
# So the last attempt records WHY it failed, and the give-up path dumps the state
# a person would have gone looking for. The timeout is deliberately unchanged:
# raising it would be guessing at "slow" before knowing that slow is the problem
# at all (de-323).
WAIT_TRIES="${MTGC_WAIT_TRIES:-20}"
WAIT_SLEEP="${MTGC_WAIT_SLEEP:-3}"

wait_for_server() {
    local i port curl_rc=0 port_err=""
    for i in $(seq 1 "$WAIT_TRIES"); do
        port_err="$(podman port "systemd-mtgc-${INSTANCE}" 8081/tcp 2>&1)" || port_err="${port_err}"
        port="$(printf '%s' "$port_err" | head -1 | cut -d: -f2)"
        case "$port" in ''|*[!0-9]*) port="" ;; esac
        if [ -n "$port" ]; then
            # 127.0.0.1, NEVER localhost -- see the note above wait_for_server.
            curl -skf "https://127.0.0.1:${port}/" >/dev/null 2>&1 && return 0
            curl_rc=$?
        fi
        sleep "$WAIT_SLEEP"
    done

    {
        printf '\nServer failed to start after %ss.\n\n' "$(( WAIT_TRIES * WAIT_SLEEP ))"
        printf -- '--- podman port systemd-mtgc-%s 8081/tcp ---\n%s\n' "$INSTANCE" "${port_err:-<no output>}"
        printf -- '--- resolved port: %s ---\n' "${port:-<none>}"
        if [ -n "$port" ]; then
            printf -- '--- last curl exit: %s ---\n' "$curl_rc"
            # curl 35 is an SSL CONNECT error: the TCP connection succeeded and
            # the TLS handshake did not. The exit code alone cannot separate a
            # protocol/cipher refusal from a reset, so ask for the handshake
            # itself. -k is already in use, so this is never about trust.
            printf -- '\n--- curl -kv https://127.0.0.1:%s/ ---\n' "$port"
            curl -kv --max-time 10 "https://127.0.0.1:${port}/" 2>&1 | tail -30
            printf -- '\n--- openssl s_client -connect 127.0.0.1:%s ---\n' "$port"
            openssl s_client -connect "127.0.0.1:${port}" </dev/null 2>&1 | head -30
            printf -- '\n--- local openssl ---\n'
            openssl version 2>&1
            printf -- '\n--- plain TCP reachable? ---\n'
            timeout 5 bash -c "</dev/tcp/127.0.0.1/${port}" 2>&1 \
                && echo "TCP connect to 127.0.0.1:${port} OK" \
                || echo "TCP connect to 127.0.0.1:${port} FAILED"
        fi
        printf -- '\n--- podman ps -a ---\n'
        podman ps -a 2>&1 | head -20
        printf -- '\n--- systemctl --user status mtgc-%s ---\n' "$INSTANCE"
        systemctl --user status "mtgc-${INSTANCE}" --no-pager 2>&1 | head -25
        printf -- '\n--- journalctl --user -u mtgc-%s (last 60) ---\n' "$INSTANCE"
        journalctl --user -u "mtgc-${INSTANCE}" -n 60 --no-pager 2>&1 | tail -60
        printf -- '\n--- container logs (last 60) ---\n'
        podman logs --tail 60 "systemd-mtgc-${INSTANCE}" 2>&1 | tail -60
    } >&2
    return 1
}

# Per-test timings the workflow uploads as an artifact whether the run passes or fails.
# One progress file per tier (tests/conftest.py adds the xdist worker suffix).

# Evidence that outlives the run (sp-undk0p). PR 445's gate sat 110 minutes on an idle VM,
# was cancelled, and left no log, no timings and no annotations, so the batch could not be
# attributed. Job summaries and artifacts persist when the log upload does not, so a tier
# that fails or times out writes both before ci.sh exits.
CI_EVIDENCE_DIR="${CI_EVIDENCE_DIR:-$PWD/ci-evidence}"
mkdir -p "$CI_EVIDENCE_DIR"

# Hard wall per tier, in seconds. A hang must fail the run within minutes, not hours. The
# defaults are ~1.5x the recorded green walls (full run 45-49 min, 2026-09-25 run
# 36185545409); override per tier with MTGC_CI_TIMEOUT_<TIER> after re-measuring from the
# ci-timings artifact. Their sum stays under the workflow's Run CI step timeout.
tier_timeout() {
    case "$1" in
        lint)        echo "${MTGC_CI_TIMEOUT_LINT:-300}" ;;
        unit)        echo "${MTGC_CI_TIMEOUT_UNIT:-1800}" ;;
        integration) echo "${MTGC_CI_TIMEOUT_INTEGRATION:-1200}" ;;
        ui)          echo "${MTGC_CI_TIMEOUT_UI:-2400}" ;;
        *)           echo 1800 ;;
    esac
}

# Which test was running: the last test_start in the tier's progress file(s) with no
# test_result after it (tests/conftest.py writes both).
_running_tests() {
    python3 -I - "$@" <<'PY'
import json, sys
for path in sys.argv[1:]:
    started, done = {}, set()
    for line in open(path, errors="replace"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("event") == "test_start":
            started[e["nodeid"]] = e["ts"]
        elif e.get("event") == "test_result":
            done.add(e["nodeid"])
    for n in started:
        if n not in done:
            print(f"{n}  ({path})")
PY
}

_capture_evidence() {
    local tier="$1" rc="$2" log="$3" limit="$4" out="$CI_EVIDENCE_DIR/$1" running
    mkdir -p "$out"
    cp "$log" "$out/output.log" 2>/dev/null || true
    {
        echo "== tier: $tier  exit: $rc  limit: ${limit}s"
        [ "$rc" = 124 ] || [ "$rc" = 137 ] && echo "TIMED OUT after ${limit}s"
        echo "== date: $(date -u +%FT%TZ)"
        echo "== ps (by cpu)";            ps -eo pid,ppid,stat,etime,pcpu,args --sort=-pcpu 2>&1 | head -40
        echo "== uptime";                 uptime 2>&1
        echo "== podman ps -a";           podman ps -a 2>&1 | head -30
        echo "== podman logs (last 100)"; podman logs --tail 100 "systemd-mtgc-${INSTANCE}" 2>&1 | tail -100
        echo "== journalctl mtgc-${INSTANCE} (last 100)"
        journalctl --user -u "mtgc-${INSTANCE}" -n 100 --no-pager 2>&1 | tail -100
    } > "$out/state.txt" 2>&1 || true
    # shellcheck disable=SC2046
    running="$(_running_tests $(ls .pytest_cache/progress*.jsonl 2>/dev/null) 2>/dev/null || true)"
    printf '%s\n' "$running" > "$out/running-tests.txt"
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        {
            echo "### CI tier \`$tier\` failed (exit $rc, limit ${limit}s)"
            if [ -n "$running" ]; then
                echo "Test running when it stopped:"; echo '```'; echo "$running"; echo '```'
            fi
            echo "Last 40 lines of output:"; echo '```'; tail -40 "$log"; echo '```'
        } >> "$GITHUB_STEP_SUMMARY" 2>/dev/null || true
    fi
    echo "==> Evidence for failed tier $tier written to $out" >&2
}

# Run one pytest tier under its wall, then keep its progress file(s) under the tier's name
# -- on a red tier too, since that is when the timings are wanted. pytest writes them to the
# default .pytest_cache/ (a custom PYTEST_PROGRESS_FILE would leave that dir unmade and
# tests/test_progress_file.py red); xdist workers add a -gwN suffix.
#
# `timeout` leads its own process group and signals all of it, so a hung pytest, its xdist
# workers and any child holding the pipe to `tee` all die together; -k escalates to KILL.
run_tier() {
    local tier="$1" rc=0 f limit log t0=$SECONDS
    shift
    limit="$(tier_timeout "$tier")"
    log="$CI_EVIDENCE_DIR/${tier}.log"
    rm -f .pytest_cache/progress*.jsonl
    timeout -k 30 "$limit" "$@" 2>&1 | tee "$log" || rc=$?
    # PIPESTATUS is clobbered by the `||` above; with pipefail rc is the first non-zero.
    for f in .pytest_cache/progress*.jsonl; do
        [ -e "$f" ] || continue
        cp "$f" "$CI_TIMINGS_DIR/${tier}-$(basename "$f")"
    done
    _record_phase "$tier" "$([ "$rc" -eq 0 ] && echo pass || echo fail)" "$((SECONDS - t0))"
    if [ "$rc" -ne 0 ]; then
        _capture_evidence "$tier" "$rc" "$log" "$limit"
    fi
    return "$rc"
}

# What failed, or could not run, named at the end.
FAILED=()

# The unit tier needs no container, so it runs beside the image build and the
# ci-test bring-up instead of after them (sp-mdos6i). Its output goes to a file
# and is replayed at the join, so the two streams do not interleave; the join
# fails the run with the tier's own output, never a masked status.
if _has_tier unit; then
    echo "==> Run unit tests (background, joined before integration/ui)"
    UNIT_LOG="$(mktemp)"
    run_tier unit uv run pytest tests/ -n 8 --dist loadgroup --durations=50 --ignore=tests/integration --ignore=tests/ui >"$UNIT_LOG" 2>&1 &
    UNIT_PID=$!
fi

join_unit_tier() {
    [ -n "$UNIT_PID" ] || return 0
    local rc=0
    wait "$UNIT_PID" || rc=$?
    UNIT_PID=""
    echo "==> Unit tests output"
    cat "$UNIT_LOG"
    if [ "$rc" -ne 0 ]; then
        echo "==> Unit tests FAILED (exit $rc)" >&2
        return "$rc"
    fi
}

INSTANCE_UP=1
if _needs_container; then
    echo "==> Build and start test container (container-store isolation gate)"
    # This instance holds no Anthropic key: its demo photos, read while setup.sh
    # loads them, and the integration tier's uploads need the offline fake agent.
    if MTGC_FAKE_AGENT=1 phase container-build bash deploy/store-isolation-gate.sh --keep "$GATE_PROBE_FILE" "$INSTANCE"; then
        # Everything below talks to the instance in the probe store it was built in.
        # adopt only names the store; activate puts the podman shim on PATH, which is
        # what makes `podman port/ps/logs` below look there and not in the default store.
        mtgc_store_adopt_instance "$INSTANCE"
        mtgc_store_activate

        echo "==> Wait for server"
        phase wait-for-server wait_for_server || INSTANCE_UP=0
    else
        INSTANCE_UP=0
    fi
fi

if _has_tier lint; then
    echo "==> Lint"
    phase lint ruff check mtg_collector/ || FAILED+=(lint)
fi

join_unit_tier || FAILED+=(unit)

# No instance: what needs one is named as not run, and is as red as a failure.
if [ "$INSTANCE_UP" -eq 0 ]; then
    for _t in integration ui; do
        if _has_tier "$_t"; then
            FAILED+=("$_t (did not run: the test instance could not be built or started)")
        fi
    done
fi

if _has_tier integration && [ "$INSTANCE_UP" -eq 1 ]; then
    echo "==> Run integration tests"
    run_tier integration uv run pytest tests/integration/ --durations=50 --instance "$INSTANCE" || FAILED+=(integration)
fi

# The two gates below start their own containers and volumes and only read the built image
# (and, for handles.sh's last check, the standing instance), so they run beside the UI tier
# rather than after the integration tier. Output is replayed at the join.
GATE_LOGS=()
GATE_NAMES=()
start_gate() {
    local name="$1" log
    shift
    log="$(mktemp)"
    phase "$name" "$@" >"$log" 2>&1 &
    GATE_PIDS+=("$!")
    GATE_LOGS+=("$log")
    GATE_NAMES+=("$name")
}

join_gates() {
    local i rc
    for i in "${!GATE_PIDS[@]}"; do
        rc=0
        wait "${GATE_PIDS[$i]}" || rc=$?
        echo "==> Gate output"
        cat "${GATE_LOGS[$i]}"
        rm -f "${GATE_LOGS[$i]}"
        if [ "$rc" -ne 0 ]; then
            echo "==> Gate FAILED (exit $rc)" >&2
            FAILED+=("${GATE_NAMES[$i]}")
        fi
    done
    GATE_PIDS=()
}

if _has_tier integration && [ "$INSTANCE_UP" -eq 1 ]; then
    # The multi-tenant front door against a real container and a real JWKS
    # server (sp-0knuwi). The pytest half of the isolation gate,
    # tests/test_isolation_gate.py, runs in the unit tier above.
    echo "==> Isolation gate: handles.sh (background, joined after ui)"
    start_gate handles bash deploy/handles.sh

    # The tenant zone's governance against a MinIO standing in for the bucket
    # (lakehouse bead 10): every claim seen green and red.
    echo "==> Tenant-zone governance gate: tests/lake/tenant_zone.sh (background)"
    start_gate tenant-zone bash tests/lake/tenant_zone.sh
fi

if _has_tier ui && [ "$INSTANCE_UP" -eq 1 ]; then
    echo "==> Run UI scenario tests"
    run_tier ui uv run pytest tests/ui/ --durations=50 --instance "$INSTANCE" || FAILED+=(ui)
fi

join_gates

if [ "${#FAILED[@]}" -gt 0 ]; then
    {
        echo "### CI FAILED"
        printf -- '- %s\n' "${FAILED[@]}"
    } | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}" >&2
    exit 1
fi
