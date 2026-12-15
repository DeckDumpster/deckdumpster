#!/bin/sh
# Writes OUT: the flavor text of every printing in the given mock data files (search_cards' .results or a deck's .lines),
# keyed "SET CN", one string per face. From Scryfall's /cards/collection, 75 a request. The deckdumpster API stores
# flavor_text but returns it from neither search_cards nor get_card yet; the real pages get it from get_card.
# Usage: sh flavor-rows.sh collection-flavor.json collection-page1.json unowned-sample.json
#        sh flavor-rows.sh deck-32-flavor.json deck-32.json
set -eu
cd "$(dirname "$0")"; out=$1; shift
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
jq -s '[.[] | (.results // .lines)[] | {set: .set_code, collector_number}] | unique' "$@" > "$tmp/ids"
n=$(jq length "$tmp/ids"); i=0
while [ "$i" -lt "$n" ]; do
  jq -c --argjson i "$i" '{identifiers: .[$i:$i+75]}' "$tmp/ids" |
    curl -sf -X POST https://api.scryfall.com/cards/collection -H 'Content-Type: application/json' \
      -H 'Accept: application/json' -H 'User-Agent: deckdumpster-design-mock/0.1' --data-binary @- > "$tmp/r$i.json"
  i=$((i + 75)); sleep 0.2
done
jq -s '{about: "Flavor text per printing and face, from Scryfall (data/flavor-rows.sh), until get_card returns it."}
  + ([.[].data[]] | map({key: "\(.set | ascii_upcase) \(.collector_number)",
      value: (if .card_faces and (.flavor_text | not) then [.card_faces[].flavor_text] else [.flavor_text] end)}) | from_entries)' "$tmp"/r*.json > "$out"
jq -r '"\(length - 1) printings, \([to_entries[] | select(.value | arrays | any(. != null))] | length) with flavor"' "$out"
