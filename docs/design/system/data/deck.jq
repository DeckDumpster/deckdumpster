# get_deck → the deck mock's data: the deck, and one row per line with its card object folded in (search_cards' row shape),
# its copies' ids, and analyze_mana / validate_deck as given. Usage:
#   jq --slurpfile mana mana.json --slurpfile valid valid.json -f deck.jq get_deck.json > deck-ID.json
. as $d
| { about: "get_deck \($d.deck.id) (2026-12-14), with analyze_mana and validate_deck; the deck mock reads it. Lines are the deck's assigned copies, one per printing, finish and zone.",
    deck: $d.deck,
    mana: $mana[0], validation: $valid[0],
    lines: [ $d.lines[] | . as $l | $d.cards[$l.printing_id] as $c
      | ($c | {name, type_line, mana_cost, cmc, colors, color_identity, rarity, set_code, set_name, collector_number, image_uri, artist,
               frame_effects, border_color, full_art, promo, finishes, layout, oracle_text, keywords, power, toughness, tcg_price, ck_price, ck_url})
        + { printing_id: $l.printing_id, zone: $l.zone, finish: $l.finish, qty: $l.qty, reserved: $l.reserved, copy_ids: [$l.copies[].copy_id] } ] }
