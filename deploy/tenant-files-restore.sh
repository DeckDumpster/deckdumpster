#!/usr/bin/env bash
#
# Restore one tenant's files from S3 (sp-hkegiy; restore order N10).
#
#   tenant-files-restore.sh <instance> <database_id> <dest-dir>
#
# The reverse of tenant-files-sync.sh: copies
# s3://<bucket>/mtgc-<inst>/tenant-files/<database_id>/ into <dest-dir>. The
# destination is required and has no default, so nothing is written into a live
# volume unless the caller names it. The id must be well formed and named by the
# instance's registry. No --delete: files already in <dest-dir> are left alone.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck source=deploy/litestream-lib.sh
. "$SCRIPT_DIR/litestream-lib.sh"

[ "$#" -eq 3 ] || { echo "usage: tenant-files-restore.sh <instance> <database_id> <dest-dir>" >&2; exit 2; }
INSTANCE="$1" ID="$2" DEST="$3"
CONF_DIR="${MTGC_CONFIG_DIR:-${HOME}/.config/mtgc}"
[ -f "${CONF_DIR}/${INSTANCE}.env" ] && { set -a; . "${CONF_DIR}/${INSTANCE}.env"; set +a; }

mtgc_ls_valid_id "$ID" || { echo "tenant-files-restore: malformed database_id: '$ID'" >&2; exit 1; }

BUCKET="$(mtgc_ls_bucket)"
HOME_DIR="$(mtgc_ls_home "$INSTANCE")"
IDS="$(mtgc_ls_tenant_ids "$HOME_DIR/registry.sqlite")"
grep -qxF "$ID" <<< "$IDS" \
    || { echo "tenant-files-restore: the registry does not name $ID" >&2; exit 1; }

ENDPOINT_ARGS=()
[ -n "${MTGC_BACKUP_S3_ENDPOINT:-}" ] && ENDPOINT_ARGS=(--endpoint-url "${MTGC_BACKUP_S3_ENDPOINT}")

mkdir -p "$DEST"
aws s3 sync "${ENDPOINT_ARGS[@]}" "s3://${BUCKET}/mtgc-${INSTANCE}/tenant-files/${ID}/" "${DEST}/" >&2 \
    || { echo "tenant-files-restore: FAILED to restore $ID" >&2; exit 1; }

echo "tenant-files-restore: $(find "$DEST" -type f | wc -l) file(s) in $DEST"
