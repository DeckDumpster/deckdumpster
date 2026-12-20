"""What the import and batch tools on /mcp do (sp-1scwns).

Each step takes the tenant's connection and the tool's arguments, and calls what the
``/api`` route behind the same page calls (``services/ingest.py``). A refusal is an
``IngestError``; ``mcp_tools.ingest`` holds the tools' names, schemas and transaction.
"""

import time
import uuid
from urllib.parse import quote

from mtg_collector.db.models import (
    BatchRepository,
    CollectionRepository,
)
from mtg_collector.importers import IMPORTERS
from mtg_collector.services import ingest
from mtg_collector.services.ingest import IngestError
from mtg_collector.utils import now_iso

CSV_FORMATS = ("auto", *IMPORTERS)
ORDER_FORMATS = ("auto", "tcg_html", "tcg_text", "ck_html", "ck_text")


def _correct_lines(conn, lines: list[dict], corrections: list[dict], name_key: str) -> None:
    """Apply each {index, printing_id}: another printing for the line, or none."""
    for correction in corrections:
        index, printing_id = int(correction["index"]), correction["printing_id"]
        if not 0 <= index < len(lines):
            raise IngestError(f"no line {index}; the list has {len(lines)}")
        line = lines[index]
        if printing_id is None:
            line.update(printing_id=None, resolved=False, error=ingest.SKIPPED_LINE)
            continue
        fields = ingest.printing_fields(conn, printing_id)
        fields[name_key] = fields.pop("name")
        line.update(fields, resolved=True, error=None)


def _commit_target(args: dict) -> dict:
    """The page's assignment and batch fields, from the tool's arguments."""
    targets = [kind for kind in ("deck", "binder", "box", "cube") if f"{kind}_id" in args]
    if len(targets) > 1:
        raise IngestError("give one of deck_id, binder_id, box_id or cube_id, not both")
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


#: Parsed orders a dry run kept for its commit: (tenant, preview_id) -> (expires, orders).
_PREVIEWS: dict[tuple, tuple[float, list[dict]]] = {}
PREVIEW_SECONDS = 3600


def _keep_preview(tenant_id, orders: list[dict]) -> str:
    now = time.monotonic()
    for key in [k for k, (expires, _) in _PREVIEWS.items() if expires <= now]:
        del _PREVIEWS[key]
    preview_id = uuid.uuid4().hex
    _PREVIEWS[tenant_id, preview_id] = (now + PREVIEW_SECONDS, orders)
    return preview_id


def _order_input(tenant_id, args: dict) -> list[dict]:
    """The parsed orders a call is about: its preview, its ``orders`` or its ``text``."""
    given = [k for k in ("preview_id", "orders", "text") if k in args]
    if len(given) != 1:
        raise IngestError("give one of text, orders or preview_id")
    if given[0] == "preview_id":
        kept = _PREVIEWS.get((tenant_id, args["preview_id"]))
        if kept is None or kept[0] <= time.monotonic():
            raise IngestError(
                f"no such dry run: preview_id {args['preview_id']!r} is unknown or expired; "
                "send the orders again")
        if not args.get("commit"):
            raise IngestError("preview_id is for committing: give commit: true")
        return kept[1]
    if given[0] == "orders":
        return ingest.structured_orders(args["orders"])
    try:
        return ingest.parse_orders({"text": args["text"], "format": args.get("format", "auto")})
    except ValueError as e:
        raise IngestError(f"Failed to parse order: {e}") from None


def import_order(conn, tenant_id, args: dict) -> dict:
    orders = _order_input(tenant_id, args)
    if not any(order["items"] for order in orders):
        raise IngestError("no order found in the input")
    skipped_orders = {int(i) for i in args.get("skip_orders", [])}
    corrections = args.get("corrections", [])
    for index in sorted(skipped_orders | {int(c["order"]) for c in corrections}):
        if not 0 <= index < len(orders):
            raise IngestError(f"no order {index}; the input has {len(orders)}")

    # The last correction of a line is the one that stands.
    last = {(int(c["order"]), int(c["index"])): c["printing_id"] for c in corrections}
    left_out = {line for line, printing_id in last.items() if printing_id is None}

    resolved = ingest.resolve_order_data(conn, orders, corrections)
    shown = [
        {**order, "order": o,
         "items": [{**item, "index": i} for i, item in enumerate(order["items"])]}
        for o, order in enumerate(resolved)
    ]
    result = {"orders": shown}
    if not args.get("commit"):
        result["preview_id"] = _keep_preview(tenant_id, orders)
    else:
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
