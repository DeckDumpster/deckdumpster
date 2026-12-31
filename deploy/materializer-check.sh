#!/usr/bin/env bash
#
# The friends' cards alarm: ask the product metrics store for the oldest change
# the materializer reported waiting lately, and have the instance judge the reply
# (`mtg friends-copy check`, db/friends_copy.py). A failure of either fails the
# unit, which alerts.
#
# Usage: bash deploy/materializer-check.sh <instance>
set -euo pipefail

INSTANCE="${1:?usage: materializer-check.sh <instance>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=deploy/store-lib.sh
. "$SCRIPT_DIR/store-lib.sh"
mtgc_store_adopt_instance "$INSTANCE"
mtgc_store_activate

CONTAINER="systemd-mtgc-materializer-${INSTANCE}"
# Where this instance's program pushes (access.env), read back. Unset fails here:
# an instance with accounts on must say where its figures go. Only one instance
# may push to a store, because they all carry the site label of friends_cards.toml.
# The window is as long as the timer's interval.
ENDPOINT="$(podman exec "$CONTAINER" printenv DUMPSTER_OTLP_METRICS_ENDPOINT)"
URL="${ENDPOINT%/opentelemetry/v1/metrics}/api/v1/query"
QUERY='max_over_time(materializer_oldest_waiting_seconds{site="magic.dumpster.cards",view="friends_cards"}[5m])'

reply="$(curl -fsS -m 15 --get --data-urlencode "query=${QUERY}" "$URL")"
printf '%s' "$reply" | podman exec -i "$CONTAINER" mtg friends-copy check
