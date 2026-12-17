"""What the Sealed page does, shared by its ``/api/sealed`` routes and the ``/mcp`` tools.

Each function works on the caller's connection and leaves the commit to them.
Disposing and deleting an entry are ``SealedCollectionRepository``'s own methods.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import replace

from mtg_collector.db.models import (
    Batch,
    BatchRepository,
    CollectionEntry,
    CollectionRepository,
    DeckRepository,
    SealedCollectionEntry,
    SealedCollectionRepository,
    SealedProduct,
    SealedProductCardRepository,
    SealedProductRepository,
)

#: The fields an entry's edit may change; its status moves only by disposing of it.
EDITABLE_FIELDS = (
    "quantity", "condition", "purchase_price", "purchase_date", "source",
    "seller_name", "notes",
)


#: The mtgjson_decks types that are Jumpstart themes; every other deck is a precon.
JUMPSTART_TYPES = ("Jumpstart",)


class SealedRefused(ValueError):
    """The answer is no; the HTTP route sends ``status``, with ``extra`` in the body."""

    def __init__(self, message: str, status: int = 400, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


def image_url(tcgplayer_product_id: str | None) -> str | None:
    if not tcgplayer_product_id:
        return None
    return f"https://tcgplayer-cdn.tcgplayer.com/product/{tcgplayer_product_id}_200w.jpg"


def _require_product(conn: sqlite3.Connection, product_uuid: str | None) -> SealedProduct:
    if not product_uuid:
        raise SealedRefused("sealed_product_uuid required")
    product = SealedProductRepository(conn).get(product_uuid)
    if not product:
        raise SealedRefused(f"Sealed product '{product_uuid}' not found", 404)
    return product


def _require_owned_entry(
    conn: sqlite3.Connection, entry_id: int, product: SealedProduct,
) -> SealedCollectionEntry:
    entry = SealedCollectionRepository(conn).get(entry_id)
    if not entry:
        raise SealedRefused(f"Sealed collection entry {entry_id} not found", 404)
    if entry.sealed_product_uuid != product.uuid or entry.status != "owned":
        raise SealedRefused(
            f"Sealed collection entry {entry_id} is not an owned entry of this product")
    return entry


def crack_entry(conn: sqlite3.Connection, data: dict) -> dict:
    """``crack_jumpstart`` for a caller who names the product instead of its set."""
    product = _require_product(conn, data.get("sealed_product_uuid"))
    entry_id = data.get("sealed_collection_id")
    if not entry_id:
        raise SealedRefused("a theme opens one entry: give sealed_collection_id")
    _require_owned_entry(conn, int(entry_id), product)
    return crack_jumpstart(conn, {**data, "set_code": product.set_code})


def _product_view(conn: sqlite3.Connection, product: SealedProduct) -> dict:
    row = conn.execute(
        "SELECT set_name FROM sets WHERE set_code = ?", (product.set_code,)).fetchone()
    return {
        "uuid": product.uuid,
        "name": product.name,
        "set_code": product.set_code,
        "set_name": row["set_name"] if row else None,
        "category": product.category,
        "subtype": product.subtype,
        "tcgplayer_product_id": product.tcgplayer_product_id,
        "card_count": product.card_count,
        "product_size": product.product_size,
        "release_date": product.release_date,
        "image_url": image_url(product.tcgplayer_product_id),
        "purchase_url_tcgplayer": product.purchase_url_tcgplayer,
        "purchase_url_cardkingdom": product.purchase_url_cardkingdom,
    }


def search_products(
    conn: sqlite3.Connection, q: str = "", set_code: str = "", category: str = "",
    limit: int = 50,
) -> list[dict]:
    """Catalogue products by name, else by set; neither lists nothing."""
    repo = SealedProductRepository(conn)
    if q:
        # A category narrows the matches, so it is applied before the limit (-1: none).
        products = repo.search_by_name(q, limit=-1 if category else limit)
    elif set_code:
        products = repo.list_by_set(set_code.lower())
    else:
        return []
    if category:
        products = [p for p in products if p.category == category]
    cards = SealedProductCardRepository(conn)
    return [{**_product_view(conn, p), "has_contents": cards.has_cards(p.uuid)}
            for p in products[:limit]]


def product_detail(conn: sqlite3.Connection, product_uuid: str) -> dict:
    product = _require_product(conn, product_uuid)
    return {**_product_view(conn, product), "contents_json": product.contents_json}


def _contents_of(product: SealedProduct) -> dict:
    if not product.contents_json:
        return {}
    try:
        return json.loads(product.contents_json)
    except (ValueError, TypeError):
        return {}


def product_contents(conn: sqlite3.Connection, product_uuid: str) -> dict:
    """What opening the product would give."""
    product = _require_product(conn, product_uuid)
    products = SealedProductRepository(conn)

    resolvable = []
    unresolvable = []
    for card in SealedProductCardRepository(conn).get_cards_for_product(product_uuid):
        if card["printing_id"]:
            resolvable.append(card)
        else:
            unresolvable.append({k: card[k] for k in (
                "mtgjson_uuid", "quantity", "is_foil", "zone", "source_type", "source_name")})

    contents = _contents_of(product)
    sub_products = []
    for sealed_ref in contents.get("sealed", []):
        sub_uuid = sealed_ref.get("uuid")
        sub_products.append({
            "name": sealed_ref.get("name", "Unknown"),
            "count": sealed_ref.get("count", 1),
            "uuid": sub_uuid,
            "set": sealed_ref.get("set"),
            "found_in_catalog": bool(sub_uuid) and products.get(sub_uuid) is not None,
        })
    for pack_ref in contents.get("pack", []):
        sub_products.append({
            "name": f"Booster Pack ({pack_ref.get('code', '?')})",
            "count": pack_ref.get("count", 1),
            "uuid": None,
            "set": pack_ref.get("set"),
            "found_in_catalog": False,
        })

    return {
        "cards": resolvable,
        "total_cards": sum(c["quantity"] for c in resolvable),
        "unresolvable": unresolvable,
        "sealed_sub_products": sub_products,
        "other_items": [
            {"name": o.get("name", "Unknown item"), "count": o.get("count", 1)}
            for o in contents.get("other", [])
        ],
        "openable": len(resolvable) > 0,
    }


def list_entries(conn: sqlite3.Connection, **filters) -> list[dict]:
    """The caller's sealed entries; filters are ``SealedCollectionRepository.list_all``'s."""
    entries = SealedCollectionRepository(conn).list_all(**filters)
    for entry in entries:
        entry["image_url"] = image_url(entry.get("tcgplayer_product_id"))
    return entries


def add_entry(conn: sqlite3.Connection, data: dict) -> dict:
    product = _require_product(conn, data.get("sealed_product_uuid"))
    repo = SealedCollectionRepository(conn)
    new_id = repo.add(SealedCollectionEntry(
        id=None,
        sealed_product_uuid=product.uuid,
        quantity=data.get("quantity", 1),
        condition=data.get("condition", "Near Mint"),
        purchase_price=data.get("purchase_price"),
        purchase_date=data.get("purchase_date"),
        source=data.get("source"),
        seller_name=data.get("seller_name"),
        notes=data.get("notes"),
        status=data.get("status", "owned"),
    ))
    created = repo.get(new_id)
    return {
        "id": created.id,
        "sealed_product_uuid": created.sealed_product_uuid,
        "product_name": product.name,
        "set_code": product.set_code,
        "category": product.category,
        "quantity": created.quantity,
        "condition": created.condition,
        "purchase_price": created.purchase_price,
        "purchase_date": created.purchase_date,
        "source": created.source,
        "seller_name": created.seller_name,
        "notes": created.notes,
        "status": created.status,
        "added_at": created.added_at,
        "image_url": image_url(product.tcgplayer_product_id),
    }


def update_entry(conn: sqlite3.Connection, entry_id: int, data: dict) -> None:
    repo = SealedCollectionRepository(conn)
    entry = repo.get(entry_id)
    if not entry:
        raise SealedRefused("Not found", 404)
    for name in EDITABLE_FIELDS:
        if name in data:
            setattr(entry, name, data[name])
    repo.update(entry)


def jumpstart_themes(conn: sqlite3.Connection, set_code: str) -> list[dict]:
    """A set's Jumpstart themes, each with its variations' deck names.

    A variation of a theme with several carries ``distinct``: what it holds that
    at least one sibling does not.
    """
    placeholders = ",".join("?" * len(JUMPSTART_TYPES))
    rows = conn.execute(
        f"""SELECT name, base_name, variation, type, main_count, deck_data
            FROM mtgjson_decks
            WHERE set_code = ? AND type IN ({placeholders})
            ORDER BY base_name, variation, name""",
        (set_code.lower(), *JUMPSTART_TYPES),
    ).fetchall()

    # Group siblings under the same base_name.
    groups: dict = {}
    order: list = []
    for r in rows:
        key = r["base_name"]
        if key not in groups:
            groups[key] = {
                "base_name": key,
                "type": r["type"],
                "variations": [],
            }
            order.append(key)
        groups[key]["variations"].append({
            "name": r["name"],
            "variation": r["variation"],
            "main_count": r["main_count"],
            "_deck_data": r["deck_data"],
        })

    # Resolve distinct cards for groups that have more than one variation.
    # "distinct" for a variation = cards present here but absent from at least
    # one sibling, compared as (name, aggregated-count) pairs.
    multi_groups = [g for g in groups.values() if len(g["variations"]) > 1]
    all_uuids: set = set()
    for g in multi_groups:
        for v in g["variations"]:
            for entry in json.loads(v["_deck_data"]).get("mainBoard", []):
                all_uuids.add(entry["uuid"])

    uuid_to_name: dict = {}
    if all_uuids:
        ph = ",".join("?" * len(all_uuids))
        uuid_to_name = {
            r["uuid"]: r["name"]
            for r in conn.execute(
                f"""SELECT m.uuid, c.name
                    FROM mtgjson_uuid_map m
                    JOIN printings p ON p.set_code = m.set_code
                                    AND p.collector_number = m.collector_number
                    JOIN cards c ON c.oracle_id = p.oracle_id
                    WHERE m.uuid IN ({ph})""",
                list(all_uuids),
            ).fetchall()
        }

    for g in multi_groups:
        # Build aggregated (name → count) for each variation's mainboard.
        var_cards: list[dict] = []
        for v in g["variations"]:
            counts: dict = {}
            for entry in json.loads(v["_deck_data"]).get("mainBoard", []):
                name = uuid_to_name.get(entry["uuid"])
                if name:
                    counts[name] = counts.get(name, 0) + entry.get("count", 1)
            var_cards.append(counts)

        # Common = (name, count) pairs identical across ALL variations.
        common: frozenset = frozenset(var_cards[0].items())
        for vc in var_cards[1:]:
            common &= frozenset(vc.items())

        for i, v in enumerate(g["variations"]):
            my_items = frozenset(var_cards[i].items())
            distinct_pairs = my_items - common
            labels: list = []
            for name, count in sorted(distinct_pairs):
                # Show count only when the card appears in every sibling —
                # then quantity is the sole distinction ("6× Island" vs "7× Island").
                # When absent from some sibling, presence/absence is the signal.
                if all(name in var_cards[j] for j in range(len(var_cards)) if j != i):
                    labels.append(f"{count}× {name}")
                else:
                    labels.append(name)
            v["distinct"] = labels
            del v["_deck_data"]

    # Strip the temp key from single-variation groups too.
    for g in groups.values():
        if len(g["variations"]) == 1:
            del g["variations"][0]["_deck_data"]

    return [groups[k] for k in order]


def crack_jumpstart(conn: sqlite3.Connection, data: dict) -> dict:
    """Open a Jumpstart booster entry as the theme ``deck_name``: all its cards or none."""
    entry_id = data.get("sealed_collection_id")
    deck_name = data.get("deck_name")
    set_code = (data.get("set_code") or "").lower().strip()
    if not entry_id or not deck_name or not set_code:
        raise SealedRefused("sealed_collection_id, deck_name, and set_code are required")

    sealed_repo = SealedCollectionRepository(conn)
    entry = sealed_repo.get(int(entry_id))
    if not entry:
        raise SealedRefused(f"Sealed collection entry {entry_id} not found", 404)
    if entry.status != "owned":
        raise SealedRefused(f"Sealed entry is not 'owned' (status: {entry.status})")

    row = conn.execute(
        "SELECT name, base_name, variation, deck_data FROM mtgjson_decks "
        "WHERE set_code = ? AND name = ?",
        (set_code, deck_name),
    ).fetchone()
    if not row:
        raise SealedRefused(f"No Jumpstart deck '{deck_name}' in set {set_code}", 404)

    cards = [
        (c["uuid"], c.get("count", 1))
        for c in json.loads(row["deck_data"]).get("mainBoard", [])
    ]
    if not cards:
        raise SealedRefused(f"Deck '{deck_name}' has no mainboard cards")

    placeholders = ",".join("?" * len(cards))
    resolved = {
        r["uuid"]: r for r in conn.execute(
            f"""SELECT m.uuid, p.printing_id, p.finishes
                FROM mtgjson_uuid_map m
                JOIN printings p ON p.set_code = m.set_code
                                AND p.collector_number = m.collector_number
                WHERE m.uuid IN ({placeholders})""",
            [card_uuid for card_uuid, _ in cards],
        ).fetchall()
    }
    unresolved = [card_uuid for card_uuid, _ in cards if card_uuid not in resolved]
    if unresolved:
        raise SealedRefused(
            f"Cannot crack: {len(unresolved)} UUID(s) unresolvable — "
            "run 'mtg cache all' to refresh the card catalogue",
            unresolved=unresolved)

    keep_opened = data.get("keep_opened", True)
    batch_repo = BatchRepository(conn)
    batch_id = batch_repo.create(Batch(
        id=None,
        batch_uuid=str(uuid.uuid4()),
        name=f"Cracked: {row['base_name']} ({set_code.upper()})",
        batch_type="jumpstart_crack",
        set_code=set_code,
    ))

    collection_repo = CollectionRepository(conn)
    cards_added = 0
    for card_uuid, count in cards:
        printing_id = resolved[card_uuid]["printing_id"]
        finishes = resolved[card_uuid]["finishes"]
        finishes = json.loads(finishes) if isinstance(finishes, str) else list(finishes or [])
        if not finishes:
            raise SealedRefused(f"Printing {printing_id} has an empty finishes array — data defect")
        finish = "nonfoil" if "nonfoil" in finishes else finishes[0]
        for _ in range(count):
            collection_repo.add(CollectionEntry(
                id=None,
                printing_id=printing_id,
                finish=finish,
                condition=data.get("condition", "Near Mint"),
                source="jumpstart_crack",
                batch_id=batch_id,
            ))
            cards_added += 1

    batch_repo.increment_card_count(batch_id, cards_added)
    batch_repo.complete(batch_id)
    if keep_opened:
        opened_id, removed = sealed_repo.dispose(int(entry_id), "opened", quantity=1), None
    else:
        opened_id, removed = None, _take_off(sealed_repo, entry, 1)
    batch_repo.set_opened_sealed(batch_id, opened_id, [], removed)
    return {
        "batch_id": batch_id,
        "cards_added": cards_added,
        "theme": row["base_name"],
        "variation": row["variation"],
    }


def open_product(conn: sqlite3.Connection, data: dict) -> dict:
    """Add a product's cards and sealed sub-products, and mark the opened entry.

    With ``keep_opened`` false the opened units leave the sealed list instead.
    ``quantity`` units of the named entry are opened (one by default).
    The entry is ``sealed_collection_id``, else the first owned entry of the product.
    With neither, ``track_in_sealed`` records one as opened.
    """
    product = _require_product(conn, data.get("sealed_product_uuid"))
    resolvable = [
        c for c in SealedProductCardRepository(conn).get_cards_for_product(product.uuid)
        if c["printing_id"]
    ]
    if not resolvable:
        raise SealedRefused("No resolvable cards in this product")

    # Checked before anything is written: a wrong id would leave the cards added
    # with no entry marked, or another product's entry marked opened.
    sealed_repo = SealedCollectionRepository(conn)
    entry_id = data.get("sealed_collection_id")
    quantity = int(data.get("quantity", 1))
    entry = _require_owned_entry(conn, int(entry_id), product) if entry_id else None
    if quantity != 1 and not (entry and 1 <= quantity <= entry.quantity):
        raise SealedRefused("quantity must be between 1 and what the named entry holds")

    condition = data.get("condition", "Near Mint")
    deck_id = data.get("deck_id")

    batch_repo = BatchRepository(conn)
    batch_id = batch_repo.create(Batch(
        id=None,
        batch_uuid=str(uuid.uuid4()),
        name=f"Opened: {product.name}",
        batch_type="sealed_open",
        product_type=product.category,
        set_code=product.set_code,
    ))

    collection_repo = CollectionRepository(conn)
    errors = []
    collection_ids = []
    for card in resolvable:
        finish = "foil" if card["is_foil"] else "nonfoil"
        for _ in range(card["quantity"] * quantity):
            try:
                collection_ids.append(collection_repo.add(CollectionEntry(
                    id=None,
                    printing_id=card["printing_id"],
                    finish=finish,
                    condition=condition,
                    source="sealed_open",
                    batch_id=batch_id,
                )))
            except Exception as e:
                errors.append(f"Error adding {card.get('name', '?')}: {e}")

    if collection_ids:
        batch_repo.increment_card_count(batch_id, len(collection_ids))
    if deck_id and collection_ids:
        DeckRepository(conn).add_cards(int(deck_id), collection_ids, zone="mainboard")
    batch_repo.complete(batch_id)

    products = SealedProductRepository(conn)
    added_ids = []
    for sealed_ref in _contents_of(product).get("sealed", []):
        sub_uuid = sealed_ref.get("uuid")
        if not sub_uuid or not products.get(sub_uuid):
            continue
        for _ in range(sealed_ref.get("count", 1) * quantity):
            added_ids.append(sealed_repo.add(SealedCollectionEntry(
                id=None,
                sealed_product_uuid=sub_uuid,
                quantity=1,
                source="sealed_open",
                notes=f"From opening: {product.name}",
            )))

    opened_id, removed = _mark_opened(sealed_repo, product, condition, data, quantity)
    batch_repo.set_opened_sealed(batch_id, opened_id, added_ids, removed)
    return {
        "batch_id": batch_id,
        "cards_added": len(collection_ids),
        "sealed_added": len(added_ids),
        "errors": errors,
    }


def _take_off(
    repo: SealedCollectionRepository, entry: SealedCollectionEntry, quantity: int,
) -> SealedCollectionEntry:
    """Remove units from an entry, and the entry once it holds none; returns those units."""
    removed = replace(entry, id=None, quantity=quantity)
    if quantity < entry.quantity:
        entry.quantity -= quantity
        repo.update(entry)
    else:
        repo.delete(entry.id)
    return removed


def _mark_opened(
    repo: SealedCollectionRepository, product: SealedProduct, condition: str, data: dict,
    quantity: int,
) -> tuple[int | None, SealedCollectionEntry | None]:
    """Mark the opened entry; returns its id if one is kept, and the units taken off if not."""
    entry_id = data.get("sealed_collection_id")
    if entry_id:
        existing = repo.get(int(entry_id))
    else:
        owned = [e for e in repo.list_all(status="owned")
                 if e["sealed_product_uuid"] == product.uuid]
        existing = repo.get(owned[0]["id"]) if owned else None

    if existing:
        if data.get("keep_opened", True):
            # The opened units split off when the entry holds more.
            return repo.dispose(existing.id, "opened", quantity=quantity), None
        return None, _take_off(repo, existing, quantity)
    if data.get("track_in_sealed"):
        return repo.add(SealedCollectionEntry(
            id=None,
            sealed_product_uuid=product.uuid,
            quantity=1,
            condition=condition,
            purchase_price=data.get("purchase_price"),
            purchase_date=data.get("purchase_date"),
            source="sealed_open",
            status="opened",
        )), None
    return None, None
