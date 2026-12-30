#!/usr/bin/env bash
#
# Is the instance answering on the listener its mode serves (sp-8lil3y), and, when
# multi-tenant, can it use its tenants' stored keys (sp-3xd0ni)?
#
# The body of mtgc-serving-check-<instance>.service. Exits 0 when alive, 1 when
# the container is down, the listener does not answer, or `mtg tenant check-keys`
# run in the container fails; the unit fails on 1.
# Resolution lives in origin-lib.sh — this carries no port of its own.
#
# Usage: serving-check.sh <instance>
set -uo pipefail

INSTANCE="${1:?usage: serving-check.sh <instance>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=origin-lib.sh
source "$SCRIPT_DIR/origin-lib.sh"

if ! mtgc_origin_alive "$INSTANCE"; then
    echo "serving-check: ${INSTANCE} FAILED" >&2
    exit 1
fi
# Asked inside the running container: its environment and its registry, and nothing about
# a tenant goes over HTTP. A published 8080 also covers a single-tenant tunnel origin;
# the command answers for the app's own mode.
if [ "$ORIGIN_MODE" = multitenant ]; then
    rc=0
    keys="$(timeout 20 podman exec "systemd-mtgc-${INSTANCE}" mtg tenant check-keys 2>&1)" || rc=$?
    printf '%s\n' "$keys" | sed 's/^/serving-check: /' >&2
    if [ "$rc" -ne 0 ]; then
        echo "serving-check: ${INSTANCE} FAILED (tenant key check exited ${rc})" >&2
        exit 1
    fi
fi
# A card, a deck's cards and the collection must load, not only /health (sp-ndvq3a).
bash "$SCRIPT_DIR/signed-read.sh" "$INSTANCE" >&2 \
    || { echo "serving-check: ${INSTANCE} FAILED (signed-in read)" >&2; exit 1; }
echo "serving-check: ${INSTANCE} OK (${ORIGIN_MODE}, ${ORIGIN_URL}${ORIGIN_PROBE})"
