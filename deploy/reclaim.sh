#!/usr/bin/env bash
#
# Reclaim disk a deploy leaves behind (sp-nj3mgb): Buildah build-cache entries
# no build has written lately, and this repo's own unused images. Both are
# recreated by the next build that wants them.
#
# Usage:
#   bash deploy/reclaim.sh --dry-run                  # preview, no changes
#   bash deploy/reclaim.sh                            # apply
#   bash deploy/reclaim.sh --keep <image ref>...      # never remove these
#
# The cache is ${TMPDIR:-/var/tmp}/buildah-cache-<uid>. It is shared by every
# project that builds on this host with `--mount=type=cache`; an entry goes only
# when nothing under it was modified in the window. Images are limited to this
# repo's build label, in the store named by MTGC_STORE_ROOT (or Podman's
# default), and are removed without -f: one that is in use or multiply tagged
# is refused by Podman and kept.
#
# deploy.sh runs this as its last step.

set -euo pipefail

MAX_AGE_DAYS=7
IMAGE_LABEL="cards.dumpster.mtgc.build=1"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

DRY_RUN=false
KEEP_REFS=()
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=true; shift ;;
        --keep)
            [ $# -ge 2 ] || { echo "reclaim: --keep needs an image ref" >&2; exit 1; }
            KEEP_REFS+=("$2"); shift 2 ;;
        -h|--help) sed -n '2,21p' "$0" | sed 's/^# \?//'; exit 0 ;;
        *) echo "reclaim: unknown argument: $1" >&2; exit 1 ;;
    esac
done

# Read before the store is activated: activation moves TMPDIR into an alternate
# store, which is also where builds into that store put their cache — so an
# inherited activation (deploy.sh's) already points here at the right one, and a
# hand run looks where the caller's own environment says.
CACHE_DIR="${TMPDIR:-/var/tmp}/buildah-cache-$(id -u)"

# shellcheck source=deploy/store-lib.sh
. "$SCRIPT_DIR/store-lib.sh"
mtgc_store_activate

# The filesystem the free-space figures describe: the cache's, or, with no
# cache, the one it would be created on.
DF_PATH="$CACHE_DIR"
[ -d "$DF_PATH" ] || DF_PATH="$(dirname "$CACHE_DIR")"
free_space() { df -h --output=avail "$DF_PATH" | tail -n1 | tr -d ' '; }
MOUNT="$(df --output=target "$DF_PATH" | tail -n1)"
FREE_BEFORE="$(free_space)"

FREED_KB=0
CACHE_COUNT=0
IMAGE_COUNT=0
KEPT_COUNT=0
FAILED_COUNT=0

if [ -d "$CACHE_DIR" ]; then
    mapfile -d '' ENTRIES < <(find "$CACHE_DIR" -mindepth 1 -maxdepth 1 -print0 | sort -z)
    for entry in "${ENTRIES[@]}"; do
        name="${entry##*/}"
        walked=true
        recent="$(find "$entry" -newermt "-${MAX_AGE_DAYS} days" -print -quit)" || walked=false
        [ -z "$recent" ] || continue
        # No output from a walk that failed is not evidence of staleness.
        if [ "$walked" = false ]; then
            echo "reclaim: cache $name could not be read; not removed"
            FAILED_COUNT=$((FAILED_COUNT + 1))
            continue
        fi
        # du exits non-zero on an unreadable subdirectory but still totals the
        # rest; the removal below is what reports such an entry.
        size="$(du -sh -- "$entry" | cut -f1)" || true
        kb="$(du -sk -- "$entry" | cut -f1)" || true
        if [ "$DRY_RUN" = true ]; then
            echo "reclaim: cache $name $size would be removed"
        elif rm -rf -- "$entry"; then
            echo "reclaim: cache $name $size removed"
        else
            echo "reclaim: cache $name removal failed"
            FAILED_COUNT=$((FAILED_COUNT + 1))
            continue
        fi
        FREED_KB=$((FREED_KB + kb))
        CACHE_COUNT=$((CACHE_COUNT + 1))
    done
else
    echo "reclaim: no build cache at $CACHE_DIR"
fi

# --- Images ------------------------------------------------------------------

# `podman images` prints short ids and `image inspect` full ones, so a listed id
# is kept when a kept image's full id starts with it.
# A stopped instance has no container to make Podman refuse, and removing the
# image its unit names leaves that unit in a crash loop (de-z9xj).
for unit in "$HOME/.config/containers/systemd/mtgc-"*.container; do
    [ -f "$unit" ] || continue
    name="$(basename "$unit" .container)"
    ref="mtgc:${name#mtgc-}"
    # Absent here when the instance lives in another store.
    if podman image exists "$ref"; then
        KEEP_REFS+=("$ref")
    fi
done

# A ref that cannot be resolved stops the script (set -e) before any image goes:
# removing without knowing what to keep is the one unsafe way to go on.
KEEP_IDS=()
for ref in "${KEEP_REFS[@]}"; do
    id="$(podman image inspect --format '{{.Id}}' "$ref")"
    KEEP_IDS+=("${id#sha256:}")
done

is_kept() {
    local keep
    for keep in "${KEEP_IDS[@]}"; do
        [[ "$keep" == "$1"* ]] && return 0
    done
    return 1
}

# A multiply tagged image is listed once per tag.
LISTED="$(podman images --filter "label=${IMAGE_LABEL}" \
    --filter "until=$((MAX_AGE_DAYS * 24))h" --format '{{.ID}}' | sort -u)"

for id in $LISTED; do
    if is_kept "${id#sha256:}"; then
        continue
    fi
    if [ "$DRY_RUN" = true ]; then
        echo "reclaim: image $id would be removed"
    elif refusal="$(podman rmi "$id" 2>&1)"; then
        echo "reclaim: image $id removed"
    else
        echo "reclaim: image $id kept: $(tr '\n' ' ' <<< "$refusal")"
        KEPT_COUNT=$((KEPT_COUNT + 1))
        continue
    fi
    IMAGE_COUNT=$((IMAGE_COUNT + 1))
done

# --- Totals ------------------------------------------------------------------

echo "reclaim: images kept $KEPT_COUNT after a refusal; removals failed $FAILED_COUNT"
# The total is cache bytes: images share layers, so their sizes do not add up to
# what removing them returns (the free-space figures show the cache's disk).
TOTAL="$(numfmt --to=iec "$((FREED_KB * 1024))")"
VERB="freed"
[ "$DRY_RUN" = false ] || VERB="dry run, would free"
echo "reclaim: $VERB $TOTAL (cache $CACHE_COUNT entries, images $IMAGE_COUNT); $MOUNT free $FREE_BEFORE -> $(free_space)"
