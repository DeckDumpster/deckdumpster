#!/bin/sh
# Writes collection-flavor.json: the flavor text of every printing in collection-page1.json (and the unowned sample),
# keyed "SET CN", one string per face. From Scryfall's /cards/collection, 75 a request. The deckdumpster API stores
# flavor_text but returns it from neither search_cards nor get_card yet; the real sheet gets it from get_card.
# Usage: sh collection-flavor.sh
set -eu
cd "$(dirname "$0")"; tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
jq -s '[.[].results[] | {set: .set_code, collector_number}] | unique' collection-page1.json unowned-sample.json > "$tmp/ids"
n=$(jq length "$tmp/ids"); i=0
while [ "$i" -lt "$n" ]; do
  jq -c --argjson i "$i" '{identifiers: .[$i:$i+75]}' "$tmp/ids" |
    curl -sf -X POST https://api.scryfall.com/cards/collection -H 'Content-Type: application/json' \
      -H 'Accept: application/json' -H 'User-Agent: deckdumpster-design-mock/0.1' --data-binary @- > "$tmp/r$i.json"
  i=$((i + 75)); sleep 0.2
done
jq -s '{about: "Flavor text per printing and face, from Scryfall (data/collection-flavor.sh), until get_card returns it."}
  + ([.[].data[]] | map({key: "\(.set | ascii_upcase) \(.collector_number)",
      value: (if .card_faces and (.flavor_text | not) then [.card_faces[].flavor_text] else [.flavor_text] end)}) | from_entries)' "$tmp"/r*.json > collection-flavor.json
jq -r '"\(length - 1) printings, \([to_entries[] | select(.value | arrays | any(. != null))] | length) with flavor"' collection-flavor.json
