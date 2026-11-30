#!/usr/bin/env bash
#
# Post-deploy check that traverses the actual CDN path (de-dai).
#
# THE DEFECT THIS EXISTS TO REMOVE. On 2026-08-25 six commits deployed and the
# public site showed none of them for a day. Every check anyone ran that evening
# passed: deploy.sh's health check hit https://localhost:<port>, the LAN address
# served the new pages, the container was up, the git checkout was current. The
# only thing that was wrong was the one hop nobody measured — Cloudflare, which
# held each document for 24h because the origin said `public, max-age=86400`
# with no validator to revalidate against.
#
#     A deploy check that does not traverse the CDN is not a deploy check.
#
# Asking the edge whether its own headers look sane would have passed that
# evening too: the headers Cloudflare was serving were internally consistent,
# they just described a day-old page. Only comparing the two SIDES distinguishes
# "the edge is serving what we deployed" from "the edge is serving something,
# plausibly".
#
# THAT COMPARISON NO LONGER USES ETAGS (per Ryan, 2026-09-01: "i think checking
# for an E-tag doesn't make sense. we already eliminated caching as a problem.
# we should just be looking for an HTTP 200 or a known element in the page
# itself."). The ETag assertions had started failing on a site that was serving
# correctly, which is the worst thing a deploy gate can do — three days of red
# main teaches people to ignore it, and then it cannot report the real outage.
#
# What carries the weight instead, and why it is not weaker:
#   * the document must answer 200 AND contain a known element, so an error
#     page, a login wall or an empty shell cannot pass as "the app";
#   * the content-addressed /static asset the document names must answer 200 at
#     the edge and have BYTE-IDENTICAL CONTENT to the origin, compared by
#     sha256 of the bodies. A digest-bearing URL plus identical bytes says the
#     edge holds this deploy, without depending on a header Cloudflare is free
#     to rewrite.
#
# What it verifies, in order:
#   1. The origin answers 200.
#   2. The public URL answers 200 through Cloudflare.
#   3. The public document CONTAINS a known element, so an error page, a
#      maintenance shell or an access interstitial cannot pass as the app.
#   4. The public Cache-Control has no multi-hour max-age.
#   6. The edge negotiates gzip.
#   7. An asset the document names is content-addressed, the edge serves it
#      immutable, and its BYTES are identical to the origin (de-l23)
#      <-- the one that would have caught the 2026-08-25 outage
#   8. Asked twice with no credential, GET /mcp is a 401 marked no-store and is
#      never a cache HIT: a cached challenge or a cached answer at the edge would
#      be served to a different caller. Also run against a multi-tenant origin.
#
# Step 5 was a conditional re-request asserting 304. It required an ETag to send
# as If-None-Match, so it went with them. Numbering is left alone: renumbering
# would silently break every reference to "step 7" in the beads and the logs.
#
# NO CHECK MAY PASS BY SKIPPING. There is no flag, no unset variable and no
# environment in which this exits 0 without having asked both sides and compared
# them. A Cloudflare Access interstitial is diagnosed BY NAME rather than being
# allowed to surface as a confusing byte mismatch, because a wrong diagnosis
# that is trusted costs more than no diagnosis at all.
#
# Usage: cdn-check.sh [--url URL] [--origin URL] [--path PATH]
#
#   --url     public URL, through Cloudflare   (default https://magic.dumpster.cards)
#   --origin  origin URL, on the deploy box    (default: resolved from the running
#             instance's mode by origin-lib.sh; MTGC_INSTANCE, default prod)
#   --path    document path to compare         (default /)
#
# Against a native Pocket ID origin that gates /health (MTGC_HEALTH_REQUIRE_AUTH=1), set
# MTGC_CDN_CHECK_CLIENT_ID / MTGC_CDN_CHECK_CLIENT_SECRET (the magic-cdn-check client; read
# from ~/.config/mtgc/<MTGC_INSTANCE>/cdn-check.env, or MTGC_CDN_CHECK_ENV, when unset): a
# client_credentials token is fetched from ${MTGC_OIDC_ISSUER:-https://id.gantt.pub}/api/oidc/token
# (override: MTGC_CDN_CHECK_TOKEN_URL) and sent as Bearer on every public request. A 401 is
# diagnosed as "token missing" (no credentials set) or "token refused" (sent, still 401).
#
# Behind Cloudflare Access, set CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET to
# a service token; without one the public request is answered by the Access
# login page and this script says so.
set -uo pipefail

PUBLIC_URL="${MTGC_PUBLIC_URL:-https://magic.dumpster.cards}"
ORIGIN_URL="${MTGC_ORIGIN_URL:-}"
DOC_PATH="/"

while [ $# -gt 0 ]; do
    case "$1" in
        --url)    PUBLIC_URL="$2"; shift 2 ;;
        --origin) ORIGIN_URL="$2"; shift 2 ;;
        --path)   DOC_PATH="$2";   shift 2 ;;
        *) echo "cdn-check: unknown argument '$1'" >&2; exit 2 ;;
    esac
done

# No literal port: the listener a running instance serves depends on its mode.
if [ -z "$ORIGIN_URL" ]; then
    # shellcheck source=origin-lib.sh
    source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/origin-lib.sh"
    mtgc_origin_resolve "${MTGC_INSTANCE:-prod}" \
        || { echo "cdn-check: FAILED — no running origin to resolve." >&2; exit 1; }
fi

PUBLIC_URL="${PUBLIC_URL%/}"
ORIGIN_URL="${ORIGIN_URL%/}"

ACCESS_ARGS=()
if [ -n "${CF_ACCESS_CLIENT_ID:-}" ] && [ -n "${CF_ACCESS_CLIENT_SECRET:-}" ]; then
    ACCESS_ARGS=(-H "CF-Access-Client-Id: ${CF_ACCESS_CLIENT_ID}"
                 -H "CF-Access-Client-Secret: ${CF_ACCESS_CLIENT_SECRET}")
fi
# What gets a request through the edge and is no credential to the app: step 8
# sends these and never the bearer added below.
EDGE_ARGS=("${ACCESS_ARGS[@]}")

fail() {
    echo "cdn-check: FAILED — $*" >&2
    exit 1
}

# The machine credentials live on this host, written by deploy/oidc-env.sh, never in GitHub
# secrets; machine-token.sh is the one place that reads them and mints the token.
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/machine-token.sh"
BEARER_SET=0
ORIGIN_AUTH=()
TOKEN=""
TOKEN="$(mtgc_machine_token "${MTGC_INSTANCE:-prod}")"; _rc=$?
case "$_rc" in
    0) echo "cdn-check: fetched a machine bearer token (machine-token.sh)" >&2
       ACCESS_ARGS+=(-H "Authorization: Bearer ${TOKEN}")
       ORIGIN_AUTH=(-H "Authorization: Bearer ${TOKEN}")
       BEARER_SET=1 ;;
    2) fail "token refused: the issuer gave no access_token for the client in $(mtgc_machine_env_file "${MTGC_INSTANCE:-prod}").
    Nothing about the deploy has been verified." ;;
esac

# A gated /health answers 401 to a caller without a good token. Name which.
assert_not_unauthorized() {
    [ "$(status_of "$1")" = "401" ] || return 0
    if [ "$BEARER_SET" = 1 ]; then
        fail "token refused: ${PUBLIC_URL} answered 401 although a client_credentials token was
    sent. Check that client ${MTGC_CDN_CHECK_CLIENT_ID} is in MTGC_MACHINE_CLIENTS on the origin."
    fi
    fail "token missing: ${PUBLIC_URL} answered 401 and no token was sent. Set
    MTGC_CDN_CHECK_CLIENT_ID and MTGC_CDN_CHECK_CLIENT_SECRET."
}

# Response headers only, lower-cased names so the greps below are not at the
# mercy of which hop last rewrote the casing. `-k` covers the origin's
# self-signed cert on a single-tenant origin; the public side goes through a real certificate and
# is unaffected by it.
headers_of() {
    curl -sS -k -m 20 -o /dev/null -D - "$@" 2>&1 \
        | tr -d '\r' | awk '{ n=index($0,":"); if (n) printf "%s%s\n", tolower(substr($0,1,n)), substr($0,n+1); else print tolower($0) }'
}

# curl writes its own diagnostics into the same stream, so a connection that
# never happened has a message in it. Surfacing that beats reporting the absence
# of a status line, which describes the symptom and not the cause.
transport_error() { printf '%s\n' "$1" | grep -iv '^http/' | grep -i 'curl:' | tail -n1; }

header_value() { printf '%s\n' "$1" | grep -i "^$2:" | tail -n1 | sed "s/^$2: *//i"; }
status_of()    { printf '%s\n' "$1" | grep -E '^http/' | tail -n1 | awk '{print $2}'; }

# Cloudflare Access answers an unauthenticated request with a redirect to the
# team login domain. Left undiagnosed that becomes "the bytes differ", which
# sends the reader to the deploy and the cache — neither of which is wrong.
assert_not_access_wall() {
    local dump="$1"
    printf '%s\n' "$dump" | grep -qi 'cloudflareaccess\.com' || return 0

    # Distinguish "no token" from "token refused". These need opposite actions and
    # the message used to assert the first unconditionally — which on 2026-08-30
    # sent two readers in a row to re-add secrets that had been set the day before.
    # A wrong diagnosis that is trusted costs more than no diagnosis at all, and
    # that principle has to hold for this branch too.
    if [ ${#ACCESS_ARGS[@]} -eq 0 ]; then
        fail "the public URL was answered by the Cloudflare Access login page, and no
    service token was supplied. Nothing about the deploy has been verified. Set
    CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET to an Access service token."
    fi

    # A token WAS sent and Access still refused it. The redirect names the team
    # domain and carries the application's `aud` tag, which is the field that says
    # WHICH Access application refused — the usual cause is a Service Auth policy
    # attached to a different application than the one covering this hostname.
    local team aud
    team=$(printf '%s\n' "$dump" | grep -oiE '[a-z0-9-]+\.cloudflareaccess\.com' | head -1)
    aud=$(printf '%s\n' "$dump" | grep -oE 'kid=[0-9a-f]{64}' | head -1 | cut -d= -f2)
    fail "the public URL was answered by the Cloudflare Access login page even though a
    service token WAS supplied — so the token is being refused, not missing.
    Nothing about the deploy has been verified.
      team domain: ${team:-unknown}
      application: ${aud:-unknown}
    Check that an Access policy on THAT application has Action = 'Service Auth' and
    includes THIS token. A Service Auth policy on a different application, or one
    that includes a different token, produces exactly this."
}

# ── 8. A tokenless /mcp ─────────────────────────────────────────────────────
#
# Run last by both exits below. Twice, because the second ask is the one a cache
# that stored the first would answer.
check_mcp_challenge() {
    local ask dump status cc
    for ask in 1 2; do
        dump="$(headers_of "${EDGE_ARGS[@]}" "${PUBLIC_URL}/mcp")"
        assert_not_access_wall "$dump"
        [ "$(header_value "$dump" cf-cache-status | tr '[:lower:]' '[:upper:]')" != "HIT" ] \
            || fail "step 8: ${PUBLIC_URL}/mcp (ask ${ask}) was answered with cf-cache-status: HIT.
    The edge is caching /mcp, so one caller's answer reaches another. Purge it and
    check the cache rules."
        status="$(status_of "$dump")"
        [ "$status" = "401" ] \
            || fail "step 8: ${PUBLIC_URL}/mcp (ask ${ask}) with no credential answered '${status:-nothing}', not 401.
    $(transport_error "$dump")
    A 303 means MTGC_MCP_RESOURCE is unset on the origin (deploy/oidc-env.sh writes it)."
        cc="$(header_value "$dump" cache-control)"
        printf '%s' "$cc" | grep -qi no-store \
            || fail "step 8: ${PUBLIC_URL}/mcp (ask ${ask}) answered 401 without no-store
    (Cache-Control: ${cc:-none})."
    done
}

# ── 1. The origin ───────────────────────────────────────────────────────────
#
# `Accept-Encoding: identity` on BOTH sides. The asset bytes must be compared as
# the same representation: Cloudflare re-compresses on its own schedule, so
# letting either side pick its encoding would make the comparison a coin toss.
ORIGIN_DUMP="$(headers_of "${ORIGIN_AUTH[@]}" -H 'Accept-Encoding: identity' "${ORIGIN_URL}${DOC_PATH}")"
ORIGIN_STATUS="$(status_of "$ORIGIN_DUMP")"
# A multi-tenant origin answers 401 (Access mode) or a 303 to sign-in (native
# OIDC mode, sp-rge37q) to every route but /health until shown an identity bound
# to a tenant, which a service token (no email) never is.
# So the document, its asset and the byte comparison are unreachable by this
# check there; /health is public and carries the build id the image was built
# from, and that is what the edge is compared on instead. Stale or error
# responses from Cloudflare still fail: the build must match the origin's.
if [ "$ORIGIN_STATUS" = "401" ] || [ "$ORIGIN_STATUS" = "303" ]; then
    build_of() { printf '%s' "$1" | grep -oE '"build": *"[^"]+"' | head -n1 | sed -E 's/.*: *"([^"]+)"/\1/'; }
    HEALTH_PATH=/health
    ORIGIN_HEALTH_DUMP="$(headers_of "${ORIGIN_AUTH[@]}" "${ORIGIN_URL}${HEALTH_PATH}")"
    [ "$(status_of "$ORIGIN_HEALTH_DUMP")" = "200" ] \
        || fail "the origin ${ORIGIN_URL}${HEALTH_PATH} did not answer 200 (the document answered ${ORIGIN_STATUS}).
    $(transport_error "$ORIGIN_HEALTH_DUMP")"
    ORIGIN_BUILD="$(build_of "$(curl -sS -k -m 20 "${ORIGIN_AUTH[@]}" "${ORIGIN_URL}${HEALTH_PATH}" 2>/dev/null)")"
    [ -n "$ORIGIN_BUILD" ] \
        || fail "the origin ${ORIGIN_URL}${HEALTH_PATH} reports no build id, so the CDN
    cannot be shown to serve this deploy. The image was built without BUILD_ID."
    PUBLIC_HEALTH_DUMP="$(headers_of "${ACCESS_ARGS[@]}" "${PUBLIC_URL}${HEALTH_PATH}")"
    assert_not_access_wall "$PUBLIC_HEALTH_DUMP"
    assert_not_unauthorized "$PUBLIC_HEALTH_DUMP"
    PUBLIC_HEALTH_STATUS="$(status_of "$PUBLIC_HEALTH_DUMP")"
    [ "$PUBLIC_HEALTH_STATUS" = "200" ] \
        || fail "the public URL ${PUBLIC_URL}${HEALTH_PATH} answered '${PUBLIC_HEALTH_STATUS:-nothing}', not 200.
    $(transport_error "$PUBLIC_HEALTH_DUMP")"
    PUBLIC_BUILD="$(build_of "$(curl -sS -k -m 20 "${ACCESS_ARGS[@]}" "${PUBLIC_URL}${HEALTH_PATH}" 2>/dev/null)")"
    [ "$PUBLIC_BUILD" = "$ORIGIN_BUILD" ] \
        || fail "the edge is serving build '${PUBLIC_BUILD:-none}' on ${HEALTH_PATH}, the origin is
    running '${ORIGIN_BUILD}'. Cloudflare holds a different deploy than the one running."
    check_mcp_challenge
    echo "cdn-check: OK — ${PUBLIC_URL}${HEALTH_PATH} answers 200 with build ${ORIGIN_BUILD:0:12},"
    echo "           the build the origin is running (multi-tenant: identity-gated routes not probed)."
    exit 0
fi
[ "$ORIGIN_STATUS" = "200" ] \
    || fail "the origin ${ORIGIN_URL}${DOC_PATH} answered '${ORIGIN_STATUS:-nothing}', not 200.
    $(transport_error "$ORIGIN_DUMP")
    The CDN cannot be serving a current deploy of something that is not running."

# ── 2. The edge ─────────────────────────────────────────────────────────────
PUBLIC_DUMP="$(headers_of "${ACCESS_ARGS[@]}" -H 'Accept-Encoding: identity' "${PUBLIC_URL}${DOC_PATH}")"
assert_not_access_wall "$PUBLIC_DUMP"
assert_not_unauthorized "$PUBLIC_DUMP"
PUBLIC_STATUS="$(status_of "$PUBLIC_DUMP")"
[ "$PUBLIC_STATUS" = "200" ] \
    || fail "the public URL ${PUBLIC_URL}${DOC_PATH} answered '${PUBLIC_STATUS:-nothing}', not 200.
    $(transport_error "$PUBLIC_DUMP")"

# ── 3. Is it actually the app? ──────────────────────────────────────────────
#
# A 200 alone is nearly worthless here: an error page, a maintenance shell and a
# login interstitial are all 200s. So the document must also CONTAIN something
# only the real page has. Override with MTGC_PUBLIC_MARKER when the title moves.
PUBLIC_MARKER="${MTGC_PUBLIC_MARKER:-<title>MTG Collection Tools</title>}"
PUBLIC_BODY="$(curl -sS -k -m 20 "${ACCESS_ARGS[@]}" -H 'Accept-Encoding: identity' \
    "${PUBLIC_URL}${DOC_PATH}" 2>/dev/null)"
printf '%s' "$PUBLIC_BODY" | grep -qF -- "$PUBLIC_MARKER" \
    || fail "the public document answered 200 but does not contain '${PUBLIC_MARKER}'.
    Something is being served at that URL and it is not the app — an error page,
    a maintenance shell or an access interstitial all answer 200."

# ── 4. Cache-Control ────────────────────────────────────────────────────────
#
# A document may be stored; it may not be reused for hours without asking. The
# threshold is 60s rather than 0 so a deliberate short max-age stays legal,
# while the 86400 that caused the outage cannot come back unnoticed.
PUBLIC_CC="$(header_value "$PUBLIC_DUMP" cache-control)"
MAX_AGE="$(printf '%s' "$PUBLIC_CC" | grep -oE '(^|[^-])max-age=[0-9]+' | grep -oE '[0-9]+$' | sort -n | tail -n1)"
if [ -n "$MAX_AGE" ] && [ "$MAX_AGE" -ge 60 ]; then
    fail "the public document is cacheable for ${MAX_AGE}s without revalidating
    (Cache-Control: ${PUBLIC_CC}). A deploy stays invisible for that long."
fi

# ── 6. Compression, through the edge ────────────────────────────────────────
GZIP_DUMP="$(headers_of "${ACCESS_ARGS[@]}" -H 'Accept-Encoding: gzip' "${PUBLIC_URL}${DOC_PATH}")"
assert_not_access_wall "$GZIP_DUMP"
GZIP_ENC="$(header_value "$GZIP_DUMP" content-encoding)"
printf '%s' "$GZIP_ENC" | grep -qi gzip \
    || fail "the edge served '${GZIP_ENC:-no}' content-encoding to a client offering gzip."

# ── 7. The assets the document names ────────────────────────────────────────
#
# Since de-l23 the server rewrites each /static reference to carry the digest of
# its bytes, and answers that URL `immutable` for a year. Two things can go
# wrong at the edge and neither is visible from localhost: the rewrite may not
# reach the public document at all, and the edge may serve an asset that is not
# what the origin holds -- which, under a year-long promise, is a cache nobody
# can revalidate out of. Both are checked here for the same reason step 3
# exists.
#
# This step cannot pass by skipping either: a document that names no
# content-addressed asset is itself the finding.
ASSET_PATH="$(printf '%s' "$PUBLIC_BODY" \
    | grep -oE '/static/[A-Za-z0-9_./-]+\.[0-9a-f]{16}\.[A-Za-z0-9]+' | head -n1)"
[ -n "$ASSET_PATH" ] \
    || fail "the public document names no content-addressed asset. Every /static
    reference should carry a digest (/static/shared.<16 hex>.css); without one
    each asset costs a conditional round trip per page load, and an origin that
    stopped rewriting them is the reason."

ASSET_ORIGIN="$(headers_of -H 'Accept-Encoding: identity' "${ORIGIN_URL}${ASSET_PATH}")"
[ "$(status_of "$ASSET_ORIGIN")" = "200" ] \
    || fail "the origin answered '$(status_of "$ASSET_ORIGIN")' for ${ASSET_PATH}, an asset
    URL its own document names. The page renders unstyled."

ASSET_DUMP="$(headers_of "${ACCESS_ARGS[@]}" -H 'Accept-Encoding: identity' \
    "${PUBLIC_URL}${ASSET_PATH}")"
assert_not_access_wall "$ASSET_DUMP"
[ "$(status_of "$ASSET_DUMP")" = "200" ] \
    || fail "the edge answered '$(status_of "$ASSET_DUMP")' for ${ASSET_PATH}.
    $(transport_error "$ASSET_DUMP")
    The document names it, so the page renders unstyled for every user."

ASSET_CC="$(header_value "$ASSET_DUMP" cache-control)"
ASSET_MAX_AGE="$(printf '%s' "$ASSET_CC" | grep -oE '(^|[^-])max-age=[0-9]+' | grep -oE '[0-9]+$' | sort -n | tail -n1)"
printf '%s' "$ASSET_CC" | grep -qi immutable && [ -n "$ASSET_MAX_AGE" ] && [ "$ASSET_MAX_AGE" -ge 86400 ] \
    || fail "a content-addressed asset is served '${ASSET_CC:-no Cache-Control}'. The digest
    in ${ASSET_PATH} is what makes a long immutable window correct; serving it
    without one pays for the URL and takes none of the benefit."

# THE LOAD-BEARING COMPARISON. Not the two ETags — the two BODIES. Cloudflare is
# free to rewrite, weaken or drop a validator, and did; it is not free to change
# the bytes without this noticing. A digest-bearing URL means one exact byte
# string, and the edge is promising to hold what it has for ${ASSET_MAX_AGE}s.
body_sha() { curl -sS -k -m 30 "$@" | sha256sum | cut -d' ' -f1; }
PUBLIC_SHA="$(body_sha "${ACCESS_ARGS[@]}" -H 'Accept-Encoding: identity' "${PUBLIC_URL}${ASSET_PATH}")"
ORIGIN_SHA="$(body_sha -H 'Accept-Encoding: identity' "${ORIGIN_URL}${ASSET_PATH}")"
if [ -z "$ORIGIN_SHA" ] || [ "$ORIGIN_SHA" != "$PUBLIC_SHA" ]; then
    fail "the edge is serving DIFFERENT bytes than the origin for ${ASSET_PATH}.
    origin sha256 ${ORIGIN_SHA:-<none>}
    public sha256 ${PUBLIC_SHA:-<none>}
    Purge this path."
fi

check_mcp_challenge

echo "cdn-check: OK — ${PUBLIC_URL}${DOC_PATH} answers 200, is the app,"
echo "           negotiates gzip, and is not held past ${MAX_AGE:-0}s."
echo "           ${ASSET_PATH} is byte-identical to the origin (sha256 ${PUBLIC_SHA:0:12})"
echo "           and immutable for ${ASSET_MAX_AGE}s."
