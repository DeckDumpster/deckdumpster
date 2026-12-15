# get_price_history → the design pages' price series: every 7th point of each key plus the last, as [date, price].
# Usage: jq -c --arg keys "tcgplayer_normal,cardkingdom_buylist_normal" -f history.jq history.json
($keys | split(",")) as $k
| with_entries(select(.key as $x | $k | index($x)))
| map_values(. as $s | [range(0; length; 7) as $i | $s[$i]] + [$s[-1]] | unique_by(.date) | map([.date, .price]))
