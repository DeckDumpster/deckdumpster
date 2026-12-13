"""What a page showing cards you may not own needs to say about each one.

The booster pages get their cards from the MTGJSON sheet tables, which know
nothing about the caller's copies or about the catalogue's finishes. Owned is
what Set browse counts as owned.
"""

import json
import sqlite3

from mtg_collector.db.set_browse import finish_counts, owned_by_finish

_BATCH = 500


def attach_browse_fields(conn: sqlite3.Connection, cards: list[dict]) -> None:
    """Set what is owned on every card, plus what the catalogue says about it.

    `owned` is the per-finish pip row, as Set browse sends it, and `owned_qty`
    its total. The catalogue fields (`finishes`, `type_line`, `mana_cost`, `cmc`, `layout`,
    `set_name`) are what the shared card tile and modal read.
    """
    ids = list({c["printing_id"] for c in cards})
    catalogue: dict[str, dict] = {}
    owned: dict[str, dict] = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        marks = ",".join("?" * len(batch))
        for row in conn.execute(
            f"""SELECT p.printing_id, p.finishes, p.layout, c.type_line, c.mana_cost,
                       c.cmc, s.set_name
                  FROM printings p
                  JOIN cards c ON c.oracle_id = p.oracle_id
                  JOIN sets s ON s.set_code = p.set_code
                 WHERE p.printing_id IN ({marks})""",
            batch,
        ).fetchall():
            fields = dict(row)
            catalogue[fields.pop("printing_id")] = fields
        owned.update(owned_by_finish(conn, batch))
    for card in cards:
        card.update(catalogue.get(card["printing_id"], {}))
        held = owned.get(card["printing_id"], {})
        card["owned"] = finish_counts(json.loads(card.get("finishes") or "[]"), held)
        card["owned_qty"] = sum(held.values())
