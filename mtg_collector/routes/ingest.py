"""Photo intake and imports (multi-tenancy N3): native FastAPI handlers.

``/api/ingest2*``, the two stored-image routes, ``/api/corners*``,
``/api/ingest-ids*`` and ``/api/import*``. The logic lives in plain functions;
the native routes call them, and so does what is left of ``CrackPackHandler``.
The steps the /mcp tools share are in ``services/``.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response, StreamingResponse

from mtg_collector.db.card_entry import owned_copies
from mtg_collector.db.schema import init_db
from mtg_collector.http_cache import CACHE_IMAGE_REDIRECT
from mtg_collector.native_reply import (
    Json,
    params,
    request_tenant_id,
    respond,
    respond_to_body,
    tenant_opener,
)
from mtg_collector.services import ingest
from mtg_collector.services.photo_ingest import (
    IMAGE_EXTENSIONS,
    IngestRefused,
    _local_name_search,
    _local_set_number_search,
    _person_flags,
    add_ingest_image,
    commit_corner_cards,
    confirm_card,
    correct_card,
    delete_image,
    detect_card_corners,
    file_ingest_images,
    find_ingest_image,
    pending_disambiguation,
    recent_ingest_images,
    refinish_image,
    require_recognition,
    reset_image,
    skip_card,
    update_ingest_image,
)
from mtg_collector.services.recognition import (
    _can_process,
    _compute_card_crop,
    _extract_ocr_name,
    _format_candidates,
    _log_ingest,
    _no_key_error,
    _process_image_core,
    _resolve_candidates,
)
from mtg_collector.tenancy import images as image_store


def ingest_step(get_conn, step, *args, answer=lambda result: result) -> Json:
    """Run one services.ingest step on this request's database and give its answer."""
    conn = get_conn()
    try:
        init_db(conn)
        result = step(conn, *args)
    except ingest.IngestError as e:
        return Json({"error": str(e)}, e.status)
    finally:
        conn.close()
    return Json(answer(result))


# ── Photos ──


def _ingest2_db(get_conn):
    """A connection with the schema initialised."""
    conn = get_conn()
    init_db(conn)
    return conn


def _ingest2_run(get_conn, step, *args) -> Json:
    """What a shared photo step returns, or its refusal."""
    conn = _ingest2_db(get_conn)
    try:
        return Json(step(conn, *args))
    except IngestRefused as e:
        return Json({"error": str(e)}, e.status)
    finally:
        conn.close()


def ingest2_counts(get_conn) -> Json:
    """Counts per status for badge display."""
    with contextlib.closing(_ingest2_db(get_conn)) as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM ingest_images GROUP BY status"
        ).fetchall()
    return Json({row["status"]: row["cnt"] for row in rows})


def ingest2_recent(get_conn, tenant_id, query: dict) -> Json:
    """All non-INGESTED images with computed status info.

    Optional ?id=X filters to a single image (for per-image polling).
    """
    image_id = query.get("id", [None])[0]
    return _ingest2_run(
        get_conn, recent_ingest_images, tenant_id, None if image_id is None else int(image_id))


def ingest2_usage_stats(get_conn) -> Json:
    """Aggregate API token usage and estimated cost for non-INGESTED images."""
    with contextlib.closing(_ingest2_db(get_conn)) as conn:
        rows = conn.execute(
            """SELECT api_usage FROM ingest_images
               WHERE api_usage IS NOT NULL
               AND status != 'INGESTED'""",
        ).fetchall()

    totals = {
        "haiku": {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0},
        "sonnet": {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0},
        "opus": {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0},
    }
    images_with_usage = 0
    for row in rows:
        u = json.loads(row["api_usage"])
        for model in ("haiku", "sonnet", "opus"):
            if model in u:
                totals[model]["input"] += u[model].get("input", 0)
                totals[model]["output"] += u[model].get("output", 0)
                totals[model]["cache_read"] += u[model].get("cache_read", 0)
                totals[model]["cache_creation"] += u[model].get("cache_creation", 0)
        images_with_usage += 1

    # Per-million-token pricing (cache_read = 10% of input, cache_creation = 125% of input)
    PRICES = {
        "haiku":  {"input": 0.80,  "output": 4.00},
        "sonnet": {"input": 3.00,  "output": 15.00},
        "opus":   {"input": 15.00, "output": 75.00},
    }
    estimated_cost = sum(
        totals[m]["input"]  * PRICES[m]["input"]  / 1_000_000 +
        totals[m]["output"] * PRICES[m]["output"] / 1_000_000 +
        totals[m]["cache_read"] * PRICES[m]["input"] * 0.1 / 1_000_000 +
        totals[m]["cache_creation"] * PRICES[m]["input"] * 1.25 / 1_000_000
        for m in PRICES
    )
    return Json({
        "images_with_usage": images_with_usage,
        "usage": totals,
        "estimated_cost_usd": round(estimated_cost, 6),
    })


def ingest2_pending_disambiguation(get_conn) -> Json:
    """Flat list of all cards needing disambiguation across all images."""
    return _ingest2_run(get_conn, pending_disambiguation)


def ingest2_images(get_conn, query: dict) -> Json:
    """List images filtered by status."""
    status = query.get("status", [""])[0]
    with contextlib.closing(_ingest2_db(get_conn)) as conn:
        if status:
            rows = conn.execute(
                "SELECT id, filename, stored_name, md5, status, mode, claude_result, error_message, created_at, updated_at FROM ingest_images WHERE status = ? ORDER BY id",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, filename, stored_name, md5, status, mode, claude_result, error_message, created_at, updated_at FROM ingest_images ORDER BY id"
            ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        # Add claude_count without sending full claude_result
        cr = d.pop("claude_result", None)
        if cr:
            cards = json.loads(cr)
            d["claude_count"] = len(cards)
        else:
            d["claude_count"] = None
        result.append(d)
    return Json(result)


def ingest2_image_detail(get_conn, image_id) -> Json:
    """Full state for one image."""
    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    # Look up confirmed finishes: prefer image record, fall back to lineage
    confirmed_finishes = []
    if img and img.get("md5"):
        disamb = json.loads(img["disambiguated"]) if img.get("disambiguated") else []
        img_finishes = json.loads(img["confirmed_finishes"]) if img.get("confirmed_finishes") else []
        lineage_rows = conn.execute(
            """SELECT il.card_index, c.finish
               FROM ingest_lineage il
               JOIN collection c ON c.id = il.collection_id
               WHERE il.image_md5 = ?
               ORDER BY il.card_index""",
            (img["md5"],),
        ).fetchall()
        fin_map = {lr["card_index"]: lr["finish"] for lr in lineage_rows}
        confirmed_finishes = []
        for i in range(len(disamb)):
            f = img_finishes[i] if i < len(img_finishes) and img_finishes[i] is not None else fin_map.get(i)
            confirmed_finishes.append(f)
    conn.close()
    if not img:
        return Json({"error": "Not found"}, 404)
    # Parse JSON fields
    for field in ("ocr_result", "claude_result", "agent_trace", "scryfall_matches", "crops",
                  "disambiguated", "names_data", "names_disambiguated", "user_card_edits"):
        if img.get(field):
            img[field] = json.loads(img[field])
    # Pre-compute ocr_name and claude_name per card
    ocr_fragments = img.get("ocr_result") or []
    claude_cards = img.get("claude_result") or []
    card_names = []
    for card in claude_cards:
        card_names.append({
            "ocr_name": _extract_ocr_name(ocr_fragments, card.get("fragment_indices", [])),
            "claude_name": card.get("name", ""),
        })
    img["card_names"] = card_names
    img["confirmed_finishes"] = confirmed_finishes
    return Json(img)


def ingest2_upload(get_conn, default_db_path, tenant_id, content_type: str, body: bytes) -> Json:
    """Upload files and create DB rows."""
    if "multipart/form-data" not in content_type:
        return Json({"error": "Expected multipart/form-data"}, 400)

    boundary = content_type.split("boundary=")[1].strip()

    uploaded = []
    collisions = []
    parts = body.split(f"--{boundary}".encode())

    conn = _ingest2_db(get_conn)

    # Extract set_hint from non-file form fields
    set_hint = None
    for part in parts:
        if not part or part.strip() == b"--" or part.strip() == b"":
            continue
        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        header_str = part[:header_end].decode("utf-8", errors="replace")
        if 'filename="' in header_str:
            continue  # skip file parts
        name_match = re.search(r'name="([^"]+)"', header_str)
        if name_match and name_match.group(1) == "set_hint":
            raw = part[header_end + 4:]
            if raw.endswith(b"\r\n"):
                raw = raw[:-2]
            set_hint = raw.decode("utf-8", errors="replace").strip() or None

    for part in parts:
        if not part or part.strip() == b"--" or part.strip() == b"":
            continue

        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        header_bytes = part[:header_end]
        file_content = part[header_end + 4:]
        if file_content.endswith(b"\r\n"):
            file_content = file_content[:-2]

        header_str = header_bytes.decode("utf-8", errors="replace")

        filename_match = re.search(r'filename="([^"]+)"', header_str)
        if not filename_match:
            continue

        original_name = filename_match.group(1)
        if Path(original_name).suffix.lower() not in IMAGE_EXTENSIONS:
            continue

        try:
            uploaded.append(add_ingest_image(
                conn, default_db_path, tenant_id, original_name, file_content, set_hint))
        except image_store.ImageExists:
            collisions.append(original_name)
        except IngestRefused as e:
            conn.close()
            return Json({"error": str(e)}, e.status)

    conn.close()
    return Json({"uploaded": uploaded, "collisions": collisions})


def ingest2_set_params(get_conn, data: dict) -> Json:
    """Set mode for an image."""
    image_id = data.get("image_id")
    conn = _ingest2_db(get_conn)
    updates = {}
    if "mode" in data:
        updates["mode"] = data["mode"]
    if updates:
        update_ingest_image(conn, image_id, **updates)
    conn.close()
    return Json({"ok": True})


def ingest2_process(get_conn, tenant_id, image_id, open_stream) -> Json | None:
    """Process one image through OCR -> Claude -> DB lookup, DB-backed.

    A refusal is returned. Otherwise ``open_stream()`` starts the event stream,
    gives the function that writes to it, and None is returned when it is done.
    """
    if not _can_process(tenant_id):
        return Json(_no_key_error(tenant_id, "card identification"), 503)
    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    if not img:
        conn.close()
        return Json({"error": "Image not found"}, 404)

    # Stale processing recovery
    if img["status"] == "PROCESSING":
        updated = datetime.fromisoformat(img["updated_at"].replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - updated).total_seconds() > 600:
            update_ingest_image(conn, image_id, status="READY_FOR_OCR")
            img["status"] = "READY_FOR_OCR"

    if img["status"] not in ("READY_FOR_OCR",):
        conn.close()
        return Json({"error": f"Image status is {img['status']}, not READY_FOR_OCR"}, 400)

    # Mark as processing
    update_ingest_image(conn, image_id, status="PROCESSING")

    write = open_stream()

    def send_event(event_type, data_obj):
        write(f"event: {event_type}\ndata: {json.dumps(data_obj)}\n\n".encode())

    try:
        _process_and_stream(conn, tenant_id, image_id, img, send_event)
        send_event("done", {})
    except Exception as e:
        _log_ingest(f"Error processing image {image_id}: {e}")
        send_event("error", {"message": str(e)})
        partial_trace = getattr(e, "agent_trace", [])
        update_ingest_image(
            conn, image_id,
            status="READY_FOR_OCR",
            agent_trace=json.dumps(partial_trace) if partial_trace else None,
            error_message=str(e),
        )
        send_event("done", {"error": True})
    conn.close()
    return None


def _process_and_stream(conn, tenant_id, image_id, img, send_event):
    """Recognise an image, save what was read and send the candidates."""
    ocr_fragments, claude_cards, all_matches, all_crops, disambiguated, agent_trace, api_usage = _process_image_core(
        conn, image_id, img, send_event, tenant_id,
    )

    # Save all state to DB
    update_ingest_image(conn, image_id,
        status="READY_FOR_DISAMBIGUATION",
        ocr_result=json.dumps(ocr_fragments),
        claude_result=json.dumps(claude_cards),
        agent_trace=json.dumps(agent_trace),
        api_usage=json.dumps(api_usage) if api_usage else None,
        scryfall_matches=json.dumps(all_matches),
        crops=json.dumps(all_crops),
        disambiguated=json.dumps(disambiguated),
        picked_by_person=None,
    )

    # Build matches_ready payload
    already_ingested = {ci for ci, d in enumerate(disambiguated) if d == "already_ingested"}
    cards_payload = []
    for ci, card_info in enumerate(claude_cards):
        cards_payload.append({
            "card_info": card_info,
            "candidates": all_matches[ci] if ci < len(all_matches) else [],
            "crop": all_crops[ci] if ci < len(all_crops) else None,
            "already_ingested": ci in already_ingested,
        })

    send_event("matches_ready", {"cards": cards_payload})


def ingest2_next_card(get_conn, image_id) -> Json:
    """The next undisambiguated card for an image. Auto-confirms single-candidate cards."""
    from mtg_collector.db.models import (
        CollectionEntry,
        CollectionRepository,
        PrintingRepository,
    )
    from mtg_collector.utils import now_iso

    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    if not img:
        conn.close()
        return Json({"error": "Image not found"}, 404)

    disambiguated = json.loads(img["disambiguated"]) if img.get("disambiguated") else []
    scryfall_matches = json.loads(img["scryfall_matches"]) if img.get("scryfall_matches") else []
    crops = json.loads(img["crops"]) if img.get("crops") else []
    claude_result = json.loads(img["claude_result"]) if img.get("claude_result") else []

    auto_confirmed = 0

    for card_idx, status in enumerate(disambiguated):
        if status is not None:
            continue

        candidates = scryfall_matches[card_idx] if card_idx < len(scryfall_matches) else []

        # Auto-confirm single-candidate cards
        if len(candidates) == 1:
            c = candidates[0]
            printing_id = c.get("printing_id") or c.get("scryfall_id")

            printing_repo = PrintingRepository(conn)
            collection_repo = CollectionRepository(conn)

            printing = printing_repo.get(printing_id)
            if printing:
                entry = CollectionEntry(
                    id=None,
                    printing_id=printing_id,
                    finish="nonfoil",
                    condition="Near Mint",
                    source="ocr_ingest",
                )
                entry_id = collection_repo.add(entry)

                md5 = img["md5"]
                conn.execute(
                    """INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (entry_id, md5, img["stored_name"], card_idx, now_iso()),
                )

                disambiguated[card_idx] = printing_id
                update_ingest_image(conn, image_id, disambiguated=json.dumps(disambiguated))
                conn.commit()

                _log_ingest(f"Auto-confirmed: {printing_id} ({c.get('set_code', '???').upper()} #{c.get('collector_number', '???')})")
                auto_confirmed += 1
                continue

        # Card needs human input
        total_cards = len(disambiguated)
        total_done = sum(1 for s in disambiguated if s is not None)

        # Check if all done after auto-confirms
        if all(d is not None for d in disambiguated):
            update_ingest_image(conn, image_id, status="DONE")

        conn.close()
        return Json({
            "done": False,
            "image_id": image_id,
            "card_idx": card_idx,
            "image_filename": img["stored_name"],
            "card": claude_result[card_idx] if card_idx < len(claude_result) else {},
            "candidates": candidates,
            "crop": crops[card_idx] if card_idx < len(crops) else None,
            "total_cards": total_cards,
            "total_done": total_done,
            "auto_confirmed": auto_confirmed,
        })

    # All cards done (possibly all auto-confirmed)
    if all(d is not None for d in disambiguated):
        update_ingest_image(conn, image_id, status="DONE")
        conn.commit()

    total_cards = len(disambiguated)
    total_done = sum(1 for s in disambiguated if s is not None)
    conn.close()
    return Json({"done": True, "total_cards": total_cards, "total_done": total_done, "auto_confirmed": auto_confirmed})


def ingest2_confirm(get_conn, data: dict) -> Json:
    return _ingest2_run(
        get_conn, confirm_card, data["image_id"], data["card_idx"], data["printing_id"],
        data.get("finish", "nonfoil"))


def ingest2_add_card(get_conn, data: dict) -> Json:
    """Add a new card slot to an existing image and confirm it."""
    from mtg_collector.db.models import (
        CollectionEntry,
        CollectionRepository,
        PrintingRepository,
    )
    from mtg_collector.utils import now_iso

    image_id = data["image_id"]
    printing_id = data["printing_id"]
    finish = data.get("finish", "nonfoil")

    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    if not img:
        conn.close()
        return Json({"error": "Image not found"}, 404)

    # Append to all parallel arrays
    disambiguated = json.loads(img["disambiguated"]) if img.get("disambiguated") else []
    scryfall_matches = json.loads(img["scryfall_matches"]) if img.get("scryfall_matches") else []
    claude_result = json.loads(img["claude_result"]) if img.get("claude_result") else []
    crops = json.loads(img["crops"]) if img.get("crops") else []

    disambiguated.append(None)
    scryfall_matches.append([])
    claude_result.append({})
    crops.append(None)

    card_idx = len(disambiguated) - 1

    # Look up in local DB
    printing_repo = PrintingRepository(conn)
    collection_repo = CollectionRepository(conn)

    printing = printing_repo.get(printing_id)
    if not printing:
        conn.close()
        return Json({"error": f"Printing {printing_id} not in local cache"}, 404)

    card_data = printing.get_card_data()

    # Create collection entry
    entry = CollectionEntry(
        id=None,
        printing_id=printing_id,
        finish=finish,
        condition="Near Mint",
        source="ocr_ingest",
    )
    entry_id = collection_repo.add(entry)

    # Insert ingest_lineage
    md5 = img["md5"]
    conn.execute(
        """INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (entry_id, md5, img["stored_name"], card_idx, now_iso()),
    )

    # Update disambiguated and prepend to scryfall_matches
    disambiguated[card_idx] = printing_id
    scryfall_matches[card_idx] = _format_candidates([card_data]) if card_data else []

    # Check if all done
    status_update = {}
    if all(d is not None for d in disambiguated):
        status_update["status"] = "DONE"

    update_ingest_image(
        conn, image_id,
        disambiguated=json.dumps(disambiguated),
        scryfall_matches=json.dumps(scryfall_matches),
        claude_result=json.dumps(claude_result),
        crops=json.dumps(crops),
        picked_by_person=_person_flags(img, card_idx, True),
        **status_update,
    )

    conn.commit()
    conn.close()

    name = card_data.get("name", "???") if card_data else "???"
    set_code = printing.set_code
    _log_ingest(f"AddCard: {name} ({set_code.upper()}) -> collection ID {entry_id}, image {image_id} slot {card_idx}")

    return Json({"ok": True, "entry_id": entry_id, "name": name, "set_code": set_code, "card_idx": card_idx})


def ingest2_remove_card(get_conn, data: dict) -> Json:
    """Remove a card slot from an image. If confirmed, also remove from collection."""
    from mtg_collector.db.models import CollectionRepository

    image_id = data["image_id"]
    card_idx = data["card_idx"]

    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    if not img:
        conn.close()
        return Json({"error": "Image not found"}, 404)

    disambiguated = json.loads(img["disambiguated"]) if img.get("disambiguated") else []
    scryfall_matches = json.loads(img["scryfall_matches"]) if img.get("scryfall_matches") else []
    claude_result = json.loads(img["claude_result"]) if img.get("claude_result") else []
    crops = json.loads(img["crops"]) if img.get("crops") else []

    if card_idx < 0 or card_idx >= len(disambiguated):
        conn.close()
        return Json({"error": "Invalid card index"}, 400)

    # If this card was confirmed, remove collection entry + lineage
    sid = disambiguated[card_idx]
    removed_collection = False
    if sid and sid != "skipped":
        md5 = img["md5"]
        lineage = conn.execute(
            "SELECT collection_id FROM ingest_lineage WHERE image_md5 = ? AND card_index = ?",
            (md5, card_idx),
        ).fetchone()
        if lineage:
            try:
                CollectionRepository(conn).delete_with_lineage(lineage["collection_id"])
            except ValueError as e:
                conn.close()
                return Json({"error": str(e)}, 400)
            # The slot goes, so no other row may keep its index.
            conn.execute("DELETE FROM ingest_lineage WHERE image_md5 = ? AND card_index = ?", (md5, card_idx))
            removed_collection = True

    # Remove from all parallel arrays
    disambiguated.pop(card_idx)
    if card_idx < len(scryfall_matches):
        scryfall_matches.pop(card_idx)
    if card_idx < len(claude_result):
        claude_result.pop(card_idx)
    if card_idx < len(crops):
        crops.pop(card_idx)

    flags = json.loads(img["picked_by_person"]) if img.get("picked_by_person") else []
    if card_idx < len(flags):
        flags.pop(card_idx)

    # Fix card_index values in ingest_lineage for shifted slots
    conn.execute(
        "UPDATE ingest_lineage SET card_index = card_index - 1 WHERE image_md5 = ? AND card_index > ?",
        (img["md5"], card_idx),
    )

    # Determine status
    status_update = {}
    if len(disambiguated) == 0:
        status_update["status"] = "DONE"
    elif all(d is not None for d in disambiguated):
        status_update["status"] = "DONE"
    else:
        status_update["status"] = "READY_FOR_DISAMBIGUATION"

    update_ingest_image(
        conn, image_id,
        disambiguated=json.dumps(disambiguated),
        scryfall_matches=json.dumps(scryfall_matches),
        claude_result=json.dumps(claude_result),
        crops=json.dumps(crops),
        picked_by_person=json.dumps(flags),
        **status_update,
    )

    conn.commit()
    conn.close()

    _log_ingest(f"RemoveCard: image {image_id} slot {card_idx}, collection_removed={removed_collection}")
    return Json({"ok": True, "removed_collection": removed_collection})


def ingest2_skip(get_conn, data: dict) -> Json:
    """Skip a card."""
    def skip(conn):
        skip_card(conn, data["image_id"], data["card_idx"])
        return {"ok": True}

    return _ingest2_run(get_conn, skip)


def ingest2_correct(get_conn, data: dict) -> Json:
    return _ingest2_run(
        get_conn, correct_card, data["image_id"], data["card_idx"], data["printing_id"],
        data.get("finish", "nonfoil"))


def ingest2_search_card(get_conn, data: dict) -> Json:
    """Manual card search during disambiguation."""
    image_id = data.get("image_id")
    card_idx = data.get("card_idx")
    query = (data.get("query") or "").strip()

    if not query:
        return Json({"error": "Empty query"}, 400)

    conn = _ingest2_db(get_conn)

    # Resolve optional set_code filter (code or name)
    resolved_set = None
    raw_set = (data.get("set_code") or "").strip()
    if raw_set:
        from mtg_collector.db.models import SetRepository
        set_repo = SetRepository(conn)
        s = set_repo.get(raw_set.lower())
        if not s:
            s = set_repo.get_by_name(raw_set)
        if s:
            resolved_set = s.set_code

    results = (_local_set_number_search(conn, query)
               or _local_name_search(conn, query, set_code=resolved_set))
    formatted = _format_candidates(results)
    owned = owned_copies(conn, list({r["oracle_id"] for r in results}))
    per_printing = {pid: n for copies in owned.values() for pid, n in copies.items()}
    for candidate in formatted:
        candidate["owned"] = per_printing.get(candidate["printing_id"], 0)

    # Update scryfall_matches in DB if image_id provided
    if image_id is not None and card_idx is not None:
        img = find_ingest_image(conn, image_id)
        if img and img.get("scryfall_matches"):
            matches = json.loads(img["scryfall_matches"])
            if card_idx < len(matches):
                matches[card_idx] = formatted
                update_ingest_image(conn, image_id, scryfall_matches=json.dumps(matches))
    conn.close()

    return Json({"candidates": formatted})


def ingest2_update_cards(get_conn, data: dict) -> Json:
    """Stage 3.1: save corrected card list after count mismatch resolution."""
    image_id = data["image_id"]
    corrected_cards = data["cards"]  # [{name, set_code, collector_number, ...}]

    conn = _ingest2_db(get_conn)
    img = find_ingest_image(conn, image_id)
    if not img:
        conn.close()
        return Json({"error": "Image not found"}, 404)

    ocr_fragments = json.loads(img["ocr_result"]) if img.get("ocr_result") else []

    # Resolve corrected card list against local DB
    all_matches = []
    all_crops = []
    for ci, card_info in enumerate(corrected_cards):
        candidates = _resolve_candidates(conn, [card_info])
        formatted = _format_candidates(candidates)
        all_matches.append(formatted)

        frag_indices = card_info.get("fragment_indices", [])
        crop = _compute_card_crop(ocr_fragments, frag_indices)
        all_crops.append(crop)

    disambiguated = [None] * len(corrected_cards)

    update_ingest_image(conn, image_id,
        claude_result=json.dumps(corrected_cards),
        scryfall_matches=json.dumps(all_matches),
        crops=json.dumps(all_crops),
        disambiguated=json.dumps(disambiguated),
        user_card_edits=json.dumps(corrected_cards),
        picked_by_person=None,
        status="READY_FOR_DISAMBIGUATION",
    )
    conn.close()

    return Json({"ok": True, "card_count": len(corrected_cards)})


def ingest2_reset(get_conn, default_db_path, tenant_id, data: dict) -> Json:
    """Reset an image: clear all artifacts + ingest_cache, remove ingested collection entries, requeue for processing."""
    def reset(conn):
        reset_image(conn, default_db_path, tenant_id, data["image_id"])
        return {"ok": True, "processing": _can_process(tenant_id)}

    return _ingest2_run(get_conn, reset)


def ingest2_refinish(get_conn, data: dict) -> Json:
    """Remove all collection entries for an image so it reappears on Recents for finish re-selection."""
    def refinish(conn):
        refinish_image(conn, data["image_id"])
        return {"ok": True}

    return _ingest2_run(get_conn, refinish)


def ingest2_batch_ingest(get_conn, data: dict) -> Json:
    def file(conn):
        count, _ = file_ingest_images(
            conn, data.get("image_id"), data.get("assign_target", ""),
            data.get("assign_zone"))
        return {"ok": True, "count": count}

    return _ingest2_run(get_conn, file)


def ingest2_delete(get_conn, tenant_id, data: dict) -> Json:
    def delete(conn):
        delete_image(conn, tenant_id, data["image_id"])
        return {"ok": True}

    return _ingest2_run(get_conn, delete)


def image_link(get_conn, tenant_id, kind: str, name: str) -> Json | str:
    """A presigned S3 link, after proving the name is this tenant's row; else the refusal."""
    try:
        image_store._check_name(name)
    except ValueError:
        return Json({"error": "Not found"}, 404)
    conn = get_conn()
    try:
        if kind == "ingest":
            owned = conn.execute(
                "SELECT 1 FROM ingest_images WHERE stored_name = ? "
                "OR EXISTS (SELECT 1 FROM ingest_lineage WHERE image_path = ?)",
                (name, name),
            ).fetchone()
        else:
            owned = conn.execute(
                "SELECT 1 FROM collection WHERE source_image = ? LIMIT 1", (name,)
            ).fetchone()
    finally:
        conn.close()
    if not owned:
        return Json({"error": "Not found"}, 404)
    try:
        if not image_store.exists(tenant_id, kind, name):
            return Json({"error": "Not found"}, 404)
        return image_store.link(tenant_id, kind, name)
    except image_store.ImageStoreUnavailable as exc:
        return Json({"error": str(exc)}, 503)


# ── Card corners ──


def corners_detect(get_conn, tenant_id, content_type: str, body: bytes) -> Json:
    """Upload a photo, run Claude Vision corner detection, resolve cards."""
    try:
        require_recognition(tenant_id, "corner detection")
    except IngestRefused as e:
        return Json({"error": str(e)}, e.status)
    if "multipart/form-data" not in content_type:
        return Json({"error": "Expected multipart/form-data"}, 400)

    boundary = content_type.split("boundary=")[1].strip()

    # Extract the file from multipart
    file_content = None
    original_name = None
    parts = body.split(f"--{boundary}".encode())
    for part in parts:
        if not part or part.strip() == b"--" or part.strip() == b"":
            continue
        header_end = part.find(b"\r\n\r\n")
        if header_end == -1:
            continue
        header_bytes = part[:header_end]
        data = part[header_end + 4:]
        if data.endswith(b"\r\n"):
            data = data[:-2]
        header_str = header_bytes.decode("utf-8", errors="replace")
        filename_match = re.search(r'filename="([^"]+)"', header_str)
        if not filename_match:
            continue
        original_name = filename_match.group(1)
        ext = Path(original_name).suffix.lower()
        if ext not in IMAGE_EXTENSIONS:
            continue
        file_content = data
        break

    if file_content is None:
        return Json({"error": "No image file found in upload"}, 400)

    try:
        return Json(detect_card_corners(get_conn, tenant_id, original_name, file_content))
    except IngestRefused as e:
        return Json({"error": str(e)}, e.status)


def corners_commit(get_conn, tenant_id, data: dict) -> Json:
    """Commit reviewed corner-detected cards to collection."""
    conn = get_conn()
    try:
        return Json(commit_corner_cards(conn, tenant_id, data))
    except IngestRefused as e:
        return Json({"error": str(e), **e.details}, e.status)
    finally:
        conn.close()


# ── Typed IDs and CSV import ──


def ingest_ids_resolve(get_conn, data: dict) -> Json:
    return ingest_step(get_conn, ingest.resolve_ids, data)


def ingest_ids_commit(get_conn, data: dict) -> Json:
    return ingest_step(get_conn, ingest.commit_ids, data)


def import_parse(data: dict) -> Json:
    """Parse CSV text into structured rows."""
    try:
        return Json(ingest.parse_csv(data.get("text", ""), data.get("format", "auto")))
    except ingest.IngestError as e:
        return Json({"error": str(e)}, e.status)


def import_resolve(get_conn, data: dict) -> Json:
    """Resolve parsed CSV rows using local DB."""
    return ingest_step(get_conn, ingest.resolve_csv, data)


def import_commit(get_conn, data: dict) -> Json:
    """Commit resolved CSV import cards to the collection."""
    return ingest_step(get_conn, ingest.commit_csv, data)


# ── Routes ──


async def _event_stream(request: Request, get_conn, tenant_id, image_id) -> Response:
    """Run ``ingest2_process`` in a thread of its own and relay what it writes.

    Its own thread, so the reading finishes and is saved when the reader leaves.
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()

    def put(item):
        loop.call_soon_threadsafe(queue.put_nowait, item)

    def open_stream():
        put(b"")
        return put

    def run():
        try:
            put(ingest2_process(get_conn, tenant_id, image_id, open_stream))
        except BaseException as exc:
            put(exc)

    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(run,), daemon=True).start()

    async def next_item():
        item = await queue.get()
        if isinstance(item, BaseException):
            raise item
        return item

    first = await next_item()
    if isinstance(first, Json):
        return respond(request, first)

    async def chunks():
        while (chunk := await next_item()) is not None:
            yield chunk

    return StreamingResponse(chunks(), headers={
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })


def create_router(db_path: str) -> APIRouter:
    router = APIRouter()
    get_conn = tenant_opener(db_path)

    @router.get("/api/ingest2/images")
    def images(request: Request):
        return respond(request, ingest2_images(get_conn, params(request)))

    @router.get("/api/ingest2/images/{image_id:int}")
    def image_detail(request: Request, image_id: int):
        return respond(request, ingest2_image_detail(get_conn, image_id))

    @router.get("/api/ingest2/counts")
    def counts(request: Request):
        return respond(request, ingest2_counts(get_conn))

    @router.get("/api/ingest2/usage-stats")
    def usage_stats(request: Request):
        return respond(request, ingest2_usage_stats(get_conn))

    @router.get("/api/ingest2/recent")
    def recent(request: Request):
        return respond(request, ingest2_recent(get_conn, request_tenant_id(), params(request)))

    @router.get("/api/ingest2/pending-disambiguation")
    def pending(request: Request):
        return respond(request, ingest2_pending_disambiguation(get_conn))

    @router.get("/api/ingest2/process/{image_id:int}")
    async def process(request: Request, image_id: int):
        return await _event_stream(request, get_conn, request_tenant_id(), image_id)

    @router.get("/api/ingest2/next-card")
    def next_card(request: Request):
        image_id = params(request).get("image_id", [""])[0]
        return respond(request, ingest2_next_card(get_conn, int(image_id) if image_id else None))

    def stored_image(request: Request, prefix: str, kind: str):
        # From the raw path, unquoted once: an encoded slash stays part of the name.
        name = unquote(request.scope["raw_path"].decode("latin-1")[len(prefix):])
        result = image_link(get_conn, request_tenant_id(), kind, name)
        if isinstance(result, Json):
            return respond(request, result)
        return Response(status_code=302, headers={
            "Location": result, "Cache-Control": CACHE_IMAGE_REDIRECT})

    @router.get("/api/ingest/image/{name:path}")
    def ingest_image(request: Request):
        return stored_image(request, "/api/ingest/image/", "ingest")

    @router.get("/api/source-image/{name:path}")
    def source_image(request: Request):
        return stored_image(request, "/api/source-image/", "source")

    async def multipart(request: Request, act):
        body = await request.body()
        content_type = request.headers.get("content-type", "")
        return respond(request, await run_in_threadpool(act, content_type, body))

    @router.post("/api/ingest2/upload")
    async def upload(request: Request):
        tenant_id = request_tenant_id()
        return await multipart(request, lambda content_type, body: ingest2_upload(
            get_conn, db_path, tenant_id, content_type, body))

    @router.post("/api/corners/detect")
    async def detect(request: Request):
        tenant_id = request_tenant_id()
        return await multipart(request, lambda content_type, body: corners_detect(
            get_conn, tenant_id, content_type, body))

    @router.post("/api/corners/commit")
    async def commit(request: Request):
        tenant_id = request_tenant_id()
        return await respond_to_body(request, lambda data: corners_commit(get_conn, tenant_id, data))

    @router.post("/api/ingest2/set-params")
    async def set_params(request: Request):
        return await respond_to_body(request, lambda data: ingest2_set_params(get_conn, data))

    @router.post("/api/ingest2/confirm")
    async def confirm(request: Request):
        return await respond_to_body(request, lambda data: ingest2_confirm(get_conn, data))

    @router.post("/api/ingest2/skip")
    async def skip(request: Request):
        return await respond_to_body(request, lambda data: ingest2_skip(get_conn, data))

    @router.post("/api/ingest2/correct")
    async def correct(request: Request):
        return await respond_to_body(request, lambda data: ingest2_correct(get_conn, data))

    @router.post("/api/ingest2/search-card")
    async def search_card(request: Request):
        return await respond_to_body(request, lambda data: ingest2_search_card(get_conn, data))

    @router.post("/api/ingest2/update-cards")
    async def update_cards(request: Request):
        return await respond_to_body(request, lambda data: ingest2_update_cards(get_conn, data))

    @router.post("/api/ingest2/add-card")
    async def add_card(request: Request):
        return await respond_to_body(request, lambda data: ingest2_add_card(get_conn, data))

    @router.post("/api/ingest2/remove-card")
    async def remove_card(request: Request):
        return await respond_to_body(request, lambda data: ingest2_remove_card(get_conn, data))

    @router.post("/api/ingest2/delete")
    async def delete(request: Request):
        tenant_id = request_tenant_id()
        return await respond_to_body(request, lambda data: ingest2_delete(get_conn, tenant_id, data))

    @router.post("/api/ingest2/reset")
    async def reset(request: Request):
        tenant_id = request_tenant_id()
        return await respond_to_body(
            request, lambda data: ingest2_reset(get_conn, db_path, tenant_id, data))

    @router.post("/api/ingest2/refinish")
    async def refinish(request: Request):
        return await respond_to_body(request, lambda data: ingest2_refinish(get_conn, data))

    @router.post("/api/ingest2/batch-ingest")
    async def batch_ingest(request: Request):
        return await respond_to_body(request, lambda data: ingest2_batch_ingest(get_conn, data))

    @router.post("/api/ingest-ids/resolve")
    async def ids_resolve(request: Request):
        return await respond_to_body(request, lambda data: ingest_ids_resolve(get_conn, data))

    @router.post("/api/ingest-ids/commit")
    async def ids_commit(request: Request):
        return await respond_to_body(request, lambda data: ingest_ids_commit(get_conn, data))

    @router.post("/api/import/parse")
    async def parse(request: Request):
        return await respond_to_body(request, import_parse)

    @router.post("/api/import/resolve")
    async def resolve(request: Request):
        return await respond_to_body(request, lambda data: import_resolve(get_conn, data))

    @router.post("/api/import/commit")
    async def import_commit_route(request: Request):
        return await respond_to_body(request, lambda data: import_commit(get_conn, data))

    return router
