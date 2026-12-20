"""Import, batch, photo and corner ingest tools."""

from __future__ import annotations

import base64
import binascii
import contextlib
import uuid
from collections.abc import Callable
from pathlib import Path

from mtg_collector.db.models import PrintingRepository
from mtg_collector.mcp_imports import (
    CSV_FORMATS,
    ORDER_FORMATS,
    IngestError,
    assign_batch_to_deck,
    delete_batch,
    get_batch,
    import_ids,
    import_list,
    import_order,
    list_batches,
    update_batch,
)
from mtg_collector.mcp_server import (
    _ID,
    _NULLABLE_STRING,
    _SQLITE_INT_MAX,
    _STRING,
    ZONES,
    Refusal,
    ToolSpec,
    _object,
    _offered_finish,
    _patch,
    _refuse_unknown_keys,
    _Tenant,
)
from mtg_collector.utils import CONDITIONS

_CARD_IDX = {"type": "integer", "minimum": 0, "maximum": _SQLITE_INT_MAX}


@contextlib.contextmanager
def _ingest_transaction(tenant: _Tenant):
    """A transaction whose refusals, from an ingest step, are the tool's."""
    from mtg_collector.cli.crack_pack_server import IngestRefused

    with tenant.transaction() as conn:
        try:
            yield conn
        except IngestRefused as e:
            raise Refusal(str(e)) from None


def _photo_bytes(args: dict) -> tuple[str, bytes]:
    """The filename and bytes of the image a call carries."""
    from mtg_collector.cli.crack_pack_server import IMAGE_EXTENSIONS

    name = args["filename"]
    if "/" in name or "\\" in name or "\0" in name:
        raise Refusal(f"filename must be a plain filename, not {name!r}")
    if Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
        raise Refusal(f"filename must end in {', '.join(IMAGE_EXTENSIONS)}")
    try:
        data = base64.b64decode(args["image"], validate=True)
    except (binascii.Error, ValueError):
        raise Refusal("image is not valid base64") from None
    if not data:
        raise Refusal("image is empty")
    return name, data


def _require_recognition(tenant: _Tenant, what: str) -> None:
    from mtg_collector.cli.crack_pack_server import IngestRefused, require_recognition

    try:
        require_recognition(tenant.tenant_id, what)
    except IngestRefused as e:
        raise Refusal(str(e)) from None


def _upload_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import add_ingest_image
    from mtg_collector.tenancy import images as image_store

    name, data = _photo_bytes(args)
    set_hint = (args.get("set_hint") or "").strip() or None
    with _ingest_transaction(tenant) as conn:
        try:
            added = add_ingest_image(
                conn, tenant.db_path, tenant.tenant_id, name, data, set_hint)
        except image_store.ImageExists:
            raise Refusal(
                f"an image named {name!r} is already stored; use another filename") from None
    return {"id": added["id"]}


def _get_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view

    with _ingest_transaction(tenant) as conn:
        return photo_view(conn, int(args["id"]))


def _list_photos(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import (
        pending_disambiguation,
        recent_ingest_images,
    )

    with _ingest_transaction(tenant) as conn:
        if args.get("disambiguation"):
            return {"cards": pending_disambiguation(conn)}
        return {"photos": recent_ingest_images(conn, tenant.tenant_id)}


def _require_recognised(photo: dict) -> None:
    if photo["status"] in ("READY_FOR_OCR", "PROCESSING", "ERROR"):
        raise Refusal(f"photo {photo['id']} is not recognised (status {photo['status']})")


def _review_card(conn, photo: dict, card_idx: int) -> dict:
    """The photo's card a review call names, once recognition has produced it."""
    _require_recognised(photo)
    if card_idx >= len(photo["cards"]):
        raise Refusal(
            f"photo {photo['id']} has no card_idx {card_idx}; it has "
            f"{len(photo['cards'])} card(s), numbered from 0")
    card = photo["cards"][card_idx]
    if card["state"] == "already_ingested":
        raise Refusal(
            f"card_idx {card_idx} was filed from an earlier upload of this image; "
            "change it on that photo")
    return card


def _chosen_finish(conn, printing_id: str, finish: str | None) -> str:
    """The finish asked for, else the one recognition would pick: nonfoil if offered."""
    printing = PrintingRepository(conn).get(printing_id)
    if finish is None and printing is not None and len(printing.finishes) > 1:
        finish = "nonfoil" if "nonfoil" in printing.finishes else printing.finishes[0]
    return _offered_finish(conn, printing_id, finish)


def _confirm_photo_cards(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import (
        confirm_card,
        file_ingest_images,
        photo_view,
    )

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        photo = photo_view(conn, image_id)
        _require_recognised(photo)
        # Every choice is judged before any is written: the steps commit as they go.
        choices = {}
        for choice in args.get("cards", []):
            card_idx = int(choice["card_idx"])
            card = _review_card(conn, photo, card_idx)
            if card_idx in choices:
                raise Refusal(f"card_idx {card_idx} is given twice")
            printing_id = choice["printing_id"]
            finish = _chosen_finish(conn, printing_id, choice.get("finish"))
            if card["copy_id"] is not None:
                if (printing_id, finish) != (card["printing_id"], card["finish"]):
                    raise Refusal(
                        f"card_idx {card_idx} is already in the collection as copy "
                        f"{card['copy_id']}; change it with correct_photo_card")
                continue
            choices[card_idx] = (printing_id, finish)
        for card_idx, (printing_id, finish) in choices.items():
            confirm_card(conn, image_id, card_idx, printing_id, finish)
        _, copy_ids = file_ingest_images(conn, image_id)
        return {"copy_ids": copy_ids, "photo": photo_view(conn, image_id)}


def _correct_photo_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import correct_card, photo_view

    image_id, card_idx = int(args["id"]), int(args["card_idx"])
    with _ingest_transaction(tenant) as conn:
        _review_card(conn, photo_view(conn, image_id), card_idx)
        finish = _chosen_finish(conn, args["printing_id"], args.get("finish"))
        correct_card(conn, image_id, card_idx, args["printing_id"], finish)
        return photo_view(conn, image_id)


def _skip_photo_card(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, skip_card

    image_id, card_idx = int(args["id"]), int(args["card_idx"])
    with _ingest_transaction(tenant) as conn:
        card = _review_card(conn, photo_view(conn, image_id), card_idx)
        if card["copy_id"] is not None:
            raise Refusal(
                f"card_idx {card_idx} is already in the collection as copy {card['copy_id']}; "
                "change it with correct_photo_card or remove it with delete_copy")
        skip_card(conn, image_id, card_idx)
        return photo_view(conn, image_id)


def _delete_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import delete_image

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        delete_image(conn, tenant.tenant_id, image_id)
    return {"deleted": image_id}


def _reset_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, reset_image

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        reset_image(conn, tenant.db_path, tenant.tenant_id, image_id)
        return photo_view(conn, image_id)


def _refinish_photo(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import photo_view, refinish_image

    image_id = int(args["id"])
    with _ingest_transaction(tenant) as conn:
        # Card detail offers Refinish from a filed copy only. On any other photo it
        # would mark an undecided or unrecognised one DONE.
        if not any(c["state"] == "filed" for c in photo_view(conn, image_id)["cards"]):
            raise Refusal(f"photo {image_id} has no filed card to refinish")
        refinish_image(conn, image_id)
        return photo_view(conn, image_id)


def _detect_corners(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import IngestRefused, detect_card_corners

    _require_recognition(tenant, "corner detection")
    name, data = _photo_bytes(args)
    opened = []

    def connect():
        opened.append(tenant.database())
        return opened[-1]

    try:
        return detect_card_corners(connect, tenant.tenant_id, name, data)
    except IngestRefused as e:
        raise Refusal(str(e)) from None
    finally:
        for conn in opened:
            conn.close()


def _commit_corners(tenant: _Tenant, args: dict) -> dict:
    from mtg_collector.cli.crack_pack_server import commit_corner_cards

    # The page always sends one: a commit is always one batch.
    batch_uuid = args.get("batch_uuid") or str(uuid.uuid4())
    with _ingest_transaction(tenant) as conn:
        result = commit_corner_cards(conn, tenant.tenant_id, {**args, "batch_uuid": batch_uuid})
    return {**result, "batch_uuid": batch_uuid}


def _ingesting(step: Callable[..., dict]) -> Callable[[_Tenant, dict], dict]:
    """A handler running step in one transaction; its refusals are the tool's."""
    def handler(tenant: _Tenant, args: dict) -> dict:
        with tenant.transaction() as conn:
            try:
                return step(conn, args)
            except IngestError as e:
                raise Refusal(str(e)) from None
    return handler


def _batch_step(step: Callable[..., dict]) -> Callable[[_Tenant, dict], dict]:
    """_ingesting, for a step that answers with a batch and so lists its stored photos."""
    def handler(tenant: _Tenant, args: dict) -> dict:
        return _ingesting(lambda conn, a: step(conn, tenant.tenant_id, a))(tenant, args)
    return handler


def _prepare_update_batch(args: dict) -> dict:
    return _refuse_unknown_keys(
        args, "update_batch", ("id", "name", "product_type", "set_code", "notes"))


def _update_batch(tenant: _Tenant, args: dict) -> dict:
    return _batch_step(update_batch)(tenant, {"id": args["id"], **_patch(args)})


_CORRECTION = {"index": {"type": "integer", "minimum": 0}, "printing_id": _NULLABLE_STRING}
_CORRECTIONS = {"type": "array", "items": _object(_CORRECTION, ("index", "printing_id"))}
_COMMIT_PROPERTIES = {
    "commit": {"type": "boolean", "default": False},
    "deck_id": _ID,
    "binder_id": _ID,
    "box_id": _ID,
    "deck_zone": {**_STRING, "enum": ZONES},
}
_BATCH_PROPERTIES = {
    **_COMMIT_PROPERTIES,
    "batch_name": _STRING,
    "product_type": _STRING,
    "batch_set_code": _STRING,
}
_DESTINATION_HELP = (
    "deck_id, binder_id or box_id (at most one) puts the new copies there; with deck_id, "
    "deck_zone is mainboard (the default), sideboard or commander."
)
_IMPORT_HELP = (
    "Without commit: true nothing is stored: each line comes back with what it resolved "
    "to, resolved and error, so it can be checked. To correct, edit the input or pass "
    "corrections, each naming a line's index and the printing_id it should be, or null "
    "to leave it out; then call again with commit: true. Lines that resolve to nothing "
    f"are not added. {_DESTINATION_HELP}"
)
_BATCH_IMPORT_HELP = (
    "A commit files the copies in one batch (batch_name, default dated; see "
    "list_batches) and reports it under committed.batch_id."
)


TOOLS = (
    ToolSpec(
        "upload_photo",
        "Send one photo of cards to be recognised, as the Upload page does: image is the "
        "file's bytes in base64 and filename its name (.jpg, .jpeg, .png or .webp), which "
        "must not already be stored. set_hint is a set code or name the cards are from. "
        "Returns the photo's id at once; recognition runs in the background, and get_photo "
        "reports it.",
        _object({"filename": _STRING, "image": _STRING, "set_hint": _STRING},
                ("filename", "image")),
        _upload_photo),
    ToolSpec(
        "get_photo",
        "One photo: its status (READY_FOR_OCR or PROCESSING while being recognised, ERROR "
        "with error, READY_FOR_DISAMBIGUATION while a card is undecided, DONE when every "
        "card is decided, INGESTED once in the collection) and its recognised cards. Each "
        "card has card_idx, name, ocr_name, confidence (how sure OCR was of the least "
        "certain text it read, 0 to 1), notes, state (pending, chosen, skipped, filed, or "
        "already_ingested when the same image was filed before), printing_id and finish, "
        "copy_id once filed, crop (the card's box {x, y, w, h} in photo pixels, or null) and "
        "candidates, most likely first; picked_by says who chose a card's printing (recognition, "
        "or a person). image_url is the path that serves the photo. no_card_found is true "
        "while the reading reported no card and nobody has confirmed or skipped one.",
        _object({"id": _ID}, ("id",)), _get_photo),
    ToolSpec(
        "list_photos",
        "Photos not yet in the collection, newest first, as the Review page lists them "
        "(under photos), each with image_url and no_card_found, and each card with crop, "
        "confidence, state, printing_id and picked_by (as get_photo gives them). With disambiguation true, instead every undecided card across "
        "all photos, as the Review page lists them (under cards: image_id, card_idx, "
        "card_info, candidates, crop, confidence, image_url).",
        _object({"disambiguation": {"type": "boolean"}}), _list_photos),
    ToolSpec(
        "confirm_photo_cards",
        "Add a recognised photo's cards to the collection. cards records your choice for "
        "any of them first (card_idx, printing_id from its candidates or search_cards, and "
        "finish, by default nonfoil when the printing has it); a card recognition already "
        "chose needs none. The photo is filed once no card is undecided: copy_ids are the "
        "copies added (none while a card is pending, and none for a photo already filed), "
        "and photo is what get_photo returns. A filed card is changed with "
        "correct_photo_card, not here.",
        _object(
            {"id": _ID, "cards": {"type": "array", "items": _object(
                {"card_idx": _CARD_IDX, "printing_id": _STRING, "finish": _STRING},
                ("card_idx", "printing_id"))}},
            ("id",)),
        _confirm_photo_cards),
    ToolSpec(
        "correct_photo_card",
        "Change the printing or finish of one recognised card. Before the photo is filed "
        "this changes what confirm_photo_cards will add; for a filed card it replaces the "
        "copy, and is refused while a deck or cube holds it. Returns what get_photo "
        "returns.",
        _object({"id": _ID, "card_idx": _CARD_IDX, "printing_id": _STRING, "finish": _STRING},
                ("id", "card_idx", "printing_id")),
        _correct_photo_card),
    ToolSpec(
        "skip_photo_card",
        "Leave one recognised card out of the collection. Returns what get_photo returns.",
        _object({"id": _ID, "card_idx": _CARD_IDX}, ("id", "card_idx")),
        _skip_photo_card),
    ToolSpec(
        "delete_photo",
        "Delete a photo and its image. Copies already in the collection stay.",
        _object({"id": _ID}, ("id",)), _delete_photo),
    ToolSpec(
        "reset_photo",
        "Recognise a photo again from the start, as Card detail's Reprocess does. This "
        "DELETES every copy the photo added to the collection. Refused, changing nothing, "
        "while a deck or cube holds one of them. Returns what get_photo returns.",
        _object({"id": _ID}, ("id",)), _reset_photo),
    ToolSpec(
        "refinish_photo",
        "Take a photo's copies out of the collection so their finishes can be chosen again, "
        "as Card detail's Refinish does. This REMOVES every copy the photo added; "
        "recognition is kept, and confirm_photo_cards adds them again. Refused, changing "
        "nothing, for a photo with no filed card, or while a deck or cube holds one of "
        "the copies. Returns what get_photo returns.",
        _object({"id": _ID}, ("id",)), _refinish_photo),
    ToolSpec(
        "detect_corners",
        "Read a photo of card corners (rarity, number and set, bottom left), as Corner "
        "ingest does: image is the file's bytes in base64 and filename its name. Returns "
        "cards, each resolved to a printing_id with foil and condition; unresolved, every "
        "other reading (rarity, collector_number, set and foil as read) with its reason: "
        "incomplete, unknown_set, card_not_found or token_not_found; skipped readings, "
        "errors, and the image_key to give commit_corners. Each card and unresolved "
        "reading has corner_idx, its place in the reader's reply, and box {x, y, w, h} "
        "in the upright photo's pixels, or null. Nothing is added yet.",
        _object({"filename": _STRING, "image": _STRING}, ("filename", "image")),
        _detect_corners),
    ToolSpec(
        "commit_corners",
        "Add reviewed corner cards to the collection as one batch. image_key is from "
        "detect_corners; each card needs printing_id and may set foil and condition "
        "(detect_corners' card objects can be passed as they are). batch_uuid adds to "
        "that batch, and without one a new batch is made. At most one of deck_id (in "
        "deck_zone), binder_id, box_id and cube_id puts the copies there as well. A card "
        "whose printing_id is missing or unknown is refused by its card_index, its "
        "0-based place in cards. A refusal adds nothing. Returns added, batch_id and "
        "batch_uuid.",
        _object(
            {"image_key": _STRING,
             "cards": {"type": "array", "minItems": 1, "items": {
                 "type": "object",
                 "properties": {"printing_id": _STRING, "foil": {"type": "boolean"},
                                "condition": {**_STRING, "enum": list(CONDITIONS)}}}},
             "batch_uuid": _STRING, "deck_id": _ID,
             "deck_zone": {**_STRING, "enum": ZONES},
             "binder_id": _ID, "box_id": _ID, "cube_id": _ID},
            ("image_key", "cards")),
        _commit_corners),
    ToolSpec(
        "import_list",
        "Import a CSV export of another collection site (moxfield, archidekt, deckbox) or a "
        "text deck list (decklist: '<qty> <name> (<SET>) <number> [*F*]'), as the CSV "
        "import page does; format defaults to auto-detect. "
        f"{_IMPORT_HELP} {_BATCH_IMPORT_HELP}",
        _object({"text": _STRING,
                 "format": {**_STRING, "enum": list(CSV_FORMATS)},
                 "corrections": _CORRECTIONS, **_BATCH_PROPERTIES}, ("text",)),
        _ingesting(import_list)),
    ToolSpec(
        "import_order",
        "Import a seller's order text (TCGPlayer or Card Kingdom, HTML or plain text), as "
        "the Order ingest page does; format defaults to auto-detect. Without commit: true "
        "nothing is stored: each order comes back with its index (order), import_state (new, "
        "unchanged or changed against the stored order of the same number and seller, with "
        "differences) and items, each with its index, what it resolved to and error, and a "
        "preview_id. Instead of text, orders gives the orders as data (order_number, source, "
        "seller_name, order_date and estimated_delivery as YYYY-MM-DD, subtotal, shipping, "
        "tax, total, shipping_status not_confirmed, shipped or canceled, tracking_number, "
        "items of name, set, condition, finish, price, qty), which resolves as the same page "
        "text would. To commit, call again with commit: true and that preview_id instead of "
        "the text or orders (kept for an hour); corrections (order, index, and the "
        "printing_id the line should be, or null to leave it out) and skip_orders go with "
        "either call. A commit creates each new order with its copies, ordered unless "
        "status says owned, in the order's batch; an order already stored gains only the "
        "copies it lacks. committed.order_ids names the orders that gained copies. "
        f"{_DESTINATION_HELP} cube_id puts the new copies in a cube, as on create_order; an "
        "unknown cube refuses the whole call.",
        _object({"text": _STRING, "preview_id": _STRING, "cube_id": _ID,
                 "orders": {"type": "array", "minItems": 1, "items": _object(
                     {**{k: _NULLABLE_STRING for k in (
                         "order_number", "source", "seller_name", "order_date",
                         "shipping_status", "tracking_number", "estimated_delivery")},
                      **{k: {"type": ["number", "null"]} for k in (
                          "subtotal", "shipping", "tax", "total")},
                      "items": {"type": "array", "items": _object(
                          {"name": _STRING, "set": _NULLABLE_STRING,
                           "condition": _NULLABLE_STRING, "finish": _NULLABLE_STRING,
                           "price": {"type": ["number", "null"]},
                           "qty": {"type": "integer", "minimum": 1}},
                          ("name",))}},
                     ("order_number", "items"))},
                 "format": {**_STRING, "enum": list(ORDER_FORMATS)},
                 "corrections": {"type": "array", "items": _object(
                     {"order": {"type": "integer", "minimum": 0}, **_CORRECTION},
                     ("order", "index", "printing_id"))},
                 "skip_orders": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                 "status": {**_STRING, "enum": ["ordered", "owned"]},
                 **_COMMIT_PROPERTIES}),
        _batch_step(import_order)),
    ToolSpec(
        "import_ids",
        "Add cards typed by set code and collector number, as the Manual ID page does. Each "
        "line may say foil, and the printed rarity letter (C, U, R, M, P, L, T), which "
        "looks promos (P) and tokens (T) up in their own sets. condition applies to every "
        f"line and defaults to Near Mint. {_IMPORT_HELP} {_BATCH_IMPORT_HELP}",
        _object({"lines": {"type": "array", "minItems": 1, "items": _object(
                     {"set_code": {**_STRING, "minLength": 1},
                      "collector_number": {**_STRING, "minLength": 1},
                      "foil": {"type": "boolean"}, "rarity": _STRING},
                     ("set_code", "collector_number"))},
                 "condition": {**_STRING, "enum": list(CONDITIONS)},
                 "corrections": _CORRECTIONS, **_BATCH_PROPERTIES}, ("lines",)),
        _ingesting(import_ids)),
    ToolSpec(
        "list_batches",
        "The import batches, newest first, as the Batches page lists them: id, name, "
        "batch_type, card_count, deck and the rest. Order batches appear only with "
        "type: order.",
        _object({"type": _STRING}), _ingesting(list_batches)),
    ToolSpec(
        "get_batch",
        "One batch, the photos it was read from (each with filename and image_url, the path "
        "that serves it; empty when it was not read from photos) and its cards, each with "
        "copy_id, printing_id, name, set_code, collector_number, rarity, type_line, "
        "mana_cost, image_uri, ck_price, tcg_price, ck_url, finish, condition, status, and "
        "the deck, cube, binder or box holding it.",
        _object({"id": _ID}, ("id",)), _batch_step(get_batch)),
    ToolSpec(
        "update_batch",
        "Rename a batch or change its product_type, set_code or notes. Partial: an absent "
        "key is left unchanged, and null (or an empty string) clears it (a name cannot be "
        "cleared). Returns what get_batch returns.",
        _object({"id": _ID, "name": _NULLABLE_STRING, "product_type": _NULLABLE_STRING,
                 "set_code": _NULLABLE_STRING, "notes": _NULLABLE_STRING}, ("id",)),
        _update_batch, _prepare_update_batch),
    ToolSpec(
        "assign_batch_to_deck",
        "Put all of a batch's cards on a deck, in zone (default mainboard). Refused, "
        "changing nothing, when any of them is already on a deck, cube, binder or box. Returns "
        "assigned and what get_batch returns.",
        _object({"id": _ID, "deck_id": _ID,
                 "zone": {**_STRING, "enum": ZONES, "default": "mainboard"}},
                ("id", "deck_id")),
        _batch_step(assign_batch_to_deck)),
    ToolSpec(
        "delete_batch",
        "Undo an import: delete the batch and the copies it added. An order's batch also "
        "deletes the order; an opened sealed product is owned again and the packs it gave "
        "are removed. Refused, naming them, once any copy has moved (no longer owned, or on "
        "a deck, cube, binder or box; release_deck or remove_box_copies first) or any of "
        "those packs has been opened or disposed of. An order's copies still on order have "
        "not moved.",
        _object({"id": _ID}, ("id",)), _ingesting(delete_batch)),
)
