#!/usr/bin/env bash
#
# One signed-in read of what a person reads, through the address a person uses (sp-ndvq3a).
#
# THE DEFECT THIS EXISTS TO REMOVE. On 2026-12-21 a deploy shipped code that selected
# columns the card catalogue did not have yet. Every card read answered 500 for 13 hours
# while the deploy, the CDN check and the serving check were green: they asked /health and
# the home page, and none of them read a card.
#
# The reads are made as the tenant the deploy's machine client is bound to
# (`mtg tenant machine add <email or id> <client id>`; GET only), from what that tenant already
# holds: the collection, the cards of its first deck, and one card of the collection. Each
# must answer 200 with JSON. Nothing is seeded: a tenant with no deck or no card fails the
# check and the message says so.
#
# Address: prod's public URL (the CDN), since that is the path a person takes; any other
# instance is read at its own origin.
#
# A host with no machine client, or an instance with none bound, prints that the signed-in
# read was SKIPPED. On prod that is a failure.
#
# Usage: signed-read.sh <instance>
set -uo pipefail

INSTANCE="${1:?usage: signed-read.sh <instance>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=origin-lib.sh
source "$SCRIPT_DIR/origin-lib.sh"

fail() { echo "signed-read: ${INSTANCE} FAILED — $*" >&2; exit 1; }
skip() {
    if [ "$INSTANCE" = prod ]; then fail "$* A prod deploy needs the bound machine client."; fi
    echo "signed-read: ${INSTANCE} SKIPPED the signed-in read — $*"
    exit 0
}

if [ "$INSTANCE" = prod ]; then
    BASE="${MTGC_PUBLIC_URL:-https://magic.dumpster.cards}"
else
    mtgc_origin_resolve "$INSTANCE" || fail "no running origin to read."
    BASE="$ORIGIN_URL"
fi
BASE="${BASE%/}"

TOKEN="$(mtgc_machine_token "$INSTANCE")"; rc=$?
case "$rc" in
    0) ;;
    1) skip "this host holds no machine client ($(mtgc_machine_env_file "$INSTANCE"))." ;;
    *) fail "the issuer refused the machine client." ;;
esac
AUTH=(-H "Authorization: Bearer ${TOKEN}")
if [ -n "${CF_ACCESS_CLIENT_ID:-}" ] && [ -n "${CF_ACCESS_CLIENT_SECRET:-}" ]; then
    AUTH+=(-H "CF-Access-Client-Id: ${CF_ACCESS_CLIENT_ID}"
           -H "CF-Access-Client-Secret: ${CF_ACCESS_CLIENT_SECRET}")
fi

BODY="$(mktemp)"; trap 'rm -f "$BODY"' EXIT

# read <path> — GET it; the body lands in $BODY and the status in $CODE.
read_path() {
    CODE="$(curl -sS -k -m 30 -o "$BODY" -w '%{http_code}' "${AUTH[@]}" "${BASE}$1" 2>&1)" \
        || fail "GET $1 did not complete: $CODE"
}
# must_read <path> — 200 with a JSON body, or the deploy fails naming the path.
must_read() {
    read_path "$1"
    if [ "$CODE" = 401 ] && grep -q "reaches /health and nothing else" "$BODY"; then
        skip "no machine client is bound to a tenant (mtg tenant machine add)."
    fi
    [ "$CODE" = 200 ] || fail "GET $1 answered ${CODE}, not 200: $(head -c 300 "$BODY")"
    python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$BODY" 2>/dev/null \
        || fail "GET $1 answered 200 but the body is not JSON: $(head -c 200 "$BODY")"
}

# first <key> — the first value of "key" anywhere in $BODY, empty when there is none.
first() {
    python3 - "$BODY" "$1" <<'PY'
import json, sys
def walk(x, key):
    if isinstance(x, dict):
        if x.get(key) not in (None, ""):
            return x[key]
        x = list(x.values())
    if isinstance(x, list):
        for v in x:
            found = walk(v, key)
            if found is not None:
                return found
    return None
found = walk(json.load(open(sys.argv[1])), sys.argv[2])
print("" if found is None else found)
PY
}

must_read /api/decks
DECK="$(first id)"
[ -n "$DECK" ] || fail "the bound tenant holds no deck, so a deck's cards cannot be read."
must_read "/api/decks/${DECK}/cards"
must_read "/api/collection"
PRINTING="$(first printing_id)"
[ -n "$PRINTING" ] || fail "the bound tenant holds no card, so a card cannot be read."
must_read "/api/card/${PRINTING}"

echo "signed-read: ${INSTANCE} OK (deck ${DECK}, card ${PRINTING}, collection; ${BASE})"
