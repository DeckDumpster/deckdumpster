"""The looked-up fields of a /mcp card object: what a card does, its lowest rarity, and
the printing's flavor text.

``card_detail`` (get_card, get_cards, the deck documents and /api/card) and the MCP
``search_cards`` both merge these in, so one printing reads the same through either.
"""

from __future__ import annotations

import json

from mtg_collector.search.keywords import RARITY_ORDER

_STATS = tuple(face + stat for face in ("", "face1_")
               for stat in ("power", "toughness", "loyalty", "defense"))

#: A rarity's rank as SQL, NULL for one the order does not name.
_RANK = "CASE other.rarity {} END".format(
    " ".join(f"WHEN '{rarity}' THEN {rank}" for rarity, rank in RARITY_ORDER.items()))


#: Layouts that print two spells on one face, each part a card face in the Scryfall object.
_TWO_SPELLS = ("adventure", "prepare", "split")


def card_rules(conn, printing_ids) -> dict[str, dict]:
    """{printing_id: rules fields and flavor text} for the ids that are printings.

    ``power``, ``toughness``, ``loyalty`` and ``defense`` are the front face's and the
    ``face1_`` ones the back face's, each absent when that face has none. ``min_rarity`` is the
    lowest rarity of any printing of the card in the catalog. ``faces`` is there for a card
    that prints two spells on one face: each part's name, cost, type and text, in printed order.
    ``flavor_text`` is the printing's own, as stored (a double-faced card's is its first
    face's), or None. One statement, with one parameter however many ids there are.
    """
    rows = conn.execute(
        f"""
        SELECT p.printing_id, {", ".join(f"p.{stat}" for stat in _STATS)},
               p.flavor_text, p.layout, p.raw_json,
               card.oracle_text, card.keywords,
               (SELECT other.rarity FROM printings other
                WHERE other.oracle_id = p.oracle_id AND {_RANK} IS NOT NULL
                ORDER BY {_RANK} LIMIT 1) AS min_rarity
        FROM printings p
        JOIN cards card ON p.oracle_id = card.oracle_id
        WHERE p.printing_id IN (SELECT value FROM json_each(?))
        """,
        (json.dumps(list(printing_ids)),),
    ).fetchall()
    found = {}
    for row in rows:
        rules = {
            "oracle_text": _oracle_text(row["oracle_text"], row["raw_json"]),
            "keywords": json.loads(row["keywords"]) if row["keywords"] else [],
            "min_rarity": row["min_rarity"],
            "flavor_text": row["flavor_text"] or None,
        }
        for stat in _STATS:
            if row[stat] is not None:
                rules[stat] = row[stat]
        if row["layout"] in _TWO_SPELLS and row["raw_json"]:
            rules["faces"] = [
                {field: face[field] for field in ("name", "mana_cost", "type_line", "oracle_text")}
                for face in json.loads(row["raw_json"])["card_faces"]]
        found[row["printing_id"]] = rules
    return found


def with_rules(conn, cards: list[dict]) -> list[dict]:
    """These rows of a page's card list, each with its printing's ``card_rules``, so that the
    card modal opens on all the card says."""
    rules = card_rules(conn, {card["printing_id"] for card in cards})
    for card in cards:
        card.update(rules[card["printing_id"]])
    return cards


def card_texts(conn, oracle_ids) -> dict[str, str]:
    """{oracle_id: every face's text} for the ids that are cards, in one statement. Any
    printing's Scryfall object serves: a card's printings carry the same text."""
    rows = conn.execute(
        """
        SELECT card.oracle_id, card.oracle_text,
               (SELECT p.raw_json FROM printings p
                 WHERE p.oracle_id = card.oracle_id AND p.raw_json IS NOT NULL LIMIT 1) AS raw_json
        FROM cards card
        WHERE card.oracle_id IN (SELECT value FROM json_each(?))
        """,
        (json.dumps(list(oracle_ids)),),
    )
    return {row["oracle_id"]: _oracle_text(row["oracle_text"], row["raw_json"]) for row in rows}


def _oracle_text(card_text: str | None, raw_json: str | None) -> str:
    """Every face's text. ``cards.oracle_text`` holds only the first face's when the
    Scryfall object carries its text per face."""
    scryfall = json.loads(raw_json) if raw_json else {}
    if "oracle_text" in scryfall or "card_faces" not in scryfall:
        return card_text or ""
    texts = []
    for face in scryfall["card_faces"]:
        text = face.get("oracle_text", "")
        # A reversible card prints the same face twice.
        if not texts or text != texts[-1]:
            texts.append(text)
    return "\n//\n".join(texts)
