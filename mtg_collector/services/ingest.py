"""The steps of the CSV, order and set-and-number imports, and of managing their batches.

Each is one function that both the ``/api`` route and the ``/mcp`` tool call, so a
line resolves the same way on both. A step takes the connection and the payload the
page sends, and answers what the page is served. ``IngestError`` is its refusal.
"""

import json
import os
import re
import tempfile
import uuid
from dataclasses import asdict

from mtg_collector.cli.ingest_ids import RARITY_MAP, lookup_card
from mtg_collector.db.models import (
    DECK_ZONES,
    Batch,
    BatchRepository,
    BinderRepository,
    BoxRepository,
    CardRepository,
    CollectionEntry,
    CollectionRepository,
    CubeRepository,
    DeckRepository,
    Order,
    OrderRepository,
    PrintingRepository,
    SealedCollectionEntry,
    SealedCollectionRepository,
    SealedProductRepository,
    SetRepository,
)
from mtg_collector.db.order_fields import iso_date, shipping_status, tracking_url
from mtg_collector.importers import detect_format, get_importer
from mtg_collector.importers.decklist import parse_line
from mtg_collector.services.order_parser import ParsedOrder, ParsedOrderItem, parse_order
from mtg_collector.services.order_resolver import (
    ResolvedItem,
    ResolvedOrder,
    commit_orders,
    compare_to_stored,
    resolve_orders,
)
from mtg_collector.tenancy import images as image_store
from mtg_collector.utils import normalize_condition, normalize_finish

_ORDER_FIELDS = (
    "order_number", "source", "seller_name", "order_date", "subtotal", "shipping", "tax",
    "total", "shipping_status", "estimated_delivery", "tracking_number", "tracking_url",
)
_ITEM_FIELDS = (
    "card_name", "set_hint", "condition", "foil", "quantity", "price", "treatment",
    "rarity_hint", "collector_number",
)


class IngestError(Exception):
    """A step refused: the message and the HTTP status it answers with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _create_batch(conn, data: dict, batch_type: str) -> int | None:
    """The batch a commit files its copies under, when the caller names one."""
    name = data.get("batch_name")
    if not name:
        return None
    return BatchRepository(conn).create(Batch(
        id=None,
        batch_uuid=str(uuid.uuid4()),
        name=name,
        batch_type=batch_type,
        product_type=data.get("product_type"),
        set_code=data.get("batch_set_code"),
    ))


def _complete_batch(conn, batch_id: int | None, collection_ids: list[int]) -> None:
    if batch_id and collection_ids:
        repo = BatchRepository(conn)
        repo.increment_card_count(batch_id, len(collection_ids))
        repo.complete(batch_id)


#: The containers ``assign_target`` can name, as ``<kind>:<id>``.
_TARGET_REPOSITORIES = {
    "deck": DeckRepository, "binder": BinderRepository, "box": BoxRepository,
    "cube": CubeRepository,
}


def assign_destination(conn, data: dict) -> tuple[str, int, str] | None:
    """Where ``assign_target`` and ``assign_zone`` put new copies: (kind, id, zone).

    A step calls this before it writes anything, so a refusal adds nothing.
    """
    target, zone = data.get("assign_target"), data.get("assign_zone")
    destination = None
    if target:
        match = re.fullmatch(f"({'|'.join(_TARGET_REPOSITORIES)}):([0-9]{{1,18}})", str(target))
        if not match:
            raise IngestError(f"unknown assign_target {target!r}")
        kind, ident = match[1], int(match[2])
        if _TARGET_REPOSITORIES[kind](conn).get(ident) is None:
            raise IngestError(f"{kind} not found", 404)
        destination = kind, ident, zone or "mainboard"
    if zone:
        if zone not in DECK_ZONES:
            raise IngestError(f"zone must be one of {', '.join(DECK_ZONES)}")
        if destination is None or destination[0] != "deck":
            raise IngestError("a zone needs a deck")
    return destination


def assign_copies(conn, destination: tuple[str, int, str] | None,
                  collection_ids: list[int]) -> None:
    """Put newly added copies where ``assign_destination`` said."""
    if not destination or not collection_ids:
        return
    kind, ident, zone = destination
    repo = _TARGET_REPOSITORIES[kind](conn)
    if kind == "deck":
        repo.add_cards(ident, collection_ids, zone=zone)
    elif kind == "cube":
        try:
            repo.hold_copies(ident, collection_ids)
        except ValueError as e:
            raise IngestError(str(e)) from None
    else:
        repo.add_cards(ident, collection_ids)
    conn.commit()


# --- CSV ----------------------------------------------------------------------

def parse_csv(text: str, fmt: str) -> dict:
    """CSV or deck-list text as rows, each with the fields a card is looked up by."""
    text = text.strip()
    if not text:
        raise IngestError("No CSV text provided")

    # Write to temp file for existing importer to parse
    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".csv", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(text)
        tmp_path = tmp.name

    try:
        if fmt == "auto":
            try:
                fmt = detect_format(tmp_path)
            except ValueError as e:
                raise IngestError(str(e)) from None

        importer = get_importer(fmt)
        parsed_rows = []
        for row in importer.parse_file(tmp_path):
            name, set_code, cn, qty = importer.row_to_lookup(row)
            parsed_rows.append({
                "name": name,
                "set_code": set_code,
                "collector_number": cn,
                "quantity": qty,
                "raw": row,
            })
    except IngestError:
        raise
    except Exception as e:
        raise IngestError(f"Failed to parse CSV: {e}") from None
    finally:
        os.unlink(tmp_path)

    return {"format": fmt, "rows": parsed_rows, "total_rows": len(parsed_rows)}


def resolve_csv(conn, data: dict) -> dict:
    """Match each parsed row to a printing in the local database."""
    fmt = data.get("format")
    rows = data.get("rows", [])
    if not fmt or not rows:
        raise IngestError("Missing format or rows")

    importer = get_importer(fmt)
    card_repo = CardRepository(conn)
    set_repo = SetRepository(conn)
    printing_repo = PrintingRepository(conn)

    resolved = []
    for idx, row in enumerate(rows):
        name = row.get("name")
        set_code = row.get("set_code")
        cn = row.get("collector_number")
        qty = row.get("quantity", 1)

        printing_id = importer._resolve_card(card_repo, printing_repo, name, set_code, cn)
        if printing_id:
            printing = printing_repo.get(printing_id)
            card = card_repo.get(printing.oracle_id) if printing else None
            s = set_repo.get(printing.set_code) if printing else None
            resolved.append({
                "index": idx,
                "name": card.name if card else name,
                "set_code": printing.set_code if printing else set_code,
                "set_name": s.set_name if s else "",
                "collector_number": printing.collector_number if printing else cn,
                "quantity": qty,
                "printing_id": printing_id,
                "image_uri": printing.image_uri or "" if printing else "",
                "layout": printing.layout if printing else None,
                "resolved": True,
                "error": None,
                "raw": row.get("raw", {}),
            })
        else:
            resolved.append({
                "index": idx,
                "name": name,
                "set_code": set_code,
                "collector_number": cn,
                "quantity": qty,
                "printing_id": None,
                "image_uri": "",
                "resolved": False,
                "error": f"Could not find: {name} ({set_code or 'any set'})",
                "raw": row.get("raw", {}),
            })

    found = sum(line["resolved"] for line in resolved)
    return {
        "resolved": resolved,
        "summary": {"total": len(resolved), "resolved": found, "failed": len(resolved) - found},
    }


def commit_csv(conn, data: dict) -> dict:
    """Add the resolved rows to the collection, as one batch when it is named."""
    fmt = data.get("format")
    cards = data.get("cards", [])
    if not fmt or not cards:
        raise IngestError("Missing format or cards")

    destination = assign_destination(conn, data)
    importer = get_importer(fmt)
    collection_repo = CollectionRepository(conn)
    batch_id = _create_batch(conn, data, "csv_import")

    errors = []
    collection_ids = []
    for card in cards:
        printing_id = card.get("printing_id")
        if not printing_id:
            continue
        try:
            entry = importer.row_to_entry(card.get("raw", {}), printing_id)
            entry.batch_id = batch_id
            for _ in range(card.get("quantity", 1)):
                collection_ids.append(collection_repo.add(entry))
        except Exception as e:
            errors.append(f"Error adding {card.get('name', '?')}: {e}")

    _complete_batch(conn, batch_id, collection_ids)
    conn.commit()
    assign_copies(conn, destination, collection_ids)
    added = len(collection_ids)
    return {"cards_added": added, "cards_skipped": len(cards) - added, "errors": errors,
            "batch_id": batch_id}


# --- corrections --------------------------------------------------------------

#: A line's reason once a correction has left it out.
SKIPPED_LINE = "left out by a correction"


def printing_fields(conn, printing_id: str) -> dict:
    """What a corrected line shows for the printing the caller chose."""
    printing = PrintingRepository(conn).get(printing_id)
    if printing is None:
        raise IngestError(f"unknown printing_id {printing_id!r}")
    return {
        "printing_id": printing_id,
        "name": printing.flavor_name or CardRepository(conn).get(printing.oracle_id).name,
        "set_code": printing.set_code,
        "set_name": SetRepository(conn).get(printing.set_code).set_name,
        "collector_number": printing.collector_number,
        "image_uri": printing.image_uri or "",
        "layout": printing.layout,
    }


def _correct_order_lines(conn, resolved: list[ResolvedOrder], corrections: list[dict]) -> None:
    """Apply each {order, index, printing_id}: another printing for the line, or none."""
    for correction in corrections:
        o, i = int(correction["order"]), int(correction["index"])
        if not 0 <= o < len(resolved):
            raise IngestError(f"no order {o}; the text has {len(resolved)}")
        items = resolved[o].items
        if not 0 <= i < len(items):
            raise IngestError(f"no line {i} in order {o}; it has {len(items)}")
        item = items[i]
        if correction["printing_id"] is None:
            item.printing_id, item.error = None, SKIPPED_LINE
            continue
        fields = printing_fields(conn, correction["printing_id"])
        item.printing_id, item.error = fields["printing_id"], None
        item.card_name, item.image_uri = fields["name"], fields["image_uri"]
        item.layout = fields["layout"]
        item.set_code = fields["set_code"]
        item.collector_number = fields["collector_number"]


# --- orders -------------------------------------------------------------------

def parse_orders(data: dict) -> list[dict]:
    """A seller's order text as one dict per order, each with its items."""
    fmt = data.get("format")
    if fmt == "auto":
        fmt = None
    orders = []
    for order in parse_order(data.get("text", ""), fmt):
        orders.append({
            **{k: getattr(order, k) for k in _ORDER_FIELDS},
            "items": [{k: asdict(item)[k] for k in _ITEM_FIELDS} for item in order.items],
        })
    return orders


def structured_orders(orders: list[dict]) -> list[dict]:
    """Orders given as data (``import_order``'s ``orders``) in the shape ``parse_orders``
    returns, so they resolve and commit as page text does."""
    result = []
    for order in orders:
        try:
            fields = {
                **{k: order.get(k) for k in _ORDER_FIELDS},
                "source": order.get("source", "tcgplayer"),
                "order_date": iso_date(order.get("order_date")),
                "estimated_delivery": iso_date(order.get("estimated_delivery")),
                "shipping_status": shipping_status(order.get("shipping_status")),
            }
        except ValueError as e:
            raise IngestError(f"order {order.get('order_number')}: {e}") from None
        fields["tracking_url"] = fields["tracking_url"] or tracking_url(
            fields["source"], fields["tracking_number"])
        items = []
        for item in order.get("items", []):
            finish = normalize_finish(item.get("finish") or "")
            items.append({
                "card_name": item["name"], "set_hint": item.get("set"),
                "condition": normalize_condition(item.get("condition") or "Near Mint"),
                "foil": finish != "nonfoil", "quantity": item.get("qty", 1),
                "price": item.get("price"), "treatment": None,
                "rarity_hint": None, "collector_number": None,
            })
        result.append({**fields, "items": items})
    return result


def _parsed_order(data: dict) -> ParsedOrder:
    return ParsedOrder(**{
        **{k: data.get(k) for k in _ORDER_FIELDS},
        "source": data.get("source", "tcgplayer"),
    })


def _parsed_item(data: dict, card_name: str) -> ParsedOrderItem:
    return ParsedOrderItem(
        card_name=card_name,
        set_hint=data.get("set_hint"),
        condition=data.get("condition", "Near Mint"),
        foil=data.get("foil", False),
        quantity=data.get("quantity", 1),
        price=data.get("price"),
        treatment=data.get("treatment"),
        rarity_hint=data.get("rarity_hint"),
        collector_number=data.get("collector_number"),
    )


def resolve_order_data(conn, orders: list[dict], corrections: list[dict] = ()) -> list[dict]:
    """Match parsed orders to printings, and say which are already stored.

    ``corrections`` change lines before the orders are compared.
    """
    parsed = []
    for data in orders:
        order = _parsed_order(data)
        order.items = [_parsed_item(i, i["card_name"]) for i in data.get("items", [])]
        parsed.append(order)

    resolved = resolve_orders(
        parsed, CardRepository(conn), SetRepository(conn), PrintingRepository(conn))
    _correct_order_lines(conn, resolved, corrections)

    order_repo = OrderRepository(conn)
    result = []
    for ro in resolved:
        comparison = compare_to_stored(ro, order_repo, conn)
        result.append({
            **{k: getattr(ro.parsed, k) for k in _ORDER_FIELDS},
            "import_state": comparison["import_state"],
            "differences": comparison["differences"],
            "items": [
                {
                    "card_name": item.card_name or item.parsed.card_name,
                    "parsed_name": item.parsed.card_name,
                    "set_hint": item.parsed.set_hint,
                    "set_code": item.set_code,
                    "collector_number": item.collector_number,
                    "printing_id": item.printing_id,
                    "image_uri": item.image_uri,
                    "layout": item.layout,
                    "condition": item.parsed.condition,
                    "foil": item.parsed.foil,
                    "quantity": item.parsed.quantity,
                    "price": item.parsed.price,
                    "treatment": item.parsed.treatment,
                    "rarity_hint": item.parsed.rarity_hint,
                    "error": item.error,
                    "resolved": item.printing_id is not None,
                }
                for item in ro.items
            ],
        })
    return result


def commit_order_data(conn, data: dict) -> dict:
    """Store resolved orders and their copies, and assign the copies if asked."""
    destination = assign_destination(conn, data)
    resolved = []
    for od in data.get("orders", []):
        order = ResolvedOrder(parsed=_parsed_order(od))
        order.items = [
            ResolvedItem(
                parsed=_parsed_item(i, i.get("parsed_name", i["card_name"])),
                printing_id=i.get("printing_id"),
                card_name=i.get("card_name"),
                set_code=i.get("set_code"),
                collector_number=i.get("collector_number"),
                image_uri=i.get("image_uri"),
                error=i.get("error"),
            )
            for i in od.get("items", [])
        ]
        resolved.append(order)

    summary = commit_orders(
        resolved, OrderRepository(conn), CollectionRepository(conn), conn,
        status=data.get("status", "ordered"), source=data.get("source", "order_import"),
        batch_repo=BatchRepository(conn),
    )
    assign_copies(conn, destination, summary["collection_ids"])
    return summary


#: A price at the end of a hand-typed order line: "2.13" or "$2.13".
_LINE_PRICE = re.compile(r"\s\$?(\d+\.\d+)\s*$")


def create_hand_order(conn, data: dict) -> dict:
    """Record an order typed by hand: its fields, and ``lines`` of cards, one a line,
    as ``1 Laboratory Maniac (ISD) 61 *F* 2.13`` (the deck list line, then an optional
    price each). Every copy is ``ordered``. A line without *F* is nonfoil, or the
    printing's only finish. One bad line refuses the whole order.
    """
    from mtg_collector.routes.collection import offered_finish

    fields = {k: data.get(k) for k in OrderRepository.EDITABLE_FIELDS}
    if not fields["seller_name"]:
        raise IngestError("Seller is required")
    repo = OrderRepository(conn)
    order = Order(id=None, **fields)
    if repo.find(order.order_number, order.seller_name) is not None:
        raise IngestError(
            f"Order number {order.order_number} from this seller is already recorded", 409)

    lines = [(n, line.strip()) for n, line in enumerate((data.get("lines") or "").splitlines(), 1)
             if line.strip()]
    if not lines:
        raise IngestError("Add at least one card line")
    try:
        order_id = repo.create(order)
    except ValueError as e:
        raise IngestError(str(e)) from None
    printings = PrintingRepository(conn)
    cards = CardRepository(conn)
    for number, line in lines:
        price = _LINE_PRICE.search(line)
        if price:
            line = line[:price.start()]
        try:
            row = parse_line(line, number)
            printing = printings.get_by_set_cn(row["Edition"].lower(), row["Collector Number"])
            if printing is None:
                raise ValueError(f"Line {number}: no card {row['Edition'].upper()} "
                                 f"{row['Collector Number']} in the local database")
            name = cards.get(printing.oracle_id).name
            if row["Name"].casefold() not in (name.casefold(), name.split(" // ")[0].casefold()):
                raise ValueError(f"Line {number}: {row['Edition'].upper()} "
                                 f"{row['Collector Number']} is {name}, not {row['Name']}")
            finish = row["Foil"] or ("nonfoil" if "nonfoil" in printing.finishes else None)
            finish = offered_finish(conn, printing.printing_id, finish)
        except ValueError as e:
            raise IngestError(str(e)) from None
        for _ in range(int(row["Count"])):
            repo.add_card(order_id, printing.printing_id, finish, "Near Mint",
                          float(price[1]) if price else None)
    conn.commit()
    return {"id": order_id}


# --- set and collector number -------------------------------------------------

def resolve_ids(conn, data: dict) -> dict:
    """Match typed set and collector numbers to printings.

    A rarity letter picks the promo or token set; a line without one is looked up
    in the set as typed.
    """
    entries = data.get("entries", [])
    if not entries:
        raise IngestError("No entries provided")

    set_repo = SetRepository(conn)
    printing_repo = PrintingRepository(conn)

    set_map = {}
    set_errors = []
    for e in entries:
        raw = e.get("set_code", "").strip()
        if raw.lower() not in set_map:
            normalized = set_repo.normalize_code(raw)
            if not normalized:
                set_errors.append({"set_code": raw, "error": f"Unknown set code '{raw}'"})
            set_map[raw.lower()] = normalized

    resolved = []
    failed = []
    for idx, e in enumerate(entries):
        rarity_code = e.get("rarity", "").upper()
        if rarity_code and rarity_code not in RARITY_MAP:
            failed.append({"index": idx, **e, "error": f"Invalid rarity code '{rarity_code}'"})
            continue

        raw_set = e.get("set_code", "").strip()
        set_code = set_map.get(raw_set.lower())
        if not set_code:
            failed.append({"index": idx, **e, "error": f"Unknown set code '{raw_set}'"})
            continue

        cn_raw = e.get("collector_number", "").strip()
        cn_stripped = cn_raw.lstrip("0") or "0"
        rarity = RARITY_MAP.get(rarity_code)

        card_data = lookup_card(set_code, cn_raw, cn_stripped, rarity, printing_repo)
        if not card_data:
            failed.append({"index": idx, "rarity_code": rarity_code, "collector_number": cn_raw,
                           "set_code": raw_set, "foil": e.get("foil", False),
                           "error": "Card not found (run `mtg cache all` to populate)"})
            continue

        actual_rarity = card_data.get("rarity", "")
        image_uris = card_data.get("image_uris") or {}
        if not image_uris and card_data.get("card_faces"):
            image_uris = card_data["card_faces"][0].get("image_uris", {})

        resolved.append({
            "index": idx,
            "rarity_code": rarity_code,
            "rarity": rarity,
            "collector_number": card_data.get("collector_number", cn_raw),
            "set_code": set_code,
            "set_name": card_data.get("set_name", ""),
            "foil": e.get("foil", False),
            "printing_id": card_data["id"],
            "card_name": card_data.get("name", "Unknown"),
            "layout": card_data.get("layout"),
            "image_uri": image_uris.get("normal", image_uris.get("small", "")),
            "actual_rarity": actual_rarity,
            "rarity_mismatch": rarity not in (None, "promo", "token") and actual_rarity != rarity,
        })

    return {"resolved": resolved, "failed": failed, "set_errors": set_errors}


def commit_ids(conn, data: dict) -> dict:
    """Add the resolved cards to the collection, as one batch when it is named."""
    cards = data.get("cards", [])
    condition = normalize_condition(data.get("condition", "Near Mint"))
    source = data.get("source", "manual_id")

    destination = assign_destination(conn, data)
    collection_repo = CollectionRepository(conn)
    printing_repo = PrintingRepository(conn)
    batch_id = _create_batch(conn, data, "manual_id")

    collection_ids = []
    for card in cards:
        printing_id = card.get("printing_id")
        if not printing_id or not printing_repo.get(printing_id):
            continue
        finish = normalize_finish("foil" if card.get("foil") else "nonfoil")
        collection_ids.append(collection_repo.add(CollectionEntry(
            id=None, printing_id=printing_id, finish=finish, condition=condition,
            source=source, batch_id=batch_id)))

    _complete_batch(conn, batch_id, collection_ids)
    conn.commit()
    assign_copies(conn, destination, collection_ids)
    added = len(collection_ids)
    return {"added": added, "failed": len(cards) - added, "batch_id": batch_id}


# --- batches ------------------------------------------------------------------

def require_batch(repo: BatchRepository, batch_id: int) -> dict:
    batch = repo.get(batch_id)
    if not batch:
        raise IngestError("Batch not found", 404)
    return batch


def batch_photos(conn, tenant_id, batch_id: int) -> list[str]:
    """The names of the stored photos the batch's cards were read from."""
    # A legacy row still holds a path; only a bare name can have an object.
    return [n for n in BatchRepository(conn).source_images(batch_id)
            if "/" not in n and "\\" not in n
            and image_store.exists(tenant_id, "source", n)]


def update_batch(conn, batch_id: int, data: dict) -> bool:
    """Change a batch's name, product type, set code or notes; an absent key is kept."""
    repo = BatchRepository(conn)
    require_batch(repo, batch_id)
    changes = {k: data[k] for k in ("name", "product_type", "set_code", "notes") if k in data}
    updated = repo.update(batch_id, **changes)
    conn.commit()
    return updated


def assign_batch_to_deck(conn, batch_id: int, deck_id, zone: str) -> int:
    """Put all of a batch's cards on a deck. Returns how many."""
    if not deck_id:
        raise IngestError("deck_id required")
    batch_repo = BatchRepository(conn)
    deck_repo = DeckRepository(conn)
    require_batch(batch_repo, batch_id)
    collection_ids = [c["id"] for c in batch_repo.get_cards(batch_id)]
    if not collection_ids:
        raise IngestError("No cards in batch")
    if deck_repo.get(int(deck_id)) is None:
        raise IngestError("deck not found", 404)
    try:
        deck_repo.add_cards(int(deck_id), collection_ids, zone=zone)
    except ValueError as e:
        raise IngestError(str(e), 409) from None
    batch_repo.set_deck(batch_id, int(deck_id), zone)
    conn.commit()
    return len(collection_ids)


def delete_batch(conn, batch_id: int) -> dict:
    """Undo a batch: delete it and the cards it added, put back what it opened from the
    sealed collection, and delete the order it recorded.

    Refused, changing nothing, once any of its cards or packs has moved.
    """
    repo = BatchRepository(conn)
    batch = require_batch(repo, batch_id)
    try:
        _return_sealed(conn, batch)
        result = repo.reverse_batch(batch_id)
        if batch["batch_type"] == "order" and batch["order_id"] is not None:
            OrderRepository(conn).delete(batch["order_id"])
    except ValueError as e:
        conn.rollback()
        raise IngestError(str(e), 409) from None
    conn.commit()
    return result


def _return_sealed(conn, batch: dict) -> None:
    """Make the sealed entry a batch opened owned again, or list again the units it took
    off, and remove the packs it added.

    Raises ValueError, before anything is written, naming any pack that has since
    been opened or disposed of.
    """
    record = json.loads(batch["opened_sealed"] or "{}")
    sealed_repo = SealedCollectionRepository(conn)
    packs = [p for p in map(sealed_repo.get, record.get("added_ids", [])) if p]
    used = [p for p in packs if p.status != "owned"]
    if used:
        products = SealedProductRepository(conn)
        names = ", ".join(products.get(p.sealed_product_uuid).name for p in used[:10])
        suffix = f" (and {len(used) - 10} more)" if len(used) > 10 else ""
        raise ValueError(
            f"Cannot reverse: {len(used)} pack(s) from it have been opened or "
            f"disposed of — {names}{suffix}")
    for pack in packs:
        sealed_repo.delete(pack.id)
    opened = record.get("entry_id") and sealed_repo.get(record["entry_id"])
    if opened and opened.status == "opened":
        sealed_repo.dispose(opened.id, "owned")
    if record.get("removed"):
        sealed_repo.add(SealedCollectionEntry(**record["removed"]))
