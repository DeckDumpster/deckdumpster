#!/usr/bin/env bash
#
# Installing this repo's timer units onto a host, for one instance.
#
# Sourced by setup.sh and by deploy.sh. Both of them, and that is the point:
# deploy.sh only delegates to setup.sh when the Quadlet file is MISSING, so for
# an instance that already exists — prod — a unit added to the repo after that
# instance was installed never reached the host at all. Three shipped timers
# (mtgc-catalog-check de-b5q, mtgc-catalog-refresh de-wdq, mtgc-diskcheck
# de-yef) were absent from prod for exactly that reason, months after they
# landed and with nothing anywhere saying so (de-46k).
#
# INSTALLING IS NOT ARMING, and re-installing does not disarm. This writes unit
# FILES and nothing else; enablement lives in `*.target.wants/` symlinks, which
# rewriting a unit file does not touch. So a re-run leaves an armed timer armed
# and a disarmed one disarmed, and a redeploy can be unconditional. Which
# timers an instance runs stays a decision someone makes once, per instance, by
# hand — see deploy/README.md.
#
# THE UNIT LIST IS THE DIRECTORY, not a list written down beside it. A second
# copy of "which timers exist" is the same bug one level up: a template added
# to deploy/ and forgotten in the list would install on no host at all, and the
# only symptom is a timer that never fires. Every `deploy/mtgc-*.timer` is
# installed, and a timer whose `.service` is missing is a hard error rather
# than a silently skipped pair.

# mtgc_units_list <repo_dir> — the unit prefixes this repo defines, one per
# line. Bash expands the glob in sorted order, so the output is stable without
# piping through sort — which also keeps the missing-.service case a real
# non-zero return instead of one swallowed by a pipeline's exit status.
# `mtgc-alert@.service` is deliberately not among them: it is a systemd
# instance template fired by OnFailure=, not a timer.
mtgc_units_list() {
    local repo_dir="$1"
    local timer prefix
    local -a prefixes=()
    for timer in "$repo_dir"/deploy/mtgc-*.timer; do
        [ -e "$timer" ] || continue
        prefix="$(basename "$timer" .timer)"
        if [ ! -f "$repo_dir/deploy/${prefix}.service" ]; then
            echo "ERROR: $prefix.timer has no matching $prefix.service" >&2
            return 1
        fi
        prefixes+=("$prefix")
    done
    if [ ${#prefixes[@]} -eq 0 ]; then
        echo "ERROR: no deploy/mtgc-*.timer templates found under $repo_dir" >&2
        return 1
    fi
    printf '%s\n' "${prefixes[@]}"
}

# The three timers the lakehouse chain replaced outright (lakehouse 14, K8): the
# 01:00 catalogue refresh, the Monday sealed catalogue and the Wednesday EDHREC
# run. The fourth, `mtgc-prices`, keeps its name -- it is now the chain's third
# link -- so rewriting its unit files is its retirement and it is not listed.
# This is the one place the repo has to remember a unit it no longer defines,
# because the directory cannot name what is gone.
# `mtgc-tenant-files` is the nightly image sync, retired because tenant images now live
# in S3 and its versioning (30 days) is their only recovery (sp-fjq42i).
MTGC_RETIRED_UNITS=(mtgc-catalog-refresh mtgc-sealed-catalog mtgc-edhrec mtgc-tenant-files)

# mtgc_retire_units <instance> -- stop, disable and delete the retired units on
# this host. Idempotent; a host that never had them does nothing. Without this a
# deploy leaves an armed 01:00 refresh firing a command that still works, so the
# catalogue is landed twice a day and the chain is not the only writer.
mtgc_retire_units() {
    local instance="$1"
    local dir="$HOME/.config/systemd/user" prefix ext
    for prefix in "${MTGC_RETIRED_UNITS[@]}"; do
        [ -e "$dir/${prefix}-${instance}.timer" ] || [ -e "$dir/${prefix}-${instance}.service" ] || continue
        echo "==> Retiring ${prefix} (retired)"
        systemctl --user disable --now "${prefix}-${instance}.timer" >/dev/null 2>&1 || true
        for ext in timer service; do
            rm -f "$dir/${prefix}-${instance}.${ext}"
        done
    done
}

# mtgc_units_installed <instance> — the unit prefixes actually present on this
# host for one instance, one per line, or nothing at all.
#
# Removal reads the HOST, not the repo. The two lists are the same list right
# up until a template is deleted from deploy/, and then the repo has forgotten
# a unit the host still has — armed, firing, and belonging to an instance that
# no longer exists. Teardown has to be able to remove what it did not install.
mtgc_units_installed() {
    local instance="$1"
    local timer prefix base
    local -a prefixes=()
    for timer in "$HOME/.config/systemd/user"/mtgc-*-"${instance}".timer; do
        [ -e "$timer" ] || continue
        base="$(basename "$timer" .timer)"
        prefix="${base%-${instance}}"
        prefixes+=("$prefix")
    done
    [ ${#prefixes[@]} -gt 0 ] || return 0
    printf '%s\n' "${prefixes[@]}"
}

# mtgc_install_units <instance> <repo_dir> — render every timer unit plus the
# alert template for one instance into ~/.config/systemd/user, then reload.
# Idempotent: rendering is a pure function of the templates, the instance name
# and the repo path, so a re-run over an unchanged repo rewrites byte-identical
# files.
#
# Requires store-lib.sh to have been sourced and the instance's store adopted —
# mtgc_store_stamp_service is what puts the store flags into the `podman exec`
# lines, and it is a no-op for an instance in the default store (prod).
mtgc_install_units() {
    local instance="$1"
    local repo_dir="$2"
    local systemd_user_dir="$HOME/.config/systemd/user"
    local prefix ext

    mkdir -p "$systemd_user_dir"

    local units
    units="$(mtgc_units_list "$repo_dir")" || return 1

    while IFS= read -r prefix; do
        echo "==> Installing ${prefix} timer"
        for ext in service timer; do
            sed -e "s|{{INSTANCE}}|${instance}|g" \
                -e "s|{{REPO_DIR}}|${repo_dir}|g" \
                "$repo_dir/deploy/${prefix}.${ext}" \
                > "${systemd_user_dir}/${prefix}-${instance}.${ext}"
        done
        # These are rendered per instance, not %i templates, so they can carry
        # the store. Their ExecStart lines run `podman exec`; without the flags
        # an alternate-store instance's timers fire against the default store
        # and fail with "no such container". (mtgc-backup's ExecStart is
        # backup.sh, which adopts the instance itself — the stamp finds no
        # `podman ` there.)
        mtgc_store_stamp_service "${systemd_user_dir}/${prefix}-${instance}.service"
    done <<< "$units"

    # The alert unit is a systemd instance template, not a timer: its %i is the
    # name of the unit that failed, supplied by the OnFailure= that fires it.
    # Rendered per MTGC instance like everything else, so setting up a test
    # instance cannot repoint prod's alerting at a test checkout.
    echo "==> Installing mtgc-alert template"
    sed -e "s|{{INSTANCE}}|${instance}|g" \
        -e "s|{{REPO_DIR}}|${repo_dir}|g" \
        "$repo_dir/deploy/mtgc-alert@.service" \
        > "${systemd_user_dir}/mtgc-alert-${instance}@.service"

    # The materializer is a second container of the instance, installed here so a
    # redeploy carries it to an instance that already exists.
    local quadlet_dir="$HOME/.config/containers/systemd"
    mkdir -p "$quadlet_dir"
    sed -e "s|{{INSTANCE}}|${instance}|g" \
        "$repo_dir/deploy/mtgc-materializer.container" \
        > "$quadlet_dir/mtgc-materializer-${instance}.container"
    mtgc_store_stamp_unit "$quadlet_dir/mtgc-materializer-${instance}.container"

    mtgc_retire_units "$instance"

    systemctl --user daemon-reload
}

# Scaffold ~/.config/mtgc/<instance>/access.env, fully commented out, if absent.
# Never overwrites: an operator's filled-in file is theirs. systemd's
# EnvironmentFile= does not strip inline comments, so every value line is bare
# (no trailing '# ...'), and the Quadlet names the file without a leading '-'.
mtgc_scaffold_access_env() {
    local instance="$1"
    local dir="${HOME}/.config/mtgc/${instance}"
    local file="${dir}/access.env"
    [ -f "$file" ] && return 0
    mkdir -p "$dir"
    chmod 700 "$dir"
    cat > "$file" <<'EOF'
# Cloudflare Access gate for multi-tenant mode. Set all three or none.
# Comments live on their own lines; a '#' after a value becomes part of it.
#MTGC_ACCESS_TEAM_DOMAIN=https://<team>.cloudflareaccess.com
#MTGC_ACCESS_AUD=<application audience tag>
#MTGC_ACCESS_JWKS_URL=https://<team>.cloudflareaccess.com/cdn-cgi/access/certs
# Multi-tenant mode itself (needs MTGC_HTTP_PORT too; serves loopback only):
#MTGC_MULTITENANT=1
# Friends: invite, ask and allow. Off unless set; needs multi-tenant mode.
#MTGC_SHARING=1
# The virtual table a deck page's "Play this deck" opens. Unset: no button.
#MTGC_TABLE_URL=https://play.dumpster.cards
# Saving the table's finished drafts as decks (/draft). On unless set to off.
#MTGC_DRAFTS=off
EOF
    chmod 600 "$file"
}

# Scaffold ~/.config/mtgc/<instance>/oidc.env, fully commented out, if absent. Never
# overwrites; deploy/oidc-env.sh fills it. Unset means no native sign-in (oidc.py is opt-in).
mtgc_scaffold_oidc_env() {
    local instance="$1"
    local dir="${HOME}/.config/mtgc/${instance}"
    local file="${dir}/oidc.env"
    [ -f "$file" ] && return 0
    mkdir -p "$dir"
    chmod 700 "$dir"
    cat > "$file" <<'EOF'
# Native Pocket ID sign-in: written by deploy/oidc-env.sh. Set all or none.
#MTGC_OIDC_ISSUER=https://id.gantt.pub
#MTGC_OIDC_REQUIRED_GROUP=magic-users
#MTGC_MCP_RESOURCE=https://magic.dumpster.cards/mcp
EOF
    chmod 600 "$file"
}

# Scaffold ~/.config/mtgc/<instance>/lake.env, which the chain's job containers
# name without a leading '-' so a missing file fails the unit rather than running
# a job with no lake. Never overwrites. Bare values only (see access.env).
mtgc_scaffold_lake_env() {
    local instance="$1"
    local dir="${HOME}/.config/mtgc/${instance}"
    local file="${dir}/lake.env"
    [ -f "$file" ] && return 0
    mkdir -p "$dir"
    chmod 700 "$dir"
    cat > "$file" <<'EOF'
# Lakehouse chain settings (deploy/LAKE-SOP.md). Comments on their own lines.
#MTGC_LAKE_S3_BUCKET=mtgc-lake-<suffix>
#MTGC_LAKE_TENANT_URI=s3://mtgc-lake-<suffix>/tenant
EOF
    chmod 600 "$file"
}

# mtgc_converge_quadlet <instance> <repo_dir> — make the installed Quadlet the
# one this checkout renders for the instance (sp-ymom8y). deploy.sh used to run
# setup.sh only when the unit was MISSING, so a change to deploy/mtgc.container
# (oidc.env, sp-3xp0a3) never reached an instance that already existed: prod's
# unit sat at its 2026-10-14 render while every deploy reported success.
#
# Renders with the inputs setup.sh recorded in the instance env file, the same
# way a regeneration does. Then:
#   identical            -> nothing.
#   differs, and every PublishPort/Volume/Environment*/Image line the installed
#   file carries is reproduced by the render
#                        -> the old file is kept as <unit>.<UTC stamp>.bak, the
#                           diff is printed, the new one is installed and
#                           systemd is reloaded.
#   differs, and the installed file carries such a line the render cannot
#   reproduce (a hand-added port)
#                        -> refused with the diff and the fix. Never ignored,
#                           never silently dropped: dropping a listener is what
#                           converging must not do.
# Requires store-lib.sh sourced and the instance's store adopted (the stamp).
mtgc_converge_quadlet() {
    local instance="$1" repo_dir="$2"
    local unit="$HOME/.config/containers/systemd/mtgc-${instance}.container"
    local env_file="$HOME/.config/mtgc/${instance}.env"
    local http_port tls_certs port mapping memory rendered stamp lost

    rec() { [ -f "$env_file" ] && sed -n "s/^$1=//p" "$env_file" | tail -1 || true; }
    http_port="$(rec MTGC_HTTP_PUBLISH_PORT)"
    tls_certs="$(rec MTGC_TLS_CERTS_DIR)"
    port="$(rec MTGC_PUBLISH_PORT)"
    # prod's HTTPS host port is a fact of the deployment, not of an env file that
    # may predate the record (sp-972mdc): ":8081" would drop the 8081 listener.
    [ -n "$port" ] || [ "$instance" != "prod" ] || port=8081
    if [ -n "$port" ]; then mapping="${port}:8081"; else mapping=":8081"; fi
    memory=""
    [ "$instance" = "prod" ] || memory="2G"

    rendered="$(mktemp)"
    bash "$repo_dir/deploy/render-quadlet.sh" \
        "$instance" "$mapping" "$http_port" "$tls_certs" "$memory" \
        "$repo_dir/deploy/mtgc.container" > "$rendered" || { rm -f "$rendered"; return 1; }
    mtgc_store_stamp_unit "$rendered"
    # setup.sh splices the shared reference volume in when the host has it; an
    # installed unit that carries it keeps it.
    if grep -q '^Volume=mtgc-shared-ref:' "$unit"; then
        sed -i '/^Volume=mtgc-.*-data/a Volume=mtgc-shared-ref:/shared:ro,z' "$rendered"
        sed -i '/^Environment=MTGC_HOME/a Environment=MTGC_SHARED_DB=/shared/shared.sqlite' "$rendered"
    fi

    if cmp -s "$unit" "$rendered"; then
        rm -f "$rendered"
        return 0
    fi

    echo "==> Installed Quadlet differs from this checkout's render ($unit):"
    diff -u "$unit" "$rendered" || true

    lost="$(grep -E '^(PublishPort|Volume|Environment|EnvironmentFile|Image)=' "$unit" \
        | grep -vxFf "$rendered" || true)"
    if [ -n "$lost" ]; then
        echo "==> CONVERGE REFUSED: the installed unit carries values the template cannot reproduce:" >&2
        echo "$lost" | sed 's/^/      /' >&2
        echo "    Record them so the render owns them, e.g. for a plaintext listener:" >&2
        echo "      echo MTGC_HTTP_PUBLISH_PORT=<port> >> $env_file   (and MTGC_PUBLISH_PORT=<port> for the HTTPS host port)" >&2
        echo "    or remove the line from $unit if it is wrong. Nothing was changed." >&2
        rm -f "$rendered"
        return 1
    fi

    stamp="$(date -u +%Y%m%dT%H%M%SZ)"
    cp -p "$unit" "${unit}.${stamp}.bak"
    echo "==> Rewriting $unit (previous kept as ${unit}.${stamp}.bak)"
    cat "$rendered" > "$unit"
    rm -f "$rendered"
    systemctl --user daemon-reload
}
