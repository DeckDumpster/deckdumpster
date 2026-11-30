"""The ``lines_digest`` of the ``/mcp`` ``get_deck`` result, part of that tool's contract.

A client that copies a deck document recomputes it and refuses a copy whose lines or
card fields were altered. The canonical form is dumpstar's (``digest.rs``): SHA-256,
lowercase hex, over one LF-terminated row per line, rows sorted, of TAB-separated
cells ``printing_id``, ``qty``, ``reserved`` (0 when absent), then each of
``DIGEST_CARD_FIELDS`` from that line's card object as compact JSON (``null`` when
absent; arrays sorted by each element's compact JSON). A value is taken as the card
object serves it: one served as a string of JSON is digested as a string. A line's
zone is not part of it.

``DIGEST_CARD_FIELDS`` is part of the contract: changing it changes every digest.
Prices, image URIs and ``in_decks`` are left out, so a price refresh changes none.
"""

from __future__ import annotations

import hashlib
import json

DIGEST_CARD_FIELDS = (
    "name", "type_line", "mana_cost", "cmc", "rarity", "colors", "color_identity",
    "set_code", "collector_number",
)


def _compact(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _count(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def lines_digest(lines, cards) -> str | None:
    """None when ``lines`` is not a list of lines each with a card id and a qty."""
    if not isinstance(lines, list):
        return None
    rows = []
    for line in lines:
        card_id, qty = line.get("printing_id"), line.get("qty")
        if not isinstance(card_id, str) or not _count(qty):
            return None
        reserved = line.get("reserved")
        row = [card_id, str(qty), str(reserved if _count(reserved) else 0)]
        card = cards.get(card_id) or {}
        for field in DIGEST_CARD_FIELDS:
            value = card.get(field)
            if isinstance(value, list):
                value = sorted(value, key=_compact)
            row.append(_compact(value))
        rows.append("\t".join(row))
    canonical = "".join(f"{row}\n" for row in sorted(rows))
    return hashlib.sha256(canonical.encode()).hexdigest()
