"""What the import and batch tools on /mcp do (sp-1scwns).

Each step takes the tenant's connection and the tool's arguments, and calls what the
``/api`` route behind the same page calls (``services/ingest.py``). A refusal is an
``IngestError``; ``mcp_tools.ingest`` holds the tools' names, schemas and transaction.
"""

from urllib.parse import quote

from mtg_collector.db.models import (
    BatchRepository,
    CollectionRepository,
    PrintingRepository,
    SetRepository,
)
from mtg_collector.importers import IMPORTERS
from mtg_collector.services import ingest
from mtg_collector.services.ingest import IngestError
from mtg_collector.utils import now_iso

CSV_FORMATS = ("auto", *IMPORTERS)
ORDER_FORMATS = ("auto", "tcg_html", "tcg_text", "ck_html", "ck_text")
_SKIPPED = "left out by a correction"


def _printing_fields(conn, printing_id: str) -> dict:
    """What a corrected line shows for the printing the caller chose."""
    from mtg_collector.cli.crack_pack_server import card_detail

    printing = PrintingRepository(conn).get(printing_id)
    if printing is None:
        raise IngestError(f"unknown printing_id {printing_id!r}")
    return {
        "printing_id": printing_id,
        "name": card_detail(conn, printing_id)["name"],
        "set_code": printing.set_code,
        "set_name": SetRepository(conn).get(printing.set_code).set_name,
        "collector_number": printing.collector_number,
        "image_uri": printing.image_uri or "",
    }


def _correct_lines(conn, lines: list[dict], corrections: list[dict], name_key: str) -> None:
    """Apply each {index, printing_id}: another printing for the line, or none."""
    for correction in corrections:
        index, printing_id = int(correction["index"]), correction["printing_id"]
        if not 0 <= index < len(lines):
            raise IngestError(f"no line {index}; the list has {len(lines)}")
        line = lines[index]
        if printing_id is None:
            line.update(printing_id=None, resolved=False, error=_SKIPPED)
            continue
        fields = _printing_fields(conn, printing_id)
        fields[name_key] = fields.pop("name")
        line.update(fields, resolved=True, error=None)


def _commit_target(args: dict) -> dict:
    """The page's assignment and batch fields, from the tool's arguments."""
    targets = [kind for kind in ("deck", "binder", "box") if f"{kind}_id" in args]
    if len(targets) > 1:
        raise IngestError("give one of deck_id, binder_id or box_id, not both")
    data = {k: args[k] for k in ("product_type", "batch_set_code") if k in args}
    for kind in targets:
        data["assign_target"] = f"{kind}:{int(args[f'{kind}_id'])}"
    if "deck_zone" in args:
        data["assign_zone"] = args["deck_zone"]
    return data


def _resolved_cards(lines: list[dict]) -> list[dict]:
    cards = [line for line in lines if line["resolved"]]
    if not cards:
        raise IngestError("nothing to commit: no line resolved")
    return cards


def import_list(conn, args: dict) -> dict:
    parsed = ingest.parse_csv(args["text"], args.get("format", "auto"))
    lines = ingest.resolve_csv(conn, parsed)["resolved"]
    _correct_lines(conn, lines, args.get("corrections", []), "name")
    result = {"format": parsed["format"], "lines": lines}
    if args.get("commit"):
        result["committed"] = ingest.commit_csv(conn, {
            **_commit_target(args),
            "format": parsed["format"],
            "cards": _resolved_cards(lines),
            "batch_name": args.get("batch_name") or f"CSV import {now_iso()[:10]}",
        })
    return result


def import_ids(conn, args: dict) -> dict:
    found = ingest.resolve_ids(conn, {"entries": args["lines"]})
    lines = sorted(
        [{**line, "resolved": True, "error": None} for line in found["resolved"]]
        + [{**line, "resolved": False, "printing_id": None} for line in found["failed"]],
        key=lambda line: line["index"])
    _correct_lines(conn, lines, args.get("corrections", []), "card_name")
    result = {"lines": lines}
    if args.get("commit"):
        result["committed"] = ingest.commit_ids(conn, {
            **_commit_target(args),
            "cards": _resolved_cards(lines),
            "condition": args.get("condition", "Near Mint"),
            "batch_name": args.get("batch_name") or f"Manual ID import {now_iso()[:10]}",
        })
    return result


def import_order(conn, args: dict) -> dict:
    try:
        orders = ingest.parse_orders({"text": args["text"], "format": args.get("format", "auto")})
    except ValueError as e:
        raise IngestError(f"Failed to parse order: {e}") from None
    if not any(order["items"] for order in orders):
        raise IngestError("no order found in the text")
    skipped_orders = {int(i) for i in args.get("skip_orders", [])}
    corrections = args.get("corrections", [])
    for index in sorted(skipped_orders | {int(c["order"]) for c in corrections}):
        if not 0 <= index < len(orders):
            raise IngestError(f"no order {index}; the text has {len(orders)}")

    left_out = set()

    def correct(resolved):
        for correction in corrections:
            o, i = int(correction["order"]), int(correction["index"])
            items = resolved[o].items
            if not 0 <= i < len(items):
                raise IngestError(f"no line {i} in order {o}; it has {len(items)}")
            item = items[i]
            if correction["printing_id"] is None:
                left_out.add((o, i))
                item.printing_id, item.error = None, _SKIPPED
                continue
            fields = _printing_fields(conn, correction["printing_id"])
            left_out.discard((o, i))
            item.printing_id, item.error = fields["printing_id"], None
            item.card_name, item.image_uri = fields["name"], fields["image_uri"]
            item.set_code = fields["set_code"]
            item.collector_number = fields["collector_number"]

    resolved = ingest.resolve_order_data(conn, orders, correct)
    shown = [
        {**order, "order": o,
         "items": [{**item, "index": i} for i, item in enumerate(order["items"])]}
        for o, order in enumerate(resolved)
    ]
    result = {"orders": shown}
    if args.get("commit"):
        wanted = []
        for o, order in enumerate(resolved):
            items = [item for i, item in enumerate(order["items"]) if (o, i) not in left_out]
            # An order whose every line is left out is left out with them.
            if o not in skipped_orders and (items or not order["items"]):
                wanted.append({**order, "items": items})
        if not wanted:
            raise IngestError("nothing to commit: every order is left out")
        result["committed"] = ingest.commit_order_data(conn, {
            **_commit_target(args), "orders": wanted,
            "status": args.get("status", "ordered")})
    return result


def _batch_document(conn, tenant_id, batch_id: int) -> dict:
    """The batch, the photos it was read from, and its cards, each with where it is."""
    repo = BatchRepository(conn)
    batch = ingest.require_batch(repo, batch_id)
    copies = CollectionRepository(conn)
    where = {}
    cards = repo.get_cards(batch_id)
    for printing_id in dict.fromkeys(card["printing_id"] for card in cards):
        where.update({c["copy_id"]: c for c in copies.copies_of(printing_id)})
    return {
        "batch": batch,
        "photos": [
            {"filename": name, "image_url": f"/api/source-image/{quote(name)}"}
            for name in ingest.batch_photos(conn, tenant_id, batch_id)
        ],
        "cards": [
            {**where[card["id"]],
             **{k: card[k] for k in
                ("printing_id", "name", "set_code", "collector_number", "rarity",
                 "type_line", "mana_cost", "image_uri", "ck_price", "tcg_price", "ck_url")}}
            for card in cards
        ],
    }


def list_batches(conn, args: dict) -> dict:
    return {"batches": BatchRepository(conn).list_all(batch_type=args.get("type"))}


def get_batch(conn, tenant_id, args: dict) -> dict:
    return _batch_document(conn, tenant_id, int(args["id"]))


def update_batch(conn, tenant_id, args: dict) -> dict:
    """args is the id and the keys to write, None meaning cleared."""
    batch_id = int(args["id"])
    data = {k: v for k, v in args.items() if k != "id"}
    if "name" in data and not (data["name"] or "").strip():
        raise IngestError("name is required")
    ingest.update_batch(conn, batch_id, data)
    return _batch_document(conn, tenant_id, batch_id)


def assign_batch_to_deck(conn, tenant_id, args: dict) -> dict:
    batch_id = int(args["id"])
    assigned = ingest.assign_batch_to_deck(
        conn, batch_id, int(args["deck_id"]), args.get("zone", "mainboard"))
    return {"assigned": assigned, **_batch_document(conn, tenant_id, batch_id)}


def delete_batch(conn, args: dict) -> dict:
    batch_id = int(args["id"])
    result = ingest.delete_batch(conn, batch_id)
    return {"deleted": batch_id, "deleted_cards": result["deleted_cards"]}
