"""A cube as the virtual table drafts from it (`/api/play/cubes`, `/api/play/cubes/{id}`).

The shape is the table's contract: "The cube, from deckdumpster" in
DeckDumpster/remote-magic `docs/drafting.md`. Nothing here says what a card cost,
where it was ordered or what else holds it. Reading changes nothing.
"""

from __future__ import annotations

from mtg_collector.db.models import CubeRepository
from mtg_collector.utils import parse_json_array


def table_cubes(conn) -> list[dict]:
    """[{"id", "name", "packs", "cards"}] of every cube, by name."""
    return CubeRepository(conn).table_listing()


def _deals(rows, rule: dict | None) -> dict:
    """{(printing id, finish): how many a draft may deal} of the loose ``rows`` among ``rows``.

    With a source rule, a card's loose copies share the rule's number for its rarity,
    taken in the rows' order. Its rarity is that of its printing in the rule's set
    when the cube holds one (loose or packed), else of its first held printing by set
    and number. A rarity the rule has no number for is not limited.
    """
    left = {}
    if rule:
        for row in sorted(rows, key=lambda r: (r["set_code"] != rule["set_code"], r["set_code"],
                                               r["number_sortable"], r["printing_id"])):
            left.setdefault(row["oracle_id"], rule["qty"].get(row["rarity"]))
    deals = {}
    for row in rows:
        if row["pack_id"] is not None:
            continue
        deal = row["count"]
        if left.get(row["oracle_id"]) is not None:
            deal = min(deal, left[row["oracle_id"]])
            left[row["oracle_id"]] -= deal
        deals[row["printing_id"], row["finish"]] = deal
    return deals


def _card(row, deal: int) -> dict:
    return {"printing": row["printing_id"], "finish": row["finish"], "count": row["count"],
            "deal": deal, "name": row["name"], "set": row["set_code"].upper(),
            "number": row["collector_number"], "rarity": row["rarity"],
            "type": row["type_line"], "cost": row["mana_cost"], "value": row["cmc"],
            "colors": parse_json_array(row["colors"]), "picture": row["image_uri"],
            "back": row["back"]}


def table_cube(conn, cube_id: int) -> dict | None:
    """{"id", "name", "order", "packs", "cards"} of a cube, or None when there is no such cube.

    ``packs`` hold their own copies, each dealt as often as held; ``cards`` are the
    copies held in no pack, which alone share a source rule's limits.
    """
    repo = CubeRepository(conn)
    cube = repo.get(cube_id)
    if cube is None:
        return None
    rows = repo.owned_by_printing(cube_id)
    deals = _deals(rows, cube["source_rule"])
    packs = {p["id"]: {**p, "cards": []} for p in repo.pack_names(cube_id)}
    loose = []
    for row in rows:
        if row["pack_id"] is None:
            loose.append(_card(row, deals[row["printing_id"], row["finish"]]))
        else:
            packs[row["pack_id"]]["cards"].append(_card(row, row["count"]))
    # "name" until a cube has a setting for the order.
    return {"id": cube["id"], "name": cube["name"], "order": "name",
            "packs": list(packs.values()), "cards": loose}
