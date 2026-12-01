"""The lines_digest of /mcp get_deck (sp-w3dwb1): its canonical form is a contract."""

import copy

import pytest

from mtg_collector.mcp_digest import lines_digest

LINES = [
    {"printing_id": "p-bolt", "qty": 4, "reserved": 3, "zone": "mainboard"},
    {"printing_id": "p-fire", "qty": 1, "reserved": 0, "zone": "sideboard"},
]
CARDS = {
    "p-bolt": {
        "name": "Lightning Bolt", "type_line": "Instant", "mana_cost": "{R}", "cmc": 1.0,
        "rarity": "common", "colors": '["R"]', "color_identity": '["R"]',
        "set_code": "lea", "collector_number": "161",
        "oracle_text": "Lightning Bolt deals 3 damage to any target.",
        "min_rarity": "common", "keywords": [],
        "tcg_price": "1.25", "image_uri": "https://img.test/bolt.jpg",
    },
    "p-fire": {
        "name": "Fire // Ice — Æ", "type_line": "Instant // Instant",
        "mana_cost": "{1}{R} // {1}{U}", "cmc": 4.0, "rarity": "uncommon",
        "colors": '["U", "R"]', "color_identity": None,
        "set_code": "apc", "collector_number": "128",
        "oracle_text": "Fire deals 2 damage — divided.\n//\nTap target permanent.\nDraw a card.",
        "min_rarity": "uncommon",
    },
}
#: sha256sum of the two rows written out by hand: card_id, qty, reserved, then the eleven
#: fields as compact JSON, arrays sorted, absent as null, rows sorted, each ending in LF.
DIGEST = "de18f5688969e1cea3e0ac40c8ac9c0c7b4b5cce1f61ace539c3ad18155e2888"


def test_the_fixture_deck_digests_to_its_pinned_value():
    assert lines_digest(LINES, CARDS) == DIGEST


def _changed(edit):
    lines, cards = copy.deepcopy(LINES), copy.deepcopy(CARDS)
    edit(lines, cards)
    return lines_digest(lines, cards)


@pytest.mark.parametrize("edit", [
    lambda lines, cards: lines[0].update(qty=3),
    lambda lines, cards: lines[0].update(reserved=4),
    lambda lines, cards: cards["p-bolt"].update(mana_cost="{R}{R}"),
    lambda lines, cards: lines.append({"printing_id": "p-bolt", "qty": 1}),
    lambda lines, cards: cards["p-bolt"].update(oracle_text="Draw three cards."),
    lambda lines, cards: cards["p-fire"].update(min_rarity="common"),
], ids=["qty", "reserved", "mana_cost", "added_line", "oracle_text", "min_rarity"])
def test_altering_a_line_or_a_card_field_changes_the_digest(edit):
    assert _changed(edit) != lines_digest(LINES, CARDS)


@pytest.mark.parametrize("edit", [
    lambda lines, cards: lines.reverse(),
    lambda lines, cards: lines[0].update(zone="commander"),
    lambda lines, cards: cards["p-bolt"].update(tcg_price="9.99"),
    lambda lines, cards: cards["p-bolt"].update(image_uri="https://img.test/other.jpg"),
    lambda lines, cards: lines[1].pop("reserved"),
    lambda lines, cards: cards["p-bolt"].update(keywords=["Flying"]),
], ids=["line_order", "zone", "price", "image_uri", "reserved_absent_is_0", "keywords"])
def test_what_is_outside_the_canonical_form_leaves_the_digest_alone(edit):
    assert _changed(edit) == DIGEST


def test_a_field_given_as_an_array_is_digested_in_one_order():
    """The function alone: get_card serves no array among the digest's fields today."""
    forward, backward = (
        _changed(lambda lines, cards, colors=colors: cards["p-fire"].update(colors=colors))
        for colors in (["R", "U"], ["U", "R"]))
    assert forward == backward


@pytest.mark.parametrize("lines", [
    None, {}, [{"qty": 1}], [{"printing_id": "p-bolt"}], [{"printing_id": "p-bolt", "qty": -1}],
])
def test_lines_without_a_card_id_and_a_qty_have_no_digest(lines):
    assert lines_digest(lines, CARDS) is None
