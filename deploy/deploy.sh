#!/usr/bin/env bash
#
# Rebuild and restart a single MTGC instance.
# Run from within the repo clone for this instance.
#
# Usage:
#   bash deploy/deploy.sh <instance>
#
# Example:
#   bash deploy/deploy.sh prod
#
set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage: bash deploy/deploy.sh <instance>"
    echo "Example: bash deploy/deploy.sh prod"
    exit 1
fi

INSTANCE="$1"
SERVICE_NAME="mtgc-${INSTANCE}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=deploy/install-host-lib.sh
. "$SCRIPT_DIR/install-host-lib.sh"
mtgc_require_install_host "$INSTANCE"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

cd "$REPO_DIR"

# Ensure XDG_RUNTIME_DIR is set (required for systemctl --user).
# CI runners and non-interactive sessions often lack this.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# Build into the store this instance actually lives in, read from its Quadlet
# unit (de-3mo). Without this, a deploy run from a shell that had activated an
# alternate store would build and tag there while the unstamped unit kept
# systemd on the default store — the restart succeeds and goes on serving the
# OLD image. prod's unit carries no store, so prod builds where it always did.
# shellcheck source=deploy/store-lib.sh
. "$SCRIPT_DIR/store-lib.sh"
mtgc_store_adopt_instance "$INSTANCE"
mtgc_store_activate

# A production cutover may hold this instance behind a freeze marker
# (deploy/freeze.sh). Refuse before building anything, and again right before the
# restart, since the build can take minutes. Red on purpose: a silent skip would
# read as a deployed merge (sp-4vlkdc).
bash "$SCRIPT_DIR/freeze.sh" check "$INSTANCE"

QUADLET_FILE="$HOME/.config/containers/systemd/${SERVICE_NAME}.container"

# Nothing else may write MTGC build images to Podman's default store while this
# build runs. Prod builds there — that is the disk it runs from — and since
# 4c5d9b2 gave deploys their own runner on the same box, a PR's
# store-isolation-gate.sh run overlaps this one. On 2026-08-30 21:38 the gate
# read three of this build's in-flight layers as a leak and `podman rmi -f`'d
# them mid-build; the deploy died with "layer not known" and that merge never
# reached prod. See mtgc_default_store_lock in store-lib.sh for why the two
# cannot be told apart after the fact.
#
# Only when this instance builds into the DEFAULT store. A non-prod instance has
# a store of its own, contends with nobody, and should not queue behind CI.
#
# Failing here is deliberate, and it is the one place this script prefers a red
# deploy to a completed one: the alternative is building on layers a gate is
# about to delete, which is the exact failure above and produces a deploy that
# reports success while prod serves the old image. The default 30 minutes is
# roughly six gate runs, so reaching it means the lock is held by something
# stuck rather than something working.
HELD_STORE_LOCK=false
DEPLOY_LOCK_TIMEOUT="${MTGC_DEPLOY_LOCK_TIMEOUT:-1800}"
if [ -z "${MTGC_STORE_ROOT:-}" ]; then
    echo "==> Waiting for the default-store build lock..."
    if mtgc_default_store_lock "$DEPLOY_LOCK_TIMEOUT"; then
        HELD_STORE_LOCK=true
    else
        echo "==> DEPLOY FAILED: no default-store build lock after ${DEPLOY_LOCK_TIMEOUT}s." >&2
        echo "    Something else is writing MTGC images to ${HOME}/.local/share/containers." >&2
        echo "    Lock: $MTGC_DEFAULT_STORE_LOCK_FILE" >&2
        if command -v fuser >/dev/null 2>&1; then
            echo "    Held by: $(fuser "$MTGC_DEFAULT_STORE_LOCK_FILE" 2>&1 | tr -d '\n')" >&2
        fi
        exit 1
    fi
fi

# If Quadlet doesn't exist yet, delegate to setup.sh for initial install.
# Passing only the instance name is safe: setup.sh reloads --http-port,
# --tls-certs and the explicit HTTPS host port from MTGC_HTTP_PUBLISH_PORT /
# MTGC_TLS_CERTS_DIR / MTGC_PUBLISH_PORT in the instance env file, so a
# regenerated unit keeps the plaintext publish, the cert mount and the port it
# was created on instead of silently dropping them. The port matters most
# quietly of the three: the health check below discovers the port from
# `podman port`, so a moved instance still reports healthy.
if [ ! -f "$QUADLET_FILE" ]; then
    echo "==> No Quadlet found for $INSTANCE, running initial setup..."
    bash "$SCRIPT_DIR/setup.sh" "$INSTANCE"
    echo "==> Starting $SERVICE_NAME..."
    systemctl --user start "$SERVICE_NAME"
else
    # Converge the installed Quadlet to this checkout's render before building,
    # so a refusal costs nothing. setup.sh only runs for a MISSING unit, so
    # without this a template change never reached an existing instance
    # (sp-ymom8y).
    # shellcheck source=deploy/units-lib.sh
    . "$SCRIPT_DIR/units-lib.sh"
    mtgc_converge_quadlet "$INSTANCE" "$REPO_DIR"

    echo "==> Building container image (mtgc:latest)..."
    DEPS_IMAGE="$(bash "$SCRIPT_DIR/deps-image.sh")"
    podman build -t mtgc:latest -f Containerfile \
        --build-arg "DEPS_IMAGE=$DEPS_IMAGE" \
        --build-arg "BUILD_ID=$(git -C "$REPO_DIR" rev-parse HEAD)" .
    podman tag mtgc:latest "mtgc:${INSTANCE}"

    # Reinstall the timer units from this checkout. deploy.sh runs setup.sh
    # only when the Quadlet is missing (above), so for an instance that already
    # exists this is the ONLY path a unit added to the repo can travel — and
    # without it, it travelled none. prod ran for months with
    # mtgc-catalog-check, mtgc-catalog-refresh and mtgc-diskcheck absent from
    # the host entirely, each of them a feature that had landed on main and
    # deployed (de-46k).
    #
    # Unconditional because it is safe to be: it rewrites unit files, never
    # enable state, so an armed timer stays armed and a disarmed one stays
    # disarmed. Arming is still a per-instance decision made once, by hand.
    echo "==> Installing timer units from this checkout..."
    # shellcheck source=deploy/units-lib.sh
    . "$SCRIPT_DIR/units-lib.sh"
    # Ends in `systemctl --user daemon-reload`, which is also what picks up any
    # Quadlet change — hence no second reload here.
    mtgc_install_units "$INSTANCE" "$REPO_DIR"
    # The Quadlet names access.env without a leading '-', so it must exist
    # before the restart below.
    mtgc_scaffold_access_env "$INSTANCE"
    mtgc_scaffold_oidc_env "$INSTANCE"
    # A filled oidc.env gains the keys this checkout can derive; one missing a
    # secret stops the deploy here, before the restart (sp-oqatp3).
    python3 "$SCRIPT_DIR/oidc_env_keys.py" converge "$INSTANCE"
    mtgc_scaffold_lake_env "$INSTANCE"

    # A unit that hit its start limit is `failed`, and systemd will not restart
    # it out of that state on its own — the point of the limit (de-z9xj). This
    # redeploy is the fix for whatever caused it, so clear the counter first. A
    # no-op on a healthy unit, and `|| true` because a unit that has never
    # failed makes this an error on some systemd versions.
    systemctl --user reset-failed "$SERVICE_NAME" >/dev/null 2>&1 || true
    systemctl --user reset-failed "mtgc-materializer-${INSTANCE}.service" >/dev/null 2>&1 || true

    # The replication dependency and its units travel with the deploy that
    # needs them (sp-5sq7wk): installed-but-disabled units and a missing binary
    # left production tenants with no backup for a day. Installed before the
    # restart so a failed download stops the deploy, not the site afterwards.
    # Only an instance with tenant databases has anything to replicate.
    if bash "$SCRIPT_DIR/replication-doctor.sh" --detect "$INSTANCE"; then
        bash "$SCRIPT_DIR/litestream-install.sh"
    fi
    export PATH="${MTGC_LITESTREAM_BIN_DIR:-$HOME/.local/bin}:$PATH"

    bash "$SCRIPT_DIR/freeze.sh" check "$INSTANCE"

    # The shared card catalogue is migrated only by a writer, never through a
    # tenant connection, so the new build would otherwise read columns the
    # catalogue lacks until the midnight import (sp-ndvq3a). Upgrade it with the
    # new image BEFORE the restart: the old build is still serving, and a failure
    # here stops the deploy (set -e) with the catalogue at its old version, since
    # the version is recorded last. Safe beside the import: SQLite serialises the
    # two writers and the migrations are idempotent.
    echo "==> Upgrading the card catalogue with the new image..."
    podman run --rm -v "mtgc-${INSTANCE}-data:/data:Z" \
        -e MTGC_HOME=/data -e MTGC_SHARED_DB= \
        --entrypoint mtg "mtgc:${INSTANCE}" db upgrade-catalogue

    echo "==> Restarting $SERVICE_NAME..."
    systemctl --user restart "$SERVICE_NAME"

    # Reclaim disk from the previous image layers. Each build leaves the
    # prior `mtgc:latest` content dangling once the tag moves. Without this
    # the host accumulates ~1 GB per deploy and eventually fills the disk,
    # which is what historically broke nightly backups (no room to stage
    # the SQLite snapshot).
    echo "==> Pruning dangling images..."
    podman image prune -f >/dev/null 2>&1 || true

    # And what nothing else removes: stale build caches and this repo's own old
    # unused images. A deploy was refused at the disk floor with 17G of cache on
    # / that nothing owned (sp-nj3mgb). The kept refs are what is being served
    # and built from.
    echo "==> Reclaiming stale build caches and unused images..."
    bash "$SCRIPT_DIR/reclaim.sh" --keep mtgc:latest --keep "mtgc:${INSTANCE}" --keep "$DEPS_IMAGE"
fi

# Everything that writes to the store is done; the health check below only reads
# over HTTP. Holding the lock through it would queue a gate run behind a curl
# loop for no reason.
if [ "$HELD_STORE_LOCK" = true ]; then
    mtgc_default_store_unlock
    HELD_STORE_LOCK=false
fi

# A deploy is not green while a declared replication unit is not running.
# Enables the timers, then fails naming whichever is not up (sp-5sq7wk).
export PATH="${MTGC_LITESTREAM_BIN_DIR:-$HOME/.local/bin}:$PATH"
bash "$SCRIPT_DIR/replication-doctor.sh" --enable "$INSTANCE"

# A site that shares has its alarm and its nightly comparison: turning sharing on
# is the decision that arms them. The values are access.sharing_enabled's.
if grep -qsiE '^MTGC_SHARING=[[:space:]]*(1|true|yes|on)[[:space:]]*$' \
    "$HOME/.config/mtgc/${INSTANCE}.env" "$HOME/.config/mtgc/${INSTANCE}/access.env"; then
    systemctl --user enable --now "mtgc-materializer-check-${INSTANCE}.timer" \
        "mtgc-materializer-compare-${INSTANCE}.timer"
fi

# Wait briefly for the container to start; the listener to probe is whichever
# the instance's mode serves (origin-lib.sh; sp-iqgac5, sp-nlihgq, sp-8lil3y).
sleep 2
source "$SCRIPT_DIR/origin-lib.sh"
mtgc_origin_resolve "$INSTANCE" || {
    echo "==> Could not determine port. Check: podman port systemd-${SERVICE_NAME}"
    exit 1
}
PORT="$ORIGIN_PORT"
SCHEME="${ORIGIN_URL%%://*}"
PROBE_PATH="$ORIGIN_PROBE"
mtgc_machine_auth "$INSTANCE" || exit 1
echo "==> Listening on port $PORT ($ORIGIN_MODE)"
MAX_ATTEMPTS=15
echo "==> Health check: $SERVICE_NAME (port $PORT)..."
for i in $(seq 1 $MAX_ATTEMPTS); do
    if curl -skf --connect-timeout 3 "${MACHINE_AUTH[@]}" "${SCHEME}://localhost:${PORT}${PROBE_PATH}" > /dev/null 2>&1; then
        echo "==> Health check passed (attempt $i/$MAX_ATTEMPTS)"
        # A page that cannot load is not a deploy: read a card, a deck's cards and
        # the collection the way a person does (sp-ndvq3a).
        bash "$SCRIPT_DIR/signed-read.sh" "$INSTANCE" || exit 1
        # Installing is not arming: a plain redeploy never enables a timer.
        # The deploy workflow sets this to re-arm a serving check that was held.
        if [ "${MTGC_ARM_SERVING_CHECK:-}" = 1 ]; then
            systemctl --user enable --now "mtgc-serving-check-${INSTANCE}.timer" \
                || echo "==> WARNING: could not arm mtgc-serving-check-${INSTANCE}.timer" >&2
        fi
        # Likewise the lakehouse chain: only an explicit MTGC_ARM_LAKE_CHAIN=1 arms
        # land/derive/prices/ship/value, through chain.sh, which refuses a half-ready host.
        if [ "${MTGC_ARM_LAKE_CHAIN:-}" = 1 ]; then
            bash "$SCRIPT_DIR/chain.sh" arm "$INSTANCE" \
                || echo "==> WARNING: could not arm the lakehouse chain for $INSTANCE" >&2
        fi
        exit 0
    fi
    echo "    Attempt $i/$MAX_ATTEMPTS failed, waiting 2s..."
    sleep 2
done

echo "==> Health check FAILED after $MAX_ATTEMPTS attempts"
exit 1
