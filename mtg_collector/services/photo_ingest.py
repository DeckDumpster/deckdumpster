"""Photo and corner ingest: one implementation per step, for the routes and /mcp.

A step takes the connection and what the page sends. ``IngestRefused`` is its
refusal.
"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from mtg_collector.services import ingest
from mtg_collector.services.recognition import (
    _can_process,
    _extract_ocr_name,
    _format_candidates,
    _has_fake_agent,
    _log_ingest,
    _md5_file,
    _narrow_candidates,
    _no_key_error,
    _process_image_background,
)
from mtg_collector.tenancy import images as image_store
from mtg_collector.tenancy.connection import tenant_db_path


def _batch_ingest_query(image_id=None):
    """Build the query + params for batch ingest image selection."""
    query = """SELECT id, md5, stored_name, disambiguated, claude_result, confirmed_finishes,
                      picked_by_person
               FROM ingest_images
               WHERE status = 'DONE'
               AND md5 NOT IN (SELECT DISTINCT image_md5 FROM ingest_lineage)"""
    params = []
    if image_id is not None:
        query += " AND id = ?"
        params.append(image_id)
    return query, params


def _local_name_search(conn, name, set_code=None, limit=20):
    """Search local DB for cards by name, return card dicts for _format_candidates."""
    from mtg_collector.db.models import CardRepository, PrintingRepository

    card_repo = CardRepository(conn)
    printing_repo = PrintingRepository(conn)

    cards = card_repo.search_cards_by_name(name, limit=limit)
    results = []
    for card in cards:
        printings = printing_repo.get_by_oracle_id(card.oracle_id)
        for p in printings:
            if set_code and p.set_code != set_code.lower():
                continue
            data = p.get_card_data()
            if data:
                # A reversible card's payload keeps oracle_id on its faces only.
                data["oracle_id"] = card.oracle_id
                results.append(data)
    return results


#: A printing as it is typed, or as its corner reads: set, number, and maybe the rarity letter.
_SET_AND_NUMBER = re.compile(r"([A-Za-z0-9]+)\s+#?([^\s#]*\d[^\s#]*)(?:\s+([A-Za-z]))?")


def _local_set_number_search(conn, query):
    """The printing a query names by set and number ("ECL 221"), as _local_name_search
    gives it, or none. The number resolves as a corner's does, rarity letter and all."""
    from mtg_collector.cli.ingest_ids import RARITY_MAP, lookup_card
    from mtg_collector.db.models import PrintingRepository, SetRepository

    named = _SET_AND_NUMBER.fullmatch(query)
    named_set = named and SetRepository(conn).get(named[1].lower())
    if not named_set:
        return []
    printing_repo = PrintingRepository(conn)
    number = named[2]
    data = lookup_card(named_set.set_code, number, number.lstrip("0") or "0",
                       RARITY_MAP.get((named[3] or "").upper()), printing_repo)
    if not data:
        return []
    data["oracle_id"] = printing_repo.get(data["id"]).oracle_id
    return [data]


def _delete_image_copies(conn, md5):
    """Delete every copy filed from an image, or none, under the copy rule.

    Returns the number deleted. Raises ValueError with the refusal.
    """
    from mtg_collector.db.models import CollectionRepository

    rows = conn.execute(
        "SELECT DISTINCT collection_id FROM ingest_lineage WHERE image_md5=?", (md5,)
    ).fetchall()
    return CollectionRepository(conn).delete_all_with_lineage(
        [r["collection_id"] for r in rows])


def _reset_ingest_image(conn, image_id, md5, now):
    """Clear all artifacts for an ingest_images row and reset it to READY_FOR_OCR.

    Deletes the ingest_cache entry, removes any previously ingested collection
    entries and lineage records, and nulls all processing columns.

    Returns the number of collection entries removed.
    Raises ValueError, having written nothing, if any copy may not be deleted.
    Does NOT commit — caller is responsible.
    """
    removed = _delete_image_copies(conn, md5)

    conn.execute("DELETE FROM ingest_cache WHERE image_md5=?", (md5,))

    conn.execute(
        """UPDATE ingest_images SET
            status='READY_FOR_OCR',
            ocr_result=NULL,
            claude_result=NULL,
            agent_trace=NULL,
            api_usage=NULL,
            scryfall_matches=NULL,
            crops=NULL,
            disambiguated=NULL,
            names_data=NULL,
            names_disambiguated=NULL,
            user_card_edits=NULL,
            confirmed_finishes=NULL,
            picked_by_person=NULL,
            error_message=NULL,
            updated_at=?
           WHERE id=?""",
        (now, image_id),
    )
    return removed


def _refinish_ingest_image(conn, image_id, md5):
    """Remove all collection entries and lineage for an image so it can be re-finished.

    Preserves all Agent identification (disambiguated, claude_result, etc.).
    Clears all confirmed_finishes entries. Sets image status to DONE.

    Raises ValueError, having written nothing, if any copy may not be deleted.
    Does NOT commit — caller is responsible.
    """
    from mtg_collector.utils import now_iso

    _delete_image_copies(conn, md5)

    # Clear all confirmed_finishes
    img = conn.execute(
        "SELECT confirmed_finishes FROM ingest_images WHERE id=?", (image_id,)
    ).fetchone()
    cleared_finishes = None
    if img and img["confirmed_finishes"]:
        finishes = json.loads(img["confirmed_finishes"])
        cleared_finishes = json.dumps([None] * len(finishes))

    conn.execute(
        "UPDATE ingest_images SET status='DONE', confirmed_finishes=?, picked_by_person=NULL,"
        " updated_at=? WHERE id=?",
        (cleared_finishes, now_iso(), image_id),
    )


class IngestRefused(ValueError):
    """An ingest step that answers no. ``status`` is what the route sends, and
    ``details`` are the facts of the refusal it sends beside the message."""

    def __init__(self, message: str, status: int = 400, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.details = details or {}


IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp")


def require_recognition(tenant_id, what):
    """Refuse, in the page's words, a caller who cannot have an image recognised."""
    if not _can_process(tenant_id):
        raise IngestRefused(_no_key_error(tenant_id, what)["error"], 503)


def submit_recognition(default_db_path, image_id, tenant_id):
    """Queue background recognition of an image in the requesting tenant's database."""
    from mtg_collector.cli import crack_pack_server as cps

    if cps._ingest_executor is not None and _can_process(tenant_id):
        cps._ingest_executor.submit(
            tenant_id, _process_image_background, tenant_db_path(default_db_path),
            image_id, tenant_id)


def add_ingest_image(conn, default_db_path, tenant_id, name, content, set_hint=None) -> dict:
    """Store one uploaded photo and queue it. Raises ImageExists for a name already held."""
    from mtg_collector.utils import now_iso

    require_recognition(tenant_id, "card identification")
    image_store.put(tenant_id, "ingest", name, content, create_only=True)
    md5 = hashlib.md5(content).hexdigest()
    ts = now_iso()
    cursor = conn.execute(
        """INSERT INTO ingest_images (filename, stored_name, md5, status, set_hint, created_at, updated_at)
           VALUES (?, ?, ?, 'READY_FOR_OCR', ?, ?, ?)""",
        (name, name, md5, set_hint, ts, ts),
    )
    image_id = cursor.lastrowid
    conn.commit()
    _log_ingest(f"Upload2: {name} (ID={image_id}, MD5={md5})")
    submit_recognition(default_db_path, image_id, tenant_id)
    return {"id": image_id, "filename": name, "stored_name": name, "md5": md5}


def find_ingest_image(conn, image_id) -> dict | None:
    row = conn.execute("SELECT * FROM ingest_images WHERE id = ?", (image_id,)).fetchone()
    return dict(row) if row else None


def load_ingest_image(conn, image_id) -> dict:
    img = find_ingest_image(conn, image_id)
    if img is None:
        raise IngestRefused("Image not found", 404)
    return img


def update_ingest_image(conn, image_id, **updates):
    """Update columns on an ingest_images row, and commit."""
    from mtg_collector.utils import now_iso

    updates["updated_at"] = now_iso()
    set_clauses = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [image_id]
    conn.execute(f"UPDATE ingest_images SET {set_clauses} WHERE id = ?", values)
    conn.commit()


def _photo_url(stored_name) -> str:
    """The path that serves a stored photo to its owner."""
    return f"/api/ingest/image/{quote(stored_name)}"


def _card_confidence(fragments, card) -> float | None:
    """How sure OCR was of the least certain text the card was read from."""
    return min((fragments[i]["confidence"] for i in card.get("fragment_indices", [])
                if i < len(fragments)), default=None)


def _picked_by_person(img, card_idx) -> bool:
    flags = _json_list(img, "picked_by_person")
    return card_idx < len(flags) and bool(flags[card_idx])


def _person_flags(img, card_idx, by_person) -> str:
    """The stored who-picked column with one card's entry set."""
    flags = _json_list(img, "picked_by_person")
    flags += [False] * (card_idx + 1 - len(flags))
    flags[card_idx] = by_person
    return json.dumps(flags)


def _no_card_found(img) -> bool:
    """Whether the reading ended reporting no card, and nobody has decided the photo since."""
    if img["claude_result"] is None or _json_list(img, "claude_result"):
        return False
    return not any(
        choice in ("skipped", "already_ingested") or _picked_by_person(img, idx)
        for idx, choice in enumerate(_json_list(img, "disambiguated")))


def _card_state(img, card_idx, choice, filed) -> tuple[str, str | None, str | None]:
    """A card slot's state, the printing it has, and who picked that: recognition or a person."""
    # Copies are looked up by the image's bytes, so a second upload of them
    # would find the first one's.
    if choice == "already_ingested":
        return choice, None, None
    who = "person" if _picked_by_person(img, card_idx) else "recognition"
    if filed is not None:
        return "filed", filed["printing_id"], who
    if choice is None:
        return "pending", None, None
    if choice == "skipped":
        return choice, None, None
    return "chosen", choice, who


def _filed_copies(conn, md5) -> dict:
    """The copies filed from an image's bytes, by card slot."""
    return {
        row["card_index"]: row
        for row in conn.execute(
            """SELECT il.card_index, c.id, c.printing_id, c.finish
               FROM ingest_lineage il JOIN collection c ON c.id = il.collection_id
               WHERE il.image_md5 = ? ORDER BY c.id""",
            (md5,),
        ).fetchall()
    }


def recent_ingest_images(conn, tenant_id, image_id=None) -> list[dict]:
    """The Review page's list: every image not yet in the collection."""
    can_process = _can_process(tenant_id)
    where = ("WHERE (status NOT IN ('INGESTED', 'DONE')"
             " OR (status = 'DONE' AND md5 NOT IN (SELECT DISTINCT image_md5 FROM ingest_lineage)))")
    args = []
    if image_id is not None:
        where += " AND id = ?"
        args.append(int(image_id))
    rows = conn.execute(
        f"""SELECT id, filename, stored_name, md5, status, error_message,
                  ocr_result, claude_result, scryfall_matches, disambiguated,
                  confirmed_finishes, picked_by_person, crops, created_at, updated_at
           FROM ingest_images
           {where}
           ORDER BY id DESC""",
        args,
    ).fetchall()

    # Build lookup of confirmed finishes: prefer image record, fall back to lineage
    confirmed_finishes = {}  # (md5, card_index) → finish
    for r in rows:
        d = dict(r)
        md5_val = d.get("md5") or d.get("stored_name", "")
        # First: image record's confirmed_finishes column
        img_finishes = json.loads(d["confirmed_finishes"]) if d.get("confirmed_finishes") else []
        for idx, f in enumerate(img_finishes):
            if f is not None:
                confirmed_finishes[(md5_val, idx)] = f
        # Second: lineage → collection (fills gaps)
        lineage_rows = conn.execute(
            """SELECT il.card_index, c.finish
               FROM ingest_lineage il
               JOIN collection c ON c.id = il.collection_id
               WHERE il.image_md5 = ?""",
            (md5_val,),
        ).fetchall()
        for lr in lineage_rows:
            key = (md5_val, lr["card_index"])
            if key not in confirmed_finishes:
                confirmed_finishes[key] = lr["finish"]

    result = []
    for r in rows:
        d = dict(r)
        md5_val = d.get("md5") or d.get("stored_name", "")
        # Compute card counts
        claude_result = json.loads(d["claude_result"]) if d.get("claude_result") else []
        disambiguated = json.loads(d["disambiguated"]) if d.get("disambiguated") else []
        total_cards = len(disambiguated) if disambiguated else len(claude_result)
        done_count = sum(1 for s in disambiguated if s is not None) if disambiguated else 0
        pending_count = total_cards - done_count

        # Compute border_status
        status = d["status"]
        if status == "READY_FOR_OCR" and not can_process:
            border_status = "recognition_off"
        elif status in ("READY_FOR_OCR", "PROCESSING"):
            border_status = "processing"
        elif status == "ERROR":
            border_status = "error"
        elif status == "DONE":
            border_status = "done"
        elif status == "READY_FOR_DISAMBIGUATION":
            border_status = "needs_disambiguation"
        else:
            border_status = "processing"

        # Extract card summaries — use confirmed scryfall name when
        # available so corrections are reflected on the recent page.
        scryfall_matches = json.loads(d["scryfall_matches"]) if d.get("scryfall_matches") else []
        ocr_fragments = json.loads(d["ocr_result"]) if d.get("ocr_result") else []
        crops = _json_list(d, "crops")
        cards_summary = []
        filed = _filed_copies(conn, md5_val)
        # A person can decide a photo recognition read no card in: that slot is a card too.
        slots = max((i + 1 for i, s in enumerate(disambiguated) if s is not None), default=0)
        for idx in range(max(len(claude_result), slots)):
            card = claude_result[idx] if idx < len(claude_result) else {}
            sid = disambiguated[idx] if idx < len(disambiguated) else None
            resolved = None
            if sid and sid != "skipped" and idx < len(scryfall_matches):
                resolved = next((c for c in scryfall_matches[idx] if (c.get("printing_id") or c.get("scryfall_id")) == sid), None)
            if resolved:
                # Use confirmed finish from collection if available
                coll_finish = confirmed_finishes.get((md5_val, idx))
                if not coll_finish:
                    finishes = resolved.get("finishes", [])
                    coll_finish = finishes[0] if finishes else "nonfoil"
                entry = {
                    "name": resolved.get("name", card.get("name", "")),
                    "set_code": (resolved.get("set_code") or card.get("set_code") or "").upper(),
                    "collector_number": resolved.get("collector_number", ""),
                    "finish": coll_finish,
                    "image_uri": resolved.get("image_uri") or "",
                }
            else:
                # Use top candidate for set_code/finish when available
                top = scryfall_matches[idx][0] if idx < len(scryfall_matches) and scryfall_matches[idx] else {}
                top_finishes = top.get("finishes", [])
                entry = {
                    "name": card.get("name", ""),
                    "set_code": (card.get("set_code") or top.get("set_code") or "").upper(),
                    "collector_number": card.get("collector_number") or top.get("collector_number", ""),
                    "finish": top_finishes[0] if top_finishes else "nonfoil",
                    "image_uri": top.get("image_uri") or "",
                }
            # OCR name: topmost fragments for this card, merging nearby bboxes
            entry["ocr_name"] = _extract_ocr_name(ocr_fragments, card.get("fragment_indices", []))
            entry["claude_name"] = card.get("name", "")
            entry["crop"] = crops[idx] if idx < len(crops) else None
            entry["confidence"] = _card_confidence(ocr_fragments, card)
            entry["notes"] = card.get("notes", "")
            entry["state"], entry["printing_id"], entry["picked_by"] = _card_state(
                d, idx, sid, filed.get(idx))

            # Every candidate, those that agree with what was read first.
            candidates = scryfall_matches[idx] if idx < len(scryfall_matches) else []
            agreeing = _narrow_candidates(candidates, card)
            entry["candidates"] = agreeing + [c for c in candidates if c not in agreeing]

            cards_summary.append(entry)

        crop = crops[0] if crops else None

        result.append({
            "id": d["id"],
            "filename": d["filename"],
            "stored_name": d["stored_name"],
            "md5": md5_val,
            "image_url": _photo_url(d["stored_name"]),
            "status": status,
            "border_status": border_status,
            "error_message": d["error_message"],
            "no_card_found": _no_card_found(d),
            "total_cards": total_cards,
            "done_count": done_count,
            "pending_count": pending_count,
            "cards": cards_summary,
            "crop": crop,
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        })
    return result


def pending_disambiguation(conn) -> list[dict]:
    """Every undecided card across all images."""
    rows = conn.execute(
        """SELECT id, filename, stored_name, ocr_result, claude_result, scryfall_matches,
                  crops, disambiguated
           FROM ingest_images
           WHERE status = 'READY_FOR_DISAMBIGUATION'
           ORDER BY id""",
    ).fetchall()

    pending = []
    for r in rows:
        d = dict(r)
        claude_result = json.loads(d["claude_result"]) if d.get("claude_result") else []
        scryfall_matches = json.loads(d["scryfall_matches"]) if d.get("scryfall_matches") else []
        crops = json.loads(d["crops"]) if d.get("crops") else []
        disambiguated = json.loads(d["disambiguated"]) if d.get("disambiguated") else []
        fragments = _json_list(d, "ocr_result")

        for card_idx, status in enumerate(disambiguated):
            if status is not None:
                continue
            card_info = claude_result[card_idx] if card_idx < len(claude_result) else {}
            pending.append({
                "image_id": d["id"],
                "card_idx": card_idx,
                "image_filename": d["stored_name"],
                "image_url": _photo_url(d["stored_name"]),
                "confidence": _card_confidence(fragments, card_info),
                "card_info": card_info,
                "candidates": scryfall_matches[card_idx] if card_idx < len(scryfall_matches) else [],
                "crop": crops[card_idx] if card_idx < len(crops) else None,
            })
    return pending


def _json_list(img, column) -> list:
    return json.loads(img[column]) if img.get(column) else []


def photo_view(conn, image_id) -> dict:
    """One image's state and its recognised cards, each with candidates and confidence."""
    img = load_ingest_image(conn, image_id)
    claude_cards = _json_list(img, "claude_result")
    matches = _json_list(img, "scryfall_matches")
    disambiguated = _json_list(img, "disambiguated")
    finishes = _json_list(img, "confirmed_finishes")
    fragments = _json_list(img, "ocr_result")
    crops = _json_list(img, "crops")
    filed = _filed_copies(conn, img["md5"])

    cards = []
    # A card is a slot the pages can decide; recognition may report more than it opens.
    for idx, choice in enumerate(disambiguated):
        card = claude_cards[idx] if idx < len(claude_cards) else {}
        copy = filed.get(idx)
        state, printing_id, picked_by = _card_state(img, idx, choice, copy)
        finish = None
        if state == "already_ingested":
            copy = None
        elif state == "filed":
            finish = copy["finish"]
        elif state == "chosen":
            finish = finishes[idx] if idx < len(finishes) else None
        indices = [i for i in card.get("fragment_indices", []) if i < len(fragments)]
        cards.append({
            "card_idx": idx,
            "name": card.get("name", ""),
            "ocr_name": _extract_ocr_name(fragments, indices),
            "confidence": _card_confidence(fragments, card),
            "crop": crops[idx] if idx < len(crops) else None,
            "notes": card.get("notes", ""),
            "state": state,
            "printing_id": printing_id,
            "picked_by": picked_by,
            "finish": finish,
            "copy_id": None if copy is None else copy["id"],
            "candidates": matches[idx] if idx < len(matches) else [],
        })
    return {
        "id": img["id"],
        "filename": img["filename"],
        "status": img["status"],
        "error": img["error_message"],
        "no_card_found": _no_card_found(img),
        "set_hint": img["set_hint"],
        "image_url": _photo_url(img["stored_name"]),
        "cards": cards,
    }


def _cached_printing(conn, printing_id):
    from mtg_collector.db.models import PrintingRepository

    printing = PrintingRepository(conn).get(printing_id)
    if not printing:
        raise IngestRefused(f"Printing {printing_id} not in local cache", 404)
    return printing


def _keep_chosen_candidate(matches, card_idx, printing):
    """The chosen printing stays among the card's candidates, where the pages look it up."""
    # A card recognition found nothing for has no slot until a printing is picked.
    while len(matches) <= card_idx:
        matches.append([])
    held = {c.get("printing_id") or c.get("scryfall_id") for c in matches[card_idx]}
    card_data = printing.get_card_data()
    if printing.printing_id not in held and card_data:
        matches[card_idx] = _format_candidates([card_data]) + matches[card_idx]


def confirm_card(conn, image_id, card_idx, printing_id, finish="nonfoil") -> dict:
    """Confirm a candidate: update disambiguated + confirmed_finishes.

    Does NOT create a collection entry — that belongs to file_ingest_images.
    """
    img = load_ingest_image(conn, image_id)
    printing = _cached_printing(conn, printing_id)

    disambiguated = _json_list(img, "disambiguated")
    while len(disambiguated) <= card_idx:
        disambiguated.append(None)
    disambiguated[card_idx] = printing_id

    confirmed_finishes = _json_list(img, "confirmed_finishes")
    while len(confirmed_finishes) <= card_idx:
        confirmed_finishes.append(None)
    confirmed_finishes[card_idx] = finish

    matches = _json_list(img, "scryfall_matches")
    _keep_chosen_candidate(matches, card_idx, printing)

    update_ingest_image(
        conn, image_id, disambiguated=json.dumps(disambiguated),
        confirmed_finishes=json.dumps(confirmed_finishes),
        scryfall_matches=json.dumps(matches),
        # A person's decision stands in place of whatever the reading came to.
        picked_by_person=_person_flags(img, card_idx, True), error_message=None)

    # Check if all cards done
    if all(d is not None for d in disambiguated):
        update_ingest_image(conn, image_id, status="DONE")

    name = printing.raw_json and json.loads(printing.raw_json).get("name", "???") or "???"
    set_code = printing.set_code
    cn = printing.collector_number
    _log_ingest(f"Confirmed: {name} ({set_code.upper()} #{cn})")
    return {"ok": True, "name": name, "set_code": set_code, "collector_number": cn}


def skip_card(conn, image_id, card_idx):
    img = load_ingest_image(conn, image_id)
    disambiguated = _json_list(img, "disambiguated")
    # A failed reading left no slot; the skip makes one, or it would be lost.
    disambiguated += [None] * (card_idx + 1 - len(disambiguated))
    disambiguated[card_idx] = "skipped"
    update_ingest_image(
        conn, image_id, disambiguated=json.dumps(disambiguated),
        picked_by_person=_person_flags(img, card_idx, False), error_message=None)

    if all(d is not None for d in disambiguated):
        update_ingest_image(conn, image_id, status="DONE")


def correct_card(conn, image_id, card_idx, printing_id, finish="nonfoil") -> dict:
    """Correct a mis-identified card: swap collection entry.

    If no collection entry exists yet (pre-batch-ingest), just update
    the image metadata (disambiguated + confirmed_finishes).
    """
    from mtg_collector.db.models import CollectionEntry, CollectionRepository

    img = load_ingest_image(conn, image_id)
    printing = _cached_printing(conn, printing_id)
    md5 = img["md5"]

    # Update disambiguated + confirmed_finishes on the image record
    disambiguated = _json_list(img, "disambiguated")
    if card_idx < len(disambiguated):
        disambiguated[card_idx] = printing_id
    confirmed_finishes = _json_list(img, "confirmed_finishes")
    while len(confirmed_finishes) < len(disambiguated):
        confirmed_finishes.append(None)
    if card_idx < len(confirmed_finishes):
        confirmed_finishes[card_idx] = finish

    # Ensure corrected card is in scryfall_matches so recent detail can display it
    scryfall_matches = _json_list(img, "scryfall_matches")
    _keep_chosen_candidate(scryfall_matches, card_idx, printing)

    card_data = printing.get_card_data()
    name = card_data.get("name", "???") if card_data else "???"
    set_code = printing.set_code

    # Find existing ingest_lineage entry for this image+card_idx
    lineage = conn.execute(
        "SELECT collection_id FROM ingest_lineage WHERE image_md5 = ? AND card_index = ?",
        (md5, card_idx),
    ).fetchone()

    entry_id = None
    if lineage:
        # Has collection entry — swap it
        old_collection_id = lineage["collection_id"]
        collection_repo = CollectionRepository(conn)
        try:
            collection_repo.check_deletable(old_collection_id)
        except ValueError as e:
            raise IngestRefused(str(e)) from None

        entry = CollectionEntry(
            id=None,
            printing_id=printing_id,
            finish=finish,
            condition="Near Mint",
            source="ocr_ingest",
        )
        entry_id = collection_repo.add(entry)

        conn.execute(
            "UPDATE ingest_lineage SET collection_id = ? WHERE image_md5 = ? AND card_index = ?",
            (entry_id, md5, card_idx),
        )
        collection_repo.delete_with_lineage(old_collection_id)
        _log_ingest(f"Corrected: {name} ({set_code.upper()}) -> collection ID {entry_id} (replaced {old_collection_id})")

    decided = {}
    if card_idx < len(disambiguated):
        decided = {"picked_by_person": _person_flags(img, card_idx, True), "error_message": None}
    update_ingest_image(
        conn, image_id,
        disambiguated=json.dumps(disambiguated),
        confirmed_finishes=json.dumps(confirmed_finishes),
        scryfall_matches=json.dumps(scryfall_matches),
        **decided,
    )

    # Check if all cards done
    if all(d is not None for d in disambiguated):
        update_ingest_image(conn, image_id, status="DONE")

    conn.commit()
    return {"ok": True, "entry_id": entry_id, "name": name, "set_code": set_code}


def reset_image(conn, default_db_path, tenant_id, image_id):
    """Clear an image's artifacts and copies, and queue it to be recognised again."""
    from mtg_collector.utils import now_iso

    # Refused before the copies are removed: without a key nothing would re-identify them.
    require_recognition(tenant_id, "card identification")
    img = load_ingest_image(conn, image_id)
    try:
        _reset_ingest_image(conn, image_id, img["md5"], now_iso())
    except ValueError as e:
        raise IngestRefused(str(e)) from None
    conn.commit()
    _log_ingest(f"Reset image {image_id}: {img['filename']} — requeued for processing")
    submit_recognition(default_db_path, image_id, tenant_id)


def refinish_image(conn, image_id):
    """Remove an image's copies so their finishes can be chosen again."""
    img = load_ingest_image(conn, image_id)
    try:
        _refinish_ingest_image(conn, image_id, img["md5"])
    except ValueError as e:
        raise IngestRefused(str(e)) from None
    conn.commit()
    _log_ingest(f"Refinish image {image_id}: {img['filename']}")


def delete_image(conn, tenant_id, image_id):
    """Delete an image and its file."""
    img = load_ingest_image(conn, image_id)
    image_store.delete(tenant_id, "ingest", img["stored_name"])
    conn.execute("DELETE FROM ingest_images WHERE id = ?", (image_id,))
    conn.commit()
    _log_ingest(f"Deleted image {image_id}: {img['filename']}")


def file_ingest_images(
        conn, image_id=None, assign_target="", assign_zone=None) -> tuple[int, list[int]]:
    """File the one named DONE image, or every DONE image's person-confirmed cards.

    A named image gets a copy per card with a printing and is marked INGESTED.
    With none named, a card only recognition picked gets no copy, and an image is
    marked INGESTED only if a copy was added or it was filed from an earlier upload.

    Returns the number of images processed and the ids of the copies added.
    """
    from mtg_collector.db.models import (
        CollectionEntry,
        CollectionRepository,
        PrintingRepository,
    )
    from mtg_collector.utils import now_iso

    try:
        destination = ingest.assign_destination(
            conn, {"assign_target": assign_target, "assign_zone": assign_zone})
    except ingest.IngestError as e:
        raise IngestRefused(str(e), e.status) from None
    rows = conn.execute(*_batch_ingest_query(image_id)).fetchall()

    printing_repo = PrintingRepository(conn)
    collection_repo = CollectionRepository(conn)
    count = 0
    batch_collection_ids = []

    for row in rows:
        img = dict(row)
        disambiguated = json.loads(img["disambiguated"]) if img.get("disambiguated") else []

        added = 0
        for card_idx, sid in enumerate(disambiguated):
            if not sid or sid in ("skipped", "already_ingested"):
                continue
            if image_id is None and not _picked_by_person(img, card_idx):
                continue
            # Check if already has a lineage entry (already confirmed)
            existing = conn.execute(
                "SELECT 1 FROM ingest_lineage WHERE image_md5 = ? AND card_index = ?",
                (img["md5"], card_idx),
            ).fetchone()
            if existing:
                continue
            # Create collection entry
            printing = printing_repo.get(sid)
            if not printing:
                continue
            confirmed = json.loads(img["confirmed_finishes"]) if img.get("confirmed_finishes") else []
            finish = None
            if card_idx < len(confirmed) and confirmed[card_idx]:
                finish = confirmed[card_idx]
            if not finish:
                finishes = json.loads(printing.raw_json).get("finishes", ["nonfoil"]) if printing.raw_json else ["nonfoil"]
                finish = finishes[0] if finishes else "nonfoil"
            entry = CollectionEntry(
                id=None,
                printing_id=sid,
                finish=finish,
                condition="Near Mint",
                source="ocr_ingest",
            )
            entry_id = collection_repo.add(entry)
            batch_collection_ids.append(entry_id)
            added += 1
            conn.execute(
                """INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (entry_id, img["md5"], img["stored_name"], card_idx, now_iso()),
            )

        if image_id is None and not added and "already_ingested" not in disambiguated:
            continue
        conn.execute(
            "UPDATE ingest_images SET status = 'INGESTED' WHERE id = ?",
            (img["id"],),
        )
        count += 1

    conn.commit()

    ingest.assign_copies(conn, destination, batch_collection_ids)
    _log_ingest(f"Batch ingest: processed {count} image(s)")
    return count, batch_collection_ids


def _read_corners(image_path, tenant_id):
    """Read the corners in a photo: the fake agent when it is configured, else Claude."""
    from mtg_collector.services import fake_agent
    from mtg_collector.services.claude import ClaudeVision
    from mtg_collector.tenancy.apikey import tenant_api_key

    if _has_fake_agent():
        return fake_agent.read_card_corners(image_path)
    return ClaudeVision(api_key=tenant_api_key(tenant_id)).read_card_corners(image_path)


def detect_card_corners(connect, tenant_id, original_name, file_content) -> dict:
    """Store a photo of card corners, read them, and resolve each against the local DB."""
    from mtg_collector.cli.ingest_ids import RARITY_MAP, lookup_card
    from mtg_collector.db.models import PrintingRepository, SetRepository
    from mtg_collector.db.schema import init_db

    require_recognition(tenant_id, "corner detection")
    # Timestamped for a reader, and unique: two photos in one second are two objects.
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    ext = Path(original_name).suffix.lower()
    stored_name = f"corners_{ts}_{uuid.uuid4().hex[:8]}{ext}"
    image_store.put(tenant_id, "ingest", stored_name, file_content)
    image_key = stored_name

    _log_ingest(f"Corner detect: saved {original_name} as {stored_name}")

    # Run Claude Vision corner detection
    try:
        with image_store.open_temp(tenant_id, "ingest", stored_name) as local:
            detections, skipped = _read_corners(str(local), tenant_id)
    except Exception as e:
        raise IngestRefused(f"Claude Vision error: {e}", 500) from e

    if not detections and not skipped:
        return {"cards": [], "skipped": [], "unresolved": [],
                "errors": ["No card corners detected"], "image_key": image_key}

    def unresolved_entry(corner, reason):
        return {
            "corner_idx": corner["corner_idx"],
            "box": corner["box"],
            **{key: corner["raw"].get(key) for key in ("rarity", "collector_number", "set", "foil")},
            "reason": reason,
        }

    unresolved = [unresolved_entry(c, "incomplete") for c in skipped]

    # Resolve each detection using local DB
    conn = connect()
    init_db(conn)

    set_repo = SetRepository(conn)
    printing_repo = PrintingRepository(conn)

    # Normalize set codes
    unique_sets = {}
    errors = []
    for d in detections:
        raw = d["set"]
        if raw.lower() not in unique_sets:
            normalized = set_repo.normalize_code(raw)
            if not normalized:
                errors.append(f"Unknown set code: {raw} (run `mtg cache all` to populate)")
                continue
            unique_sets[raw.lower()] = normalized

    # Resolve cards
    resolved_cards = []
    for d in detections:
        raw_set = d["set"]
        if raw_set.lower() not in unique_sets:
            unresolved.append(unresolved_entry(d, "unknown_set"))
            continue
        set_code = unique_sets[raw_set.lower()]

        cn_raw = d["collector_number"]
        cn_stripped = cn_raw.lstrip("0") or "0"

        rarity_code = d.get("rarity", "C")
        if rarity_code not in RARITY_MAP:
            rarity_code = "C"
        rarity_expected = RARITY_MAP[rarity_code]

        card_data = lookup_card(set_code, cn_raw, cn_stripped, rarity_expected, printing_repo)
        if not card_data:
            reason = "token_not_found" if rarity_expected == "token" else "card_not_found"
            unresolved.append(unresolved_entry(d, reason))
            if rarity_expected == "token":
                errors.append(f"Token not found: {rarity_code} {cn_raw} in t{set_code} (run `mtg cache all` to refresh token data)")
            else:
                errors.append(f"Card not found: {rarity_code} {cn_raw} {set_code.upper()} (run `mtg cache all` to populate)")
            continue

        # Extract image URI
        image_uri = None
        if "image_uris" in card_data:
            image_uri = card_data["image_uris"].get("normal") or card_data["image_uris"].get("small")
        elif "card_faces" in card_data and card_data["card_faces"]:
            face = card_data["card_faces"][0]
            if "image_uris" in face:
                image_uri = face["image_uris"].get("normal") or face["image_uris"].get("small")

        resolved_cards.append({
            "printing_id": card_data["id"],
            "name": card_data.get("name", "Unknown"),
            "layout": card_data.get("layout"),
            "image_uri": image_uri,
            "set_code": set_code,
            "collector_number": card_data.get("collector_number", cn_raw),
            "rarity": card_data.get("rarity", rarity_expected),
            "foil": d.get("foil", False),
            "condition": "Near Mint",
            "corner_idx": d["corner_idx"],
            "box": d["box"],
        })

    # Check for Jumpstart face card (rarity "F") and look up deck theme
    jumpstart_info = None
    for d in detections:
        if d.get("rarity") == "F":
            raw_set = d["set"]
            if raw_set.lower() in unique_sets:
                js_set = unique_sets[raw_set.lower()]
                js_cn_raw = d["collector_number"]
                js_cn_stripped = js_cn_raw.lstrip("0") or "0"
                row = conn.execute(
                    """SELECT spc.source_name, sp.set_code, sp.name
                       FROM printings p
                       JOIN mtgjson_uuid_map um ON p.set_code = um.set_code AND p.collector_number = um.collector_number
                       JOIN sealed_product_cards spc ON um.uuid = spc.mtgjson_uuid
                       JOIN sealed_products sp ON spc.sealed_product_uuid = sp.uuid
                       WHERE p.set_code = ? AND p.collector_number IN (?, ?)
                         AND spc.source_type = 'deck' AND spc.source_name IS NOT NULL
                       LIMIT 1""",
                    (js_set, js_cn_raw, js_cn_stripped),
                ).fetchone()
                if row:
                    jumpstart_info = {
                        "set_code": row[1],
                        "theme": row[0],
                        "product_name": row[2],
                    }
            break  # first F card wins

    conn.close()

    _log_ingest(f"Corner detect: {len(resolved_cards)} resolved, {len(skipped)} skipped, {len(errors)} errors")

    result = {
        "cards": resolved_cards,
        "skipped": [c["raw"] for c in skipped],
        "unresolved": sorted(unresolved, key=lambda u: u["corner_idx"]),
        "errors": errors,
        "image_key": image_key,
    }
    if jumpstart_info:
        result["jumpstart"] = jumpstart_info
    return result


#: Where a corner commit may put its copies, besides the collection.
_CORNER_DESTINATIONS = ("deck_id", "binder_id", "box_id", "cube_id")


def _corner_destination(conn, data):
    """What puts the new copies where ``data`` names, or None for the collection
    alone. Refuses a second destination and one that does not exist."""
    from mtg_collector.db.models import (
        BinderRepository,
        BoxRepository,
        CubeRepository,
        DeckRepository,
    )

    given = [key for key in _CORNER_DESTINATIONS if data.get(key) is not None]
    if not given:
        return None
    if len(given) > 1:
        raise IngestRefused(f"give at most one destination, not {' and '.join(given)}")
    [key] = given
    container_id = int(data[key])
    zone = data.get("deck_zone", "mainboard")
    decks, binders = DeckRepository(conn), BinderRepository(conn)
    boxes, cubes = BoxRepository(conn), CubeRepository(conn)
    repo, add = {
        "deck_id": (decks, lambda ids: decks.add_cards(container_id, ids, zone=zone)),
        "binder_id": (binders, lambda ids: binders.add_cards(container_id, ids)),
        "box_id": (boxes, lambda ids: boxes.add_cards(container_id, ids)),
        "cube_id": (cubes, lambda ids: cubes.hold_copies(container_id, ids)),
    }[key]
    if repo.get(container_id) is None:
        raise IngestRefused(f"{key.removesuffix('_id')} not found", 404)
    return add


def commit_corner_cards(conn, tenant_id, data) -> dict:
    """Commit reviewed corner-detected cards to collection, and commit the connection."""
    from mtg_collector.db.models import (
        Batch,
        BatchRepository,
        CollectionEntry,
        CollectionRepository,
        PrintingRepository,
    )
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import (
        normalize_condition,
        normalize_finish,
        now_iso,
        store_source_image,
    )

    image_key = data.get("image_key")
    cards = data.get("cards", [])
    batch_uuid = data.get("batch_uuid")
    deck_id = data.get("deck_id")
    deck_zone = data.get("deck_zone", "mainboard")

    if not cards:
        raise IngestRefused("No cards to commit")

    try:
        init_db(conn)

        place = _corner_destination(conn, data)

        # Every card is resolved before anything is written.
        printing_repo = PrintingRepository(conn)
        printings = []
        for i, card in enumerate(cards):
            printing_id = card.get("printing_id")
            printing = printing_repo.get(printing_id) if printing_id else None
            if printing is None:
                raise IngestRefused(
                    f"unknown printing_id {printing_id!r} at card_index {i}",
                    details={"card_index": i, "printing_id": printing_id})
            printings.append(printing)

        collection_repo = CollectionRepository(conn)
        batch_repo = BatchRepository(conn)

        # Look up or create batch by UUID
        batch_id = None
        if batch_uuid:
            existing = batch_repo.get_by_uuid(batch_uuid)
            if existing:
                batch_id = existing["id"]
            else:
                batch_id = batch_repo.create(Batch(
                    id=None,
                    batch_uuid=batch_uuid,
                    batch_type="corner",
                    deck_id=deck_id if deck_id else None,
                    deck_zone=deck_zone if deck_id else None,
                ))

        # Store source image permanently if image_key provided
        source_image = None
        md5 = ""
        if image_key:
            try:
                with image_store.open_temp(tenant_id, "ingest", image_key) as local:
                    md5 = _md5_file(str(local))
                    source_image = store_source_image(tenant_id, local, image_key)
            except (image_store.ImageMissing, ValueError):
                raise IngestRefused(f"image {image_key!r} not found", 404) from None

        added = []
        entry_ids = []
        for i, (card, printing) in enumerate(zip(cards, printings)):
            printing_id = printing.printing_id
            foil = card.get("foil", False)
            finish = normalize_finish("foil" if foil else "nonfoil")
            condition = normalize_condition(card.get("condition", "Near Mint"))

            entry = CollectionEntry(
                id=None,
                printing_id=printing_id,
                finish=finish,
                condition=condition,
                source="corner_ingest",
                source_image=source_image,
                batch_id=batch_id,
            )
            entry_id = collection_repo.add(entry)
            entry_ids.append(entry_id)

            # Insert lineage record with batch_id
            conn.execute(
                """INSERT INTO ingest_lineage (collection_id, image_md5, image_path, card_index, batch_id, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (entry_id, md5, image_key or "", i, batch_id, now_iso()),
            )

            name = "???"
            if printing.raw_json:
                name = json.loads(printing.raw_json).get("name", "???")

            added.append({
                "entry_id": entry_id,
                "name": name,
                "printing_id": printing_id,
            })

            _log_ingest(f"Corner commit: {name} ({printing.set_code.upper()} #{printing.collector_number}) -> collection ID {entry_id}")

        # Update batch card count
        if batch_id and entry_ids:
            batch_repo.increment_card_count(batch_id, len(entry_ids))

        if place:
            try:
                place(entry_ids)
            except ValueError as e:
                raise IngestRefused(str(e), 409) from None

        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"added": added, "batch_id": batch_id}
