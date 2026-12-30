#!/usr/bin/env bash
#
# Backup-freshness dead-man's switch for an MTGC instance (de-d8v).
#
# Modelled on pokedumpster:deploy/backup-check.sh, which exists because of a real
# Jun 2026 key rotation: the Litestream sidecar showed systemd `active` while
# error-looping on AccessDenied and replicating nothing. The lesson, quoted:
#
#     liveness is NOT freshness
#
# A nightly cron has the same failure shape and a worse one besides. backup.sh
# can exit 0 having uploaded nothing — bad credentials, a full disk, an empty
# tarball, a silently truncated dump — and cron logs success every night forever.
# The first sign would be needing a restore. This bucket already carries the
# evidence: 2026-08-08 and 2026-08-11 have no object at all, and nothing said so.
#
# So this script does not ask whether the job ran. It asks S3 what is actually
# there:
#   1. List the instance's backup prefix (read-only, s3:ListBucket only).
#   2. If the list itself FAILS -> STALE. "We could not ask" and "the answer is
#      fine" must never be the same outcome.
#   3. No objects at all -> STALE.
#   4. Newest object older than the threshold -> STALE.
#   5. Newest object below an absolute byte floor -> STALE. A 0-byte or
#      implausibly small object is a silent failure, not a backup.
#   6. Newest object materially SMALLER than the one before it -> STALE. A
#      truncated dump still has a plausible mtime and a plausible-looking size;
#      only the comparison catches it.
#   7. Every tenant image the registry names (tenant-files/<database_id>/**, older
#      than the threshold) has an object of the same size at the same key under
#      the prefix. Whatever writes them there is judged by this check.
#   8. All of the above pass -> ping the off-box monitor (healthchecks.io).
#
# The ping happens HERE and only on a verified-fresh result. Pinging from inside
# backup.sh would prove the job ran, which is the thing that is already not in
# question. And because the monitor lives off the box, a dead checker, a dead
# box or a disabled timer also stops the pings and trips the alert.
#
# ── NO CHECK MAY PASS BY SKIPPING ───────────────────────────────────────────
# There is no configuration of this script that makes it exit 0 without asking
# S3. An unset monitor URL disables the PING and nothing else: freshness is
# still verified and a stale backup still fails, it just cannot arm the off-box
# dead-man. A missing bucket is a failure outright — an instance with no
# off-site target has no backup to be fresh.
#
# READ-ONLY BY CONSTRUCTION: the only AWS call below is `s3api list-objects-v2`.
# A checker that could damage what it watches is a liability; the minimal policy
# is s3:ListBucket on the bucket, and nothing else. See deploy/README.md.
#
# Usage: backup-check.sh [instance]        (default: prod)
set -euo pipefail

INSTANCE="${1:-prod}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# The config directory. Production never sets MTGC_CONFIG_DIR; only tests point
# it elsewhere, so a gate can exercise the shipped script without reading — or
# depending on — the operator's real credentials.
CONF_DIR="${MTGC_CONFIG_DIR:-${HOME}/.config/mtgc}"

# Host-wide alert channel first, then the instance's own env (the same file the
# nightly cron sources), so per-instance settings win.
[ -f "${CONF_DIR}/alerts.env" ]         && { set -a; . "${CONF_DIR}/alerts.env";         set +a; }
[ -f "${CONF_DIR}/${INSTANCE}.env" ]    && { set -a; . "${CONF_DIR}/${INSTANCE}.env";    set +a; }

BUCKET="${MTGC_BACKUP_S3_BUCKET:-}"
PREFIX="${MTGC_BACKUP_S3_PREFIX:-mtgc-${INSTANCE}/}"
PING="${MTGC_BACKUP_PING_URL:-}"

# Backups are nightly at 03:00 and take ~7 minutes to upload. The threshold has
# to clear one full interval plus margin so a single late night is not an alarm;
# 30h means a genuinely missed night is red within 6h of crossing it.
MAX_AGE_HOURS="${MTGC_BACKUP_MAX_AGE_HOURS:-30}"
# Absolute floor. The real tarball is ~3 GB; anything under a megabyte is not a
# backup by any reading, whatever produced it.
MIN_BYTES="${MTGC_BACKUP_MIN_BYTES:-1048576}"
# The tarball grows monotonically (~13 MB/night on prod). A drop of this much
# against the previous backup means content went missing, not that the data did.
MAX_SHRINK_PCT="${MTGC_BACKUP_MAX_SHRINK_PCT:-10}"

# Only tests set this (a local MinIO); production talks to real S3.
ENDPOINT_ARGS=()
[ -n "${MTGC_BACKUP_S3_ENDPOINT:-}" ] && ENDPOINT_ARGS=(--endpoint-url "${MTGC_BACKUP_S3_ENDPOINT}")

# --- Failure path -----------------------------------------------------------
#
# Trip the off-box dead-man immediately rather than waiting out the monitor's
# grace window, then push the detail. Only if there is a monitor to trip: an
# unarmed channel changes what this failure can NOTIFY, never whether it is a
# failure, so the exit status belongs to the verdict alone.
#
# A bad replica or tenant does not end the run: bad() records it and the check
# carries on, so one broken tenant cannot hide another. stale() reports every one
# recorded, plus its own reason if it has one, in one alert. The journal gets the
# detail; the alert gets the short form, because alert.sh keeps only the last 900
# characters.
BAD_DETAIL=()
BAD_SHORT=()
bad() {
    BAD_SHORT+=("$1: $2")
    BAD_DETAIL+=("$3")
}

stale() {
    local reason
    [ "$#" -eq 0 ] || { BAD_DETAIL+=("$1"); BAD_SHORT+=("$1"); }
    for reason in "${BAD_DETAIL[@]}"; do
        echo "backup-check: STALE — ${reason}" >&2
    done
    if [ -n "$PING" ]; then
        curl -fsS -m 10 "${PING}/fail" >/dev/null 2>&1 || true
    fi
    "${SCRIPT_DIR}/alert.sh" "MTGC backup STALE (${INSTANCE})" \
        "S3 freshness check failed: $(printf '%s; ' "${BAD_SHORT[@]}")" || true
    exit 1
}

# --- Configuration ----------------------------------------------------------

# Not a skip. An instance with no off-site bucket has nothing off-box to be
# fresh, and reporting that as OK is the defect this whole script exists to
# remove.
if [ -z "$BUCKET" ]; then
    echo "backup-check: FAILED — MTGC_BACKUP_S3_BUCKET is unset for instance '${INSTANCE}';" \
         "there is no off-site backup to verify. Set it in ${CONF_DIR}/${INSTANCE}.env." >&2
    exit 1
fi

# The verification below runs either way; this only says which half is armed.
if [ -z "$PING" ]; then
    echo "backup-check: MTGC_BACKUP_PING_URL unset — verifying freshness anyway;" \
         "the off-box dead-man's switch is NOT armed (instance: ${INSTANCE})." \
         "To arm it: put the healthchecks.io ping URL in ${CONF_DIR}/${INSTANCE}.env."
fi

command -v aws >/dev/null 2>&1 \
    || stale "the 'aws' CLI is not installed — the backup target cannot be queried at all"

# --- Ask S3 what is actually there ------------------------------------------
#
# Every object's timestamp, size and key. Deliberately NOT `--query
# 'sort_by(...)[-1]'`: the CLI paginates automatically and applies --query per
# page, so a bucket that outgrows one page would silently return the newest
# object OF EACH PAGE and the sort would be meaningless. A plain projection
# concatenates correctly, and the sorting happens here.
LISTING="$(aws s3api list-objects-v2 \
    "${ENDPOINT_ARGS[@]}" \
    --bucket "$BUCKET" \
    --prefix "$PREFIX" \
    --query 'Contents[].[LastModified,Size,Key]' \
    --output text 2>&1)" \
    || stale "could not list s3://${BUCKET}/${PREFIX} (credentials, network or bucket policy): $(printf '%s' "$LISTING" | tail -n1)"

# LastModified is RFC3339 with a fixed +00:00 offset, so lexicographic order is
# chronological order.
LISTING="$(printf '%s\n' "$LISTING" | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}T' | sort || true)"

if [ -z "$LISTING" ]; then
    stale "s3://${BUCKET}/${PREFIX} contains NO objects — this instance is not backed up"
fi

# Three kinds of object live under the prefix. Tenant images
# (tenant-files/<id>/...) are judged file by file against the data volume
# below; a photo is not a tarball and its size says nothing about one. Litestream replicas
# (litestream/tenants/<tenant>/<level>/<min>-<max>.ltx) are judged per tenant
# below; a small tenant's newest segment is legitimately a few KB, so size says
# nothing about them. Everything else is the nightly tarball, judged by age and
# size as before.
LTX="$(printf '%s\n' "$LISTING" | grep -E '/litestream/' || true)"
TFILES="$(printf '%s\n' "$LISTING" | grep -E '/tenant-files/' || true)"
LISTING="$(printf '%s\n' "$LISTING" | grep -vE '/litestream/|/tenant-files/' || true)"

# The data volume. Needed to compare replication position and tenant images; an
# instance with neither has no use for it, so only then may it be unresolvable.
HOME_DIR=""
if ! HOME_DIR="$(bash -c '. "$1/litestream-lib.sh"; mtgc_ls_home "$2"' _ "$SCRIPT_DIR" "$INSTANCE" 2>/dev/null)"; then
    HOME_DIR=""
    if [ -n "$LTX" ] || [ -n "$TFILES" ]; then
        stale "cannot locate the instance's data to compare replication position"
    fi
fi

now_epoch="$(date +%s)"
age_hours_of() {
    local epoch
    epoch="$(date -d "$1" +%s 2>/dev/null)" || stale "could not parse a timestamp: $1"
    echo $(( ( now_epoch - epoch ) / 3600 ))
}

# --- Litestream: per replica, it can be restored and it is caught up ----------
#
# A restore needs a snapshot (level 0009, litestream's SnapshotLevel) or, without
# one, every transaction from the first. Litestream takes snapshots on a daily
# schedule, so a new account has none until the next, and its files from
# transaction 1 restore it. Files of any level count and may overlap; only a
# transaction in no file is a gap.
#
# Litestream does not cut a snapshot of a database that has not changed, so a
# quiet database's snapshot is legitimately old: its age measures how quiet the
# database is, not whether the backup is current (sp-x7ptdn). Currency is
# replication lag instead: the replica's newest TXID (any level) against the
# local database's, which litestream records in
# .<db>-litestream/ltx/<level>/<min>-<max>.ltx beside it. A replica may trail by
# what was written within the lag window and no more.
LAG_WINDOW_MINUTES="${MTGC_BACKUP_LAG_WINDOW_MINUTES:-60}"
written_recently() {
    [ -n "$(find "$@" -maxdepth 0 -mmin "-${LAG_WINDOW_MINUTES}" 2>/dev/null)" ]
}
# The newest "<txid> <file>" litestream records for a local database, if any.
local_position() {
    local ls_dir
    ls_dir="$(dirname "$1")/.$(basename "$1")-litestream"
    ls -1 "${ls_dir}"/ltx/*/*.ltx 2>/dev/null | sed -E 's|.*/[0-9a-f]+-([0-9a-f]+)\.ltx$|\1 &|' | sort | tail -n1 || true
}
LTX_NOTE=""
NTENANTS=0
declare -A HAS_REPLICA=()
if [ -n "$LTX" ]; then
    # replica <TAB> restorable (1/0) <TAB> newest txid on the replica
    TENANTS="$(printf '%s\n' "$LTX" | awk -F'\t' '
        {
            key = $3
            if (!match(key, /\/[0-9][0-9][0-9][0-9]\/[^\/]*$/)) next
            tenant = substr(key, 1, RSTART - 1)
            level = substr(key, RSTART + 1, 4)
            file = substr(key, RSTART + 6)
            if (!match(file, /^[0-9a-f]+-[0-9a-f]+\.ltx$/)) next
            split(substr(file, 1, length(file) - 4), r, "-")
            print tenant "\t" r[1] "\t" r[2] "\t" level
        }' | sort | awk -F'\t' '
        function num(hex,    i, n) {
            for (i = 1; i <= length(hex); i++) n = n * 16 + index("0123456789abcdef", substr(hex, i, 1)) - 1
            return n
        }
        # Sorted by replica, then by first txid: "run" is the last txid reached
        # from 1 without a gap.
        {
            if (!($1 in maxtx)) { run[$1] = 0; maxtx[$1] = $3 }
            if ($4 == "0009") snap[$1] = 1
            if (num($2) <= run[$1] + 1 && num($3) > run[$1]) run[$1] = num($3)
            if ($3 > maxtx[$1]) maxtx[$1] = $3
        }
        END { for (t in maxtx) printf "%s\t%d\t%s\n", t, ((t in snap) || run[t] == num(maxtx[t])) ? 1 : 0, maxtx[t] }
    ' | sort)"
    [ -n "$TENANTS" ] || stale "litestream objects under s3://${BUCKET}/${PREFIX} match no tenant/level layout"
    while IFS=$'\t' read -r T_NAME T_RESTORABLE T_REMOTE_TX; do
        NTENANTS=$(( NTENANTS + 1 ))
        REL="${T_NAME#*/litestream/}"
        HAS_REPLICA["$REL"]=1
        T_SHORT="${REL#tenants/}"
        T_SHORT="${T_SHORT%.sqlite}"
        if [ "$T_RESTORABLE" != "1" ]; then
            bad "$T_SHORT" "cannot restore" "litestream replica ${T_NAME} has no snapshot and no unbroken run of files from transaction 1 to ${T_REMOTE_TX} — it cannot be restored"
        fi
        case "$REL" in
            registry|collection) LOCAL_DB="${HOME_DIR}/${REL}.sqlite" ;;
            tenants/*.sqlite)    LOCAL_DB="${HOME_DIR}/${REL}" ;;
            *)
                bad "$T_SHORT" "unknown database" "litestream replica ${T_NAME} names no known local database"
                continue ;;
        esac
        LOCAL_LAST="$(local_position "$LOCAL_DB")"
        if [ -z "$LOCAL_LAST" ]; then
            bad "$T_SHORT" "no local position" "litestream replica ${T_NAME}: no local position under $(dirname "$LOCAL_DB")/.$(basename "$LOCAL_DB")-litestream — lag cannot be measured"
            continue
        fi
        read -r LOCAL_TX LOCAL_FILE <<<"$LOCAL_LAST"
        if [[ "$LOCAL_TX" > "$T_REMOTE_TX" ]] && ! written_recently "$LOCAL_FILE"; then
            bad "$T_SHORT" "behind" "litestream replica ${T_NAME} is behind: replica txid ${T_REMOTE_TX}, local ${LOCAL_TX}, and the local write is older than ${LAG_WINDOW_MINUTES}m"
        fi
    done <<<"$TENANTS"
    LTX_NOTE="${NTENANTS} litestream replica(s) are restorable and at the local txid (lag window ${LAG_WINDOW_MINUTES}m)"
fi

# --- Tenant images: every file old enough to have been synced is in S3 -------
#
# The ids come from the registry through the registry, so only tenants it names count;
# a directory the registry does not name is ignored. A file newer than the window
# is not required yet.
TF_NOTE=""
if [ -n "$HOME_DIR" ] && [ -f "${HOME_DIR}/registry.sqlite" ]; then
    TF_IDS="$(bash -c '. "$1/litestream-lib.sh"; mtgc_ls_tenant_ids "$2"' _ "$SCRIPT_DIR" "${HOME_DIR}/registry.sqlite")" \
        || stale "cannot read the tenant list from ${HOME_DIR}/registry.sqlite"
    # A tenant with no replica files at all is in no listing, so only the
    # registry can name it. Its local write is litestream's position, or the
    # database itself (and its WAL) where litestream has recorded none. An
    # instance with no litestream objects does not replicate and is not asked.
    if [ -n "$LTX" ]; then
        while IFS= read -r TF_ID; do
            [ -n "$TF_ID" ] || continue
            REL="tenants/${TF_ID}.sqlite"
            LOCAL_DB="${HOME_DIR}/${REL}"
            [ -f "$LOCAL_DB" ] && [ -z "${HAS_REPLICA[$REL]:-}" ] || continue
            LOCAL_LAST="$(local_position "$LOCAL_DB")"
            if [ -n "$LOCAL_LAST" ]; then
                written_recently "${LOCAL_LAST#* }" && continue
            else
                written_recently "$LOCAL_DB" "${LOCAL_DB}-wal" && continue
            fi
            bad "$TF_ID" "no replica" "tenant ${TF_ID} has no litestream replica files under s3://${BUCKET}/${PREFIX}litestream/${REL}, and its local write is older than ${LAG_WINDOW_MINUTES}m"
        done <<<"$TF_IDS"
    fi
    declare -A TF_SIZE_OF=()
    while IFS=$'\t' read -r _ TF_OSIZE TF_OKEY; do
        [ -z "$TF_OKEY" ] || TF_SIZE_OF["$TF_OKEY"]="$TF_OSIZE"
    done <<<"$TFILES"
    NTF_TENANTS=0
    NTF_FILES=0
    while IFS= read -r TF_ID; do
        [ -n "$TF_ID" ] || continue
        NTF_TENANTS=$(( NTF_TENANTS + 1 ))
        TF_DIR="${HOME_DIR}/tenant-files/${TF_ID}"
        [ -d "$TF_DIR" ] || continue
        TF_BAD=0
        TF_FIRST=""
        while IFS= read -r -d '' TF_FILE; do
            TF_REL="${TF_FILE#"${TF_DIR}/"}"
            TF_SIZE="$(stat -c %s "$TF_FILE")"
            if [ "${TF_SIZE_OF[${PREFIX}tenant-files/${TF_ID}/${TF_REL}]:-}" = "$TF_SIZE" ]; then
                NTF_FILES=$(( NTF_FILES + 1 ))
            else
                TF_BAD=$(( TF_BAD + 1 ))
                [ -n "$TF_FIRST" ] || TF_FIRST="$TF_REL"
            fi
        done < <(find "$TF_DIR" -type f -mmin "+$(( MAX_AGE_HOURS * 60 ))" -print0 | sort -z)
        if [ "$TF_BAD" -gt 0 ]; then
            bad "$TF_ID" "files missing" "tenant ${TF_ID}: ${TF_BAD} file(s) older than ${MAX_AGE_HOURS}h are missing from s3://${BUCKET}/${PREFIX}tenant-files/${TF_ID}/ or differ in size; first: ${TF_FIRST}"
        fi
    done <<<"$TF_IDS"
    TF_NOTE="${NTF_TENANTS} tenant(s), ${NTF_FILES} tenant file(s) in S3"
fi
[ -z "$TF_NOTE" ] || LTX_NOTE="${LTX_NOTE:+${LTX_NOTE}; }${TF_NOTE}"

if [ -z "$LISTING" ]; then
    if [ -z "$LTX" ] && [ -z "$TFILES" ]; then
        stale "s3://${BUCKET}/${PREFIX} contains NO objects — this instance is not backed up"
    fi
    [ "${#BAD_DETAIL[@]}" -eq 0 ] || stale
    echo "backup-check: OK — ${LTX_NOTE}; no tarballs under the prefix"
    if [ -n "$PING" ]; then
        curl -fsS -m 10 "$PING" >/dev/null 2>&1 \
            || echo "backup-check: WARNING — monitor ping failed (will retry next run)" >&2
    fi
    exit 0
fi

NEWEST_LINE="$(printf '%s\n' "$LISTING" | tail -n1)"
PREV_LINE="$(printf '%s\n' "$LISTING" | tail -n2 | head -n1)"

read -r NEWEST_TS NEWEST_BYTES NEWEST_KEY <<<"$NEWEST_LINE"

NEWEST_EPOCH="$(date -d "$NEWEST_TS" +%s 2>/dev/null)" \
    || stale "could not parse the newest object's timestamp: ${NEWEST_TS}"
AGE_HOURS=$(( ( $(date +%s) - NEWEST_EPOCH ) / 3600 ))

# --- Freshness --------------------------------------------------------------

if [ "$AGE_HOURS" -gt "$MAX_AGE_HOURS" ]; then
    stale "newest backup ${NEWEST_KEY} is ${AGE_HOURS}h old (> ${MAX_AGE_HOURS}h threshold)"
fi

# --- Size: an absolute floor, then the comparison ---------------------------

if [ "$NEWEST_BYTES" -lt "$MIN_BYTES" ]; then
    stale "newest backup ${NEWEST_KEY} is only ${NEWEST_BYTES} bytes (< ${MIN_BYTES} floor) — not a backup"
fi

if [ "$NEWEST_LINE" != "$PREV_LINE" ]; then
    read -r _ PREV_BYTES PREV_KEY <<<"$PREV_LINE"
    # Integer arithmetic, so compute the allowed floor rather than a percentage
    # of the observed drop.
    MIN_ALLOWED=$(( PREV_BYTES * (100 - MAX_SHRINK_PCT) / 100 ))
    if [ "$NEWEST_BYTES" -lt "$MIN_ALLOWED" ]; then
        stale "newest backup ${NEWEST_KEY} is ${NEWEST_BYTES} bytes, down from ${PREV_BYTES} in ${PREV_KEY} (> ${MAX_SHRINK_PCT}% smaller) — content is missing from it"
    fi
    SIZE_NOTE="$(( NEWEST_BYTES / 1048576 )) MiB, previous $(( PREV_BYTES / 1048576 )) MiB"
else
    # One object total: nothing to compare against yet. Said out loud rather
    # than passed over, because "the shrink check ran" and "there was only ever
    # one backup" look identical in a green log otherwise.
    SIZE_NOTE="$(( NEWEST_BYTES / 1048576 )) MiB, no previous backup to compare against"
fi

# --- Fresh: ping the monitor ------------------------------------------------

[ "${#BAD_DETAIL[@]}" -eq 0 ] || stale

echo "backup-check: OK — ${NEWEST_KEY} is ${AGE_HOURS}h old (<= ${MAX_AGE_HOURS}h), ${SIZE_NOTE}${LTX_NOTE:+; ${LTX_NOTE}}"
if [ -z "$PING" ]; then
    echo "backup-check: no monitor to ping — a dead box or a disabled timer would go unnoticed"
else
    curl -fsS -m 10 "$PING" >/dev/null 2>&1 \
        || echo "backup-check: WARNING — monitor ping failed (will retry next run)" >&2
fi
