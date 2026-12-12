"""What the Sealed page does, shared by its ``/api/sealed`` routes and the ``/mcp`` tools.

Each function works on the caller's connection and leaves the commit to them.
Disposing and deleting an entry are ``SealedCollectionRepository``'s own methods.
"""

from __future__ import annotations

import json
import sqlite3
import uuid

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


class SealedRefused(ValueError):
    """The answer is no; ``status`` is the HTTP route's code for it."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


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
        products = repo.search_by_name(q, limit=limit)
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


def open_product(conn: sqlite3.Connection, data: dict) -> dict:
    """Add a product's cards and sealed sub-products, and mark the opened entry.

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
    if entry_id:
        named = sealed_repo.get(int(entry_id))
        if not named:
            raise SealedRefused(f"Sealed collection entry {entry_id} not found", 404)
        if named.sealed_product_uuid != product.uuid or named.status != "owned":
            raise SealedRefused(
                f"Sealed collection entry {entry_id} is not an owned entry of this product")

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
        for _ in range(card["quantity"]):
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
    sealed_added = 0
    for sealed_ref in _contents_of(product).get("sealed", []):
        sub_uuid = sealed_ref.get("uuid")
        if not sub_uuid or not products.get(sub_uuid):
            continue
        for _ in range(sealed_ref.get("count", 1)):
            sealed_repo.add(SealedCollectionEntry(
                id=None,
                sealed_product_uuid=sub_uuid,
                quantity=1,
                source="sealed_open",
                notes=f"From opening: {product.name}",
            ))
            sealed_added += 1

    _mark_opened(sealed_repo, product, condition, data)
    return {
        "batch_id": batch_id,
        "cards_added": len(collection_ids),
        "sealed_added": sealed_added,
        "errors": errors,
    }


def _mark_opened(
    repo: SealedCollectionRepository, product: SealedProduct, condition: str, data: dict,
) -> None:
    entry_id = data.get("sealed_collection_id")
    if entry_id:
        existing = repo.get(int(entry_id))
    else:
        owned = [e for e in repo.list_all(status="owned")
                 if e["sealed_product_uuid"] == product.uuid]
        existing = repo.get(owned[0]["id"]) if owned else None

    if existing:
        # One unit is opened: it splits off when the entry holds more.
        repo.dispose(existing.id, "opened", quantity=1)
    elif data.get("track_in_sealed"):
        repo.add(SealedCollectionEntry(
            id=None,
            sealed_product_uuid=product.uuid,
            quantity=1,
            condition=condition,
            purchase_price=data.get("purchase_price"),
            purchase_date=data.get("purchase_date"),
            source="sealed_open",
            status="opened",
        ))
