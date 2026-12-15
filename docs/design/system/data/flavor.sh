#!/bin/sh
# Adds each printing's flavor text to a card page data file, from Scryfall's /cards/collection
# (by set and collector number, 75 a request). The deckdumpster API stores flavor_text but does not
# return it yet; the real page gets it from get_card. Usage: sh flavor.sh card-solring.json
set -eu
f=$1; tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
n=$(jq '.printings | length' "$f"); i=0
while [ "$i" -lt "$n" ]; do
  jq -c --argjson i "$i" '{identifiers: [.printings[$i:$i+75][] | {set: (.set | ascii_downcase), collector_number: .cn}]}' "$f" |
    curl -sf -X POST https://api.scryfall.com/cards/collection -H 'Content-Type: application/json' \
      -H 'Accept: application/json' -H 'User-Agent: deckdumpster-design-mock/0.1' --data-binary @- > "$tmp/$i.json"
  i=$((i + 75)); sleep 0.2
done
jq -s '[.[].data[]] | map({key: "\(.set | ascii_upcase) \(.collector_number)", value: (.flavor_text // .card_faces[0].flavor_text // null)}) | from_entries' "$tmp"/*.json > "$tmp/flavor.json"
jq --slurpfile fl "$tmp/flavor.json" '.printings |= map(.flavor = $fl[0]["\(.set) \(.cn)"])
  | .about += " Flavor text per printing is from Scryfall (data/flavor.sh) until get_card returns it."' "$f" > "$tmp/out.json"
mv "$tmp/out.json" "$f"
jq -r '"\(.printings | length) printings, \([.printings[] | select(.flavor)] | length) with flavor"' "$f"
