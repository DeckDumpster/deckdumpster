# search_cards results (one or more pages, slurped) → the card page's printings of one oracle card, cheapest first, unpriced last.
# Usage: jq -s --arg oracle ORACLE_ID -f printings.jq page1.json page2.json
def arr: if . == null then [] elif type == "string" then fromjson else . end;
[ .[] | .results[] | select(.oracle_id == $oracle) ]
| unique_by(.printing_id)
| map({set: (.set_code | ascii_upcase), set_name, cn: .collector_number, rarity, artist,
        printed_name: (if .oracle_name then .name else null end),
        finishes: (.finishes | arr), image: .image_uri,
        tcg: (.tcg_price | if . then tonumber else null end), ck_buy: (.ck_price | if . then tonumber else null end),
        border_color, frame_effects: (.frame_effects | arr), full_art, promo, copies: []})
| sort_by([(.tcg == null), (.tcg // 0)])
