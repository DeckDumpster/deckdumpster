#!/usr/bin/env bash
#
# Set up an MTGC container instance (rootless Podman).
# No sudo required — runs entirely as the current user.
# Run from within the repo clone for this instance.
#
# Prerequisites (one-time, requires sudo):
#   sudo apt install podman
#   loginctl enable-linger $USER
#
# Usage:
#   bash deploy/setup.sh <instance> [port] [--init] [--test] [--http-port <p>] [--tls-certs <dir>]
#
# Examples:
#   bash deploy/setup.sh prod 8081        # pin the host port (recorded; sticky)
#   bash deploy/setup.sh feature-xyz      # no port: Podman assigns one at start
#   bash deploy/setup.sh test --init      # build + initialize data volume with demo data
#   bash deploy/setup.sh ui-test --test   # fast setup from pre-built fixture (~seconds)
#   bash deploy/setup.sh prod 8081 --http-port 8083   # also publish plain HTTP on 127.0.0.1:8083
#   bash deploy/setup.sh prod 8081 --tls-certs ~/.config/mtgc/certs   # mount host certs at /certs
#
# --http-port publishes the container's plaintext listener on the LOOPBACK
# interface only (127.0.0.1). It is for a host-local origin such as cloudflared;
# nothing off-host can reach it. Omit it and the generated unit is unchanged.
#
# --tls-certs mounts a host directory of externally-obtained certificates (e.g.
# from `tailscale cert`) at /certs inside the container, READ-ONLY. The app only
# ever reads them — point MTGC_TLS_CERT / MTGC_TLS_KEY in the instance env file
# at paths under /certs to use them. Omit it and the generated unit is unchanged.
#
# Both flags are STICKY, and so is an explicitly given [port]: they are recorded
# in the instance env file as MTGC_HTTP_PUBLISH_PORT / MTGC_TLS_CERTS_DIR /
# MTGC_PUBLISH_PORT and re-applied when omitted, so deploy.sh regenerating a
# missing Quadlet reproduces the unit rather than silently dropping the publish,
# the mount, or the pinned HTTPS host port. An explicit value overrides the
# record; delete the line to drop the setting.
#
# Container storage: rootless Podman's default store lives under $HOME, which on
# the deployment box is the same disk prod runs from. Set MTGC_STORE_ROOT=<dir>
# to build this instance's image and volume into an alternate store instead.
# With no store named anywhere this script behaves exactly as it did before
# deploy/store-lib.sh existed. See deploy/store-lib.sh.
#
# A box can name its non-prod store once, in ~/.config/mtgc/store.env, and this
# script reads it for every instance EXCEPT prod — see "Container store" below
# for why the exception is by name rather than by not reading the file at all.
#
# Memory: every instance EXCEPT prod is generated with a MemoryMax ceiling, so
# an ephemeral instance cannot take the box (and with it the CI runner) down.
# Prod is excluded by name — see "Memory ceiling" below.
#
# Env file:
#   Copies from ~/.config/mtgc/default.env if it exists (set this up once
#   with your API key). Falls back to .env.example (needs manual editing).
#
set -euo pipefail

# Ensure XDG_RUNTIME_DIR is set (required for systemctl --user).
# CI runners and non-interactive sessions often lack this.
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# --- Parse arguments ---

INIT=false
TEST=false
HTTP_PORT=""
TLS_CERTS=""
POSITIONAL=()
while [ $# -gt 0 ]; do
    case $1 in
        --init) INIT=true ;;
        --test) TEST=true ;;
        --http-port)
            if [ $# -lt 2 ]; then
                echo "ERROR: --http-port requires a port number"
                exit 1
            fi
            HTTP_PORT="$2"
            shift
            ;;
        --tls-certs)
            if [ $# -lt 2 ]; then
                echo "ERROR: --tls-certs requires a directory"
                exit 1
            fi
            TLS_CERTS="$2"
            shift
            ;;
        *) POSITIONAL+=("$1") ;;
    esac
    shift
done

if [ ${#POSITIONAL[@]} -lt 1 ]; then
    echo "Usage: bash deploy/setup.sh <instance> [port] [--init] [--test] [--http-port <p>] [--tls-certs <dir>]"
    echo "Example: bash deploy/setup.sh prod 8081"
    echo "         bash deploy/setup.sh test --init    # build + init data with demo dataset"
    echo "         bash deploy/setup.sh ui-test --test # fast setup from pre-built fixture"
    echo "         bash deploy/setup.sh prod 8081 --http-port 8083  # + plain HTTP on 127.0.0.1"
    echo "         bash deploy/setup.sh prod 8081 --tls-certs ~/.config/mtgc/certs  # + read-only certs at /certs"
    exit 1
fi

INSTANCE="${POSITIONAL[0]}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=deploy/install-host-lib.sh
. "$SCRIPT_DIR/install-host-lib.sh"
mtgc_require_install_host "$INSTANCE"

SERVICE_NAME="mtgc-${INSTANCE}"
QUADLET_DIR="$HOME/.config/containers/systemd"
MTGC_CONFIG="$HOME/.config/mtgc"
ENV_FILE="${MTGC_CONFIG}/${INSTANCE}.env"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# --- Recorded render inputs ---
#
# deploy.sh regenerates a missing Quadlet by re-running this script with the
# instance name and nothing else. --http-port, --tls-certs and the positional
# port are inputs to the render, so unless they are recorded the regenerated
# unit silently loses the plaintext publish, the cert mount and the pinned HTTPS
# host port. Record them in the instance env file — the same place
# MTGC_TLS_CERT / MTGC_TLS_KEY already live — and fall back to the recorded
# value when the argument is omitted. An explicit value always wins; to drop a
# setting, delete its line from the env file and re-run.

recorded() {
    # Last assignment wins, matching how systemd reads an EnvironmentFile.
    [ -f "$ENV_FILE" ] || return 0
    sed -n "s/^$1=//p" "$ENV_FILE" | tail -1
}

[ -n "$HTTP_PORT" ] || HTTP_PORT="$(recorded MTGC_HTTP_PUBLISH_PORT)"
[ -n "$TLS_CERTS" ] || TLS_CERTS="$(recorded MTGC_TLS_CERTS_DIR)"

# The directory must already exist: Podman would otherwise create it as an empty
# root-owned mount point and the container would start with no certificate to read.
if [ -n "$TLS_CERTS" ] && [ ! -d "${TLS_CERTS/#%h/$HOME}" ]; then
    echo "ERROR: --tls-certs directory does not exist: $TLS_CERTS"
    exit 1
fi

# --- Port assignment ---

# The explicit HTTPS host port is recorded for the same reason the two flags are
# (de-f2d). Without it, regeneration renders PublishPort=:8081 and the instance
# comes back on a random high port — silently, because deploy.sh's health check
# discovers the port from `podman port` and so still passes, while every
# bookmark, reverse proxy, tunnel route and firewall rule pinned to the old port
# breaks. PORT=0 is the auto-assign sentinel, never a recorded value: an
# instance created without a port records no line and keeps rendering ":8081".
if [ ${#POSITIONAL[@]} -ge 2 ]; then
    PORT="${POSITIONAL[1]}"
else
    PORT="$(recorded MTGC_PUBLISH_PORT)"
    # Nothing recorded — let the OS assign an available port at container start.
    [ -n "$PORT" ] || PORT=0
    # prod always publishes 8081 (sp-972mdc); mirrors mtgc_converge_quadlet.
    if [ "$PORT" = "0" ] && [ "$INSTANCE" = "prod" ]; then PORT=8081; fi
fi

echo "==> MTGC deployment setup"
echo "    Instance: $INSTANCE"
if [ "$PORT" = "0" ]; then
    echo "    Port:     (auto-assign)"
else
    echo "    Port:     $PORT"
fi
if [ -n "$HTTP_PORT" ]; then
    echo "    HTTP:     127.0.0.1:$HTTP_PORT (plaintext, loopback only)"
fi
if [ -n "$TLS_CERTS" ]; then
    echo "    Certs:    $TLS_CERTS -> /certs (read-only)"
fi
echo "    Service:  $SERVICE_NAME"
echo "    Repo:     $REPO_DIR"

# --- Prerequisites ---

if ! command -v podman &>/dev/null; then
    echo "ERROR: podman not found. Install it first:"
    echo "  sudo apt install podman"
    exit 1
fi

echo "    podman: $(podman --version)"

# --- Container store ---
#
# Alternate container store (de-3mo). No-op unless a store is named, by the
# environment or by the box's ~/.config/mtgc/store.env.
#
# An instance that already exists keeps the store it already lives in, for the
# same reason it keeps the --http-port and --tls-certs it was created with:
# re-running setup.sh is how unit-file changes reach it, and that must not
# silently move its image and volume into whatever store the calling shell had
# activated, leaving the real ones behind with the unit no longer pointing at
# them. A store passed explicitly still wins, so moving an instance on purpose
# still works.
#
# PROD IS EXCLUDED BY NAME (de-oqu). Where prod's 19 G data volume lives is not
# something a host config file gets to change, and de-3mo bought that guarantee
# by having this script never read store.env at all — CI was the only reader.
# The cost was that MTGC_STORE_ROOT was enforced on the CI path only: the
# documented, and by far the most common, way to bring an instance up is a
# by-hand
#
#     bash deploy/setup.sh <instance> --test
#
# which does not go through .github/workflows/ci.yml and so kept writing a
# gigabyte per build to the disk prod runs from unless the caller remembered to
# export the variable. "Remember to export it" is the same convention-decays
# failure mode the store work exists to kill, and it decayed in the direction
# that fills /.
#
# So the guarantee is now made positively — `prod` never reads the file — rather
# than by the file being unreadable. It is the same boundary the rest of the
# repo already draws (deploy/README.md and CLAUDE.md both say any instance name
# except `prod` is safe), and it is checked in tests/test_deploy_store.py. An
# explicit MTGC_STORE_ROOT in the environment still wins for every instance
# including prod, so a deliberate relocation is still possible and an explicit
# empty value is still how a single run opts back out.
#
# Order matters. adopt runs FIRST so that an existing instance's unit — which
# answers "the default store" as positively as it answers "that one over there"
# — outranks the host config; store.env only gets a say when nothing else has
# decided, which is exactly the fresh-instance case.
# shellcheck source=deploy/store-lib.sh
. "$SCRIPT_DIR/store-lib.sh"
mtgc_store_adopt_instance "$INSTANCE"
if [ "$INSTANCE" != "prod" ]; then
    mtgc_store_load_config
fi
mtgc_store_activate

if ! loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q "Linger=yes"; then
    echo "WARNING: linger not enabled — services will stop when you log out."
    echo "  Fix with: loginctl enable-linger $USER  (may need sudo)"
fi

# --- Env file ---

if [ ! -f "$ENV_FILE" ]; then
    mkdir -p "$MTGC_CONFIG"
    if [ -f "${MTGC_CONFIG}/default.env" ]; then
        echo "==> Creating $ENV_FILE from default.env..."
        cp "${MTGC_CONFIG}/default.env" "$ENV_FILE"
    else
        echo "==> Creating $ENV_FILE from .env.example..."
        echo "    NOTE: Set ANTHROPIC_API_KEY in $ENV_FILE before starting."
        echo "    (Create ~/.config/mtgc/default.env to skip this for future instances.)"
        cp "$REPO_DIR/.env.example" "$ENV_FILE"
    fi
    chmod 600 "$ENV_FILE"
else
    echo "    $ENV_FILE already exists, skipping"
fi

# Record the render inputs resolved above so the next regeneration reproduces
# this unit. Rewriting in place (rather than mv) keeps the file's 600 mode.
record() {
    local key="$1" value="$2" tmp
    tmp="$(mktemp)"
    grep -v "^${key}=" "$ENV_FILE" > "$tmp" || true
    if [ -n "$value" ]; then
        echo "${key}=${value}" >> "$tmp"
    fi
    cat "$tmp" > "$ENV_FILE"
    rm -f "$tmp"
}

record MTGC_HTTP_PUBLISH_PORT "$HTTP_PORT"
record MTGC_TLS_CERTS_DIR "$TLS_CERTS"
if [ "$PORT" = "0" ]; then
    record MTGC_PUBLISH_PORT ""
else
    record MTGC_PUBLISH_PORT "$PORT"
fi

# --- Offline fake agent (test instances only) ---
#
# A CI instance holds no Anthropic key, so its photos are read by the fake agent.
# A caller asks with MTGC_FAKE_AGENT in the environment. It is settled here,
# before the data load, because `setup --demo` reads the demo photos as it loads
# them (sp-jzjqig). Never prod.
FAKE_AGENT=()
if [ "$TEST" = "true" ] && [ "$INSTANCE" != "prod" ] && [ -n "${MTGC_FAKE_AGENT:-}" ]; then
    record MTGC_FAKE_AGENT 1
    FAKE_AGENT=(-e MTGC_FAKE_AGENT=1)
fi

# --- Tenant-secret master key ---
#
# `mtg tenant set-key` stores each tenant's Anthropic key encrypted under this.
# Generated once and NEVER replaced: a new key makes every stored one
# unreadable. See deploy/README.md "The tenant-secret master key". The value
# goes straight to the file, never to stdout. keycrypt.py is run by path: it is
# stdlib-only, so the host needs none of the app's dependencies.
#
# After the record calls above, which leave the file newline-terminated.
if ! grep -Eq '^[[:space:]]*MTGC_MASTER_KEY(_FILE)?=' "$ENV_FILE"; then
    MASTER_KEY="$(python3 -I -c 'import runpy, sys; print(runpy.run_path(sys.argv[1])["generate_master_key"]())' \
        "$REPO_DIR/mtg_collector/tenancy/keycrypt.py")"
    echo "MTGC_MASTER_KEY=${MASTER_KEY}" >> "$ENV_FILE"
    echo "==> Generated a tenant-secret master key in $ENV_FILE. Back it up."
fi

# --- Host-wide container-store config (de-3mo) ---
#
# Which disk non-prod container storage belongs on is a fact about THIS box, so
# it is host config rather than a repo constant — and it is scaffolded
# commented-out so a new box has the knob visible instead of undiscoverable.
# Read above for every instance except prod (de-oqu).
STORE_ENV="${MTGC_CONFIG}/store.env"
if [ ! -f "$STORE_ENV" ]; then
    mkdir -p "$MTGC_CONFIG"
    cat > "$STORE_ENV" <<'EOF'
# Host-wide container-store config for MTGC (de-3mo).
#
# Rootless Podman keeps images, layers and volumes under $HOME. Where $HOME
# shares a disk with something that must not run out of space — on this
# project's deployment box, prod itself — name a directory on another
# filesystem here and non-prod container storage goes there instead.
#
# Read by deploy/setup.sh for every instance EXCEPT prod, and by
# .github/workflows/ci.yml and deploy/store-teardown.sh. An explicit
# MTGC_STORE_ROOT in the environment wins over this file, including an explicit
# empty one (that is how a single run opts back out). Left commented out,
# everything uses Podman's default store — which is what prod uses, always, on
# every box, whatever this file says.
#
# To delete the store named here, run deploy/store-teardown.sh. NEVER
# `podman system reset`: it is not scoped by --root/--runroot, and aimed at a
# throwaway store it took prod down.
#MTGC_STORE_ROOT=/big/disk/mtgc-nonprod-store
EOF
    echo "    Wrote ${STORE_ENV} (container store; commented out = Podman's default)."
fi

# --- Build container image ---

echo "==> Building container image (mtgc:latest)..."
DEPS_IMAGE="$(bash "$SCRIPT_DIR/deps-image.sh")"
podman build -t mtgc:latest -f "$REPO_DIR/Containerfile" \
    --build-arg "DEPS_IMAGE=$DEPS_IMAGE" "$REPO_DIR"
podman tag mtgc:latest "mtgc:${INSTANCE}"

# --- Generate and install Quadlet ---

QUADLET_FILE="${QUADLET_DIR}/${SERVICE_NAME}.container"
echo "==> Installing Quadlet: $QUADLET_FILE"
mkdir -p "$QUADLET_DIR"

# When PORT=0 (auto-assign), use ":8081" so Podman picks an available host port.
# Otherwise use "PORT:8081" to bind a specific host port.
if [ "$PORT" = "0" ]; then
    PORT_MAPPING=":8081"
else
    PORT_MAPPING="${PORT}:8081"
fi

# --- Memory ceiling (de-4u8g) ---
#
# EVERY INSTANCE EXCEPT prod GETS ONE. On 2026-08-27 the CI runner was
# OOM-killed with ~10 polecats in flight; it does not auto-restart, so CI was
# dead for ~24 h while 24 PRs queued checks that never ran and main froze. The
# runner unit is being hardened separately, and that limit does not reach these
# containers at all: each instance is its own mtgc-<instance>.service with its
# own cgroup, so a ceiling on the runner bounds everything except the processes
# actually holding the memory.
#
# PROD IS EXCLUDED BY NAME, the same way it is excluded from store.env
# (de-oqu) — stated positively, as "prod never gets a ceiling", rather than as a
# guard somewhere that could stop matching. Prod is the one instance whose
# working set is not something this repo gets to guess at, and it is the one
# instance where an OOM kill is an outage rather than a failed test.
#
# MemoryMax and nothing else. It is the bound; the kernel reclaims page cache
# before it OOM-kills, so a MemoryHigh beside it would be a second number to
# keep in sync that buys throttling instead of a kill — and a CI container that
# has gone slow is harder to read than one that has died.
#
# 2G is ~8x measured: a --test instance peaked at 257 MB (cgroup memory.peak)
# across the whole 158-test integration suite, which is the heaviest thing CI
# points at one. The number is deliberately not a knob — one constant here, read
# on the next setup.sh run, and a one-off needs a `systemctl --user edit` drop-in
# rather than a flag every caller has to remember.
MEMORY_MAX=""
if [ "$INSTANCE" != "prod" ]; then
    MEMORY_MAX="2G"
fi

# shellcheck source=deploy/units-lib.sh
. "$SCRIPT_DIR/units-lib.sh"
mtgc_scaffold_access_env "$INSTANCE"
mtgc_scaffold_oidc_env "$INSTANCE"
mtgc_scaffold_lake_env "$INSTANCE"
# The unit bind-mounts ~/.aws read-only; podman refuses a missing source.
mkdir -p "$HOME/.aws"

bash "$REPO_DIR/deploy/render-quadlet.sh" \
    "$INSTANCE" "$PORT_MAPPING" "$HTTP_PORT" "$TLS_CERTS" "$MEMORY_MAX" \
    "$REPO_DIR/deploy/mtgc.container" > "$QUADLET_FILE"

# systemd does not inherit our PATH, so the shim that scopes every podman call
# in this script cannot reach the unit — the flags go in the file. A no-op with
# no store active, which is what keeps prod's unit byte-identical.
mtgc_store_stamp_unit "$QUADLET_FILE"

# Conditionally mount shared reference volume if it exists.
# Skip for --test: test containers manage their own shared DB on the data volume.
SHARED_REF_VOL="mtgc-shared-ref"
if [ "$TEST" != "true" ] && podman volume exists "$SHARED_REF_VOL" 2>/dev/null; then
    sed -i '/^Volume=mtgc-.*-data/a Volume=mtgc-shared-ref:/shared:ro,z' "$QUADLET_FILE"
    sed -i '/^Environment=MTGC_HOME/a Environment=MTGC_SHARED_DB=/shared/shared.sqlite' "$QUADLET_FILE"
    echo "    Shared reference volume detected — MTGC_SHARED_DB enabled"
fi

## --- Generate and install timer units ---

# Rendering lives in units-lib.sh because deploy.sh installs the same units on
# every redeploy; see the header there for why it has to (de-46k).
# shellcheck source=deploy/units-lib.sh
. "$SCRIPT_DIR/units-lib.sh"
mtgc_install_units "$INSTANCE" "$REPO_DIR"

# --- Optional: initialize data volume (always exercises restore.sh) ---

# Helper: package backup-able data from a volume into a tarball.
# Extracts collection.sqlite and shared.sqlite.
create_backup_tarball() {
    local volume="$1"
    local image="$2"
    local tarball_path="$3"
    local staging
    staging=$(mktemp -d)
    local temp="mtgc-export-$$"

    podman run -d --name "$temp" \
        -v "${volume}:/data:Z" \
        --entrypoint sleep "$image" infinity >/dev/null

    podman cp "$temp:/data/collection.sqlite" "$staging/collection.sqlite"
    podman cp "$temp:/data/shared.sqlite" "$staging/shared.sqlite" 2>/dev/null || true
    podman rm -f "$temp" >/dev/null

    # Include shared.sqlite in the tarball if it exists (after db split)
    local tar_files="collection.sqlite"
    [ -f "$staging/shared.sqlite" ] && tar_files="$tar_files shared.sqlite"
    tar czf "$tarball_path" -C "$staging" $tar_files
    rm -rf "$staging"
}

RESTORED=false

if [ "$TEST" = "true" ]; then
    VOLUME_NAME="${SERVICE_NAME}-data"
    TEMP_VOL="${VOLUME_NAME}-setup"
    IMAGE="localhost/mtgc:${INSTANCE}"

    echo "==> Initializing data from fixture via backup/restore pipeline..."

    # 0. A real MinIO beside the instance, on a podman network the instance
    # joins, so the published-port container reaches it by name (sp-ykougm).
    # The bucket is versioned; lake.env points the instance at it. Torn down
    # by teardown.sh with the instance. It comes up before the demo load, which
    # puts the fixture images in the bucket and so needs S3 (sp-3n6ee7).
    MINIO_IMAGE="$(tr -d '[:space:]' < "$SCRIPT_DIR/minio.image")"
    S3_NET="mtgc-${INSTANCE}-net"
    S3_CTR="mtgc-${INSTANCE}-minio"
    S3_BUCKET="mtgc-${INSTANCE}-images"
    # shellcheck source=deploy/minio-test.env
    . "$SCRIPT_DIR/minio-test.env"
    S3_AK="$MINIO_TEST_ACCESS_KEY"
    S3_SK="$MINIO_TEST_SECRET_KEY"
    S3_REGION="$MINIO_TEST_REGION"
    echo "==> Starting MinIO ($S3_CTR) and a versioned bucket..."
    podman rm -f "$S3_CTR" >/dev/null 2>&1 || true
    podman network rm -f "$S3_NET" >/dev/null 2>&1 || true
    podman network create "$S3_NET" >/dev/null
    podman run -d --name "$S3_CTR" --network "$S3_NET" \
        -e MINIO_ROOT_USER="$S3_AK" -e MINIO_ROOT_PASSWORD="$S3_SK" \
        "$MINIO_IMAGE" server /data >/dev/null
    # The bucket is made from the instance's own image (boto3 is in it), which
    # also waits for MinIO to answer.
    podman run --rm --network "$S3_NET" --entrypoint python \
        -e AWS_ENDPOINT_URL="http://${S3_CTR}:9000" \
        -e AWS_ACCESS_KEY_ID="$S3_AK" -e AWS_SECRET_ACCESS_KEY="$S3_SK" \
        -e AWS_REGION="$S3_REGION" -e BUCKET="$S3_BUCKET" \
        "$IMAGE" -c "$(cat "$SCRIPT_DIR/make_versioned_bucket.py")"
    # lake.env is a test instance's alone; written whole, never merged.
    mkdir -p "$HOME/.config/mtgc/${INSTANCE}" "$HOME/.aws"
    cat > "$HOME/.config/mtgc/${INSTANCE}/lake.env" <<LAKEEOF
MTGC_LAKE_S3_BUCKET=${S3_BUCKET}
AWS_ENDPOINT_URL=http://${S3_CTR}:9000
AWS_ACCESS_KEY_ID=${S3_AK}
AWS_SECRET_ACCESS_KEY=${S3_SK}
AWS_REGION=${S3_REGION}
LAKEEOF
    chmod 600 "$HOME/.config/mtgc/${INSTANCE}/lake.env"
    sed -i "/^Environment=MTGC_HOME/a Network=${S3_NET}" "$QUADLET_FILE"
    # AWS_PROFILE=mtgc-tenant is in the unit, and botocore refuses a profile it
    # cannot find even with env keys set. The test instance gets its own aws
    # dir holding that profile instead of touching the host's ~/.aws.
    AWS_TEST_DIR="$HOME/.config/mtgc/${INSTANCE}/aws"
    mkdir -p "$AWS_TEST_DIR"
    printf '[profile mtgc-tenant]\nregion = %s\n' "$S3_REGION" > "$AWS_TEST_DIR/config"
    printf '[mtgc-tenant]\naws_access_key_id = %s\naws_secret_access_key = %s\n' \
        "$S3_AK" "$S3_SK" > "$AWS_TEST_DIR/credentials"
    chmod 600 "$AWS_TEST_DIR/config" "$AWS_TEST_DIR/credentials"
    sed -i "s|^Volume=%h/.aws:|Volume=${AWS_TEST_DIR}:|" "$QUADLET_FILE"

    # 1. Populate a temporary volume with fixture + sample data.
    #
    # It must start EMPTY. A run that dies between here and the `podman volume
    # rm` in step 3 leaves this volume behind holding a collection.sqlite that
    # `db split --prune` has already emptied of reference data; splitting that
    # again writes a shared.sqlite with zero rows in cards / printings / sets,
    # and nothing errors. The instance comes up, serves 200s, and every list
    # endpoint answers honestly about a catalogue that is not there — which
    # reads as a bug in whatever you were testing (de-8eu).
    #
    # The removal is best-effort ("if one is there, drop it"); the guarantee is
    # `volume create`, which is no longer allowed to fail quietly — a name that
    # still exists at this point is a hard error rather than a silent reuse.
    podman volume rm -f "$TEMP_VOL" >/dev/null 2>&1 || true
    podman volume create "$TEMP_VOL" >/dev/null
    podman run --rm \
        -v "${TEMP_VOL}:/data:Z" \
        -e MTGC_HOME=/data \
        --network "$S3_NET" --env-file "$HOME/.config/mtgc/${INSTANCE}/lake.env" \
        "${FAKE_AGENT[@]}" \
        --entrypoint mtg \
        "$IMAGE" \
        setup --demo --from-fixture /app/test-data.sqlite

    # 1b. Split shared reference data onto the same volume (writable).
    # Production uses a separate read-only shared volume; test containers
    # keep everything on one volume so tests can write to any table.
    echo "==> Splitting shared reference data..."
    podman run --rm \
        -v "${TEMP_VOL}:/data:Z" \
        -e MTGC_HOME=/data \
        --entrypoint mtg \
        "$IMAGE" \
        db split --shared-out /data/shared.sqlite --prune

    # 2. Set MTGC_SHARED_DB BEFORE restore (restore starts the service)
    sed -i '/^Environment=MTGC_HOME/a Environment=MTGC_SHARED_DB=/data/shared.sqlite' "$QUADLET_FILE"
    # Every edit to the unit is made by now; restore.sh starts the service and
    # systemd only regenerates it from the file on a reload. Reloading before the
    # edit above starts the instance with no shared catalogue (sp-3n6ee7).
    systemctl --user daemon-reload

    # 3. Package into a backup tarball
    TARBALL=$(mktemp --suffix=.tar.gz)
    echo "==> Packaging data into backup tarball..."
    create_backup_tarball "$TEMP_VOL" "$IMAGE" "$TARBALL"
    podman volume rm "$TEMP_VOL" >/dev/null

    # 4. Restore from the tarball (exercises the full restore pipeline)
    bash "$REPO_DIR/deploy/restore.sh" --yes "$TARBALL" "$INSTANCE"
    rm -f "$TARBALL"
    RESTORED=true

elif [ "$INIT" = "true" ]; then
    VOLUME_NAME="${SERVICE_NAME}-data"
    SEED_VOLUME="mtgc-seed-data"
    IMAGE="localhost/mtgc:${INSTANCE}"

    if podman volume exists "$SEED_VOLUME" 2>/dev/null; then
        echo "==> Cloning seed volume to $VOLUME_NAME..."
        podman volume create "$VOLUME_NAME" >/dev/null 2>&1 || true
        podman volume export "$SEED_VOLUME" | podman volume import "$VOLUME_NAME" -
        echo "    Done (cloned from seed volume)."
    else
        echo "==> No seed volume found — running full setup (slow)..."
        echo "    TIP: Run 'bash deploy/seed.sh' once to create a reusable seed volume."
        echo "    This downloads ~600 MB of MTGJSON data and caches Scryfall cards."
        echo "    May take 15-30 minutes on first run."
        podman volume create "$VOLUME_NAME" >/dev/null 2>&1 || true
        podman run --rm \
            -v "${VOLUME_NAME}:/data:Z" \
            -e MTGC_HOME=/data \
            --entrypoint mtg \
            "$IMAGE" \
            setup --demo
    fi

    # Round-trip through backup/restore to exercise the restore pipeline.
    # Non-backup data (AllPrintings.json, Scryfall cache) stays on the volume
    # untouched — restore only overwrites collection.sqlite and image dirs.
    TARBALL=$(mktemp --suffix=.tar.gz)
    echo "==> Exercising backup/restore pipeline..."
    create_backup_tarball "$VOLUME_NAME" "$IMAGE" "$TARBALL"
    bash "$REPO_DIR/deploy/restore.sh" --yes "$TARBALL" "$INSTANCE"
    rm -f "$TARBALL"
    RESTORED=true
fi

echo ""
echo "==> Setup complete!"
echo ""
if [ "$RESTORED" = "true" ]; then
    echo "  Status:     running (started during restore)"
    echo "  Port:       podman port systemd-${SERVICE_NAME}"
else
    echo "  Start:      systemctl --user start $SERVICE_NAME"
    echo "  Port:       podman port systemd-${SERVICE_NAME}"
    echo "  Init data:  podman exec -it systemd-${SERVICE_NAME} mtg setup"
fi
echo "  Logs:       journalctl --user -u $SERVICE_NAME -f"
# Installed but not armed — every one of these is a per-instance decision, and
# listing them from the same place they were rendered from means a timer this
# repo gains cannot go missing from the hint.
while IFS= read -r UNIT_PREFIX; do
    echo "  Enable:     systemctl --user enable --now ${UNIT_PREFIX}-${INSTANCE}.timer"
done <<< "$(mtgc_units_list "$REPO_DIR")"
echo "  Teardown:   bash deploy/teardown.sh $INSTANCE"
