# get_cube result -> the trimmed cube the cube-page mock reads. Run: jq -f cube.jq get_cube.json > cube-1.json
.cube | {
  id, name, description, value: .total_value, line_count, card_count, rule: .source_rule,
  packs: [.packs[]? | {id, name, card_count}],
  lines: [.lines[] as $l | {
    n: $l.name, q: $l.qty, mc: $l.mana_cost, cmc: $l.cmc, c: $l.colors, t: $l.type_line, r: $l.rarity,
    p: $l.price, img: $l.image_uri, set: $l.set_code, cn: $l.collector_number, text: $l.oracle_text,
    held: $l.counts.held, oo: $l.counts.held_on_order, short: $l.counts.short, buy: $l.counts.to_buy,
    other: [($l.held + $l.held_on_order)[] | select(.printing_id != $l.printing_id) | "\(.set_code | ascii_upcase) #\(.collector_number)"]
  }],
  changes: [.changes[-40:][] | {n: .name, at: .changed_at[:10], from: .qty_before, to: .qty_after}]
}
