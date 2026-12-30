"""Reading a photo of cards: OCR, then the agent, then the printings it could be.

The upload routes, the /mcp tools, the background workers and startup recovery
all run a photo through here. The worker pool and the shared database path are
the server's, set by its ``run``.
"""

import hashlib
import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone

from mtg_collector.db.connection import open_connection
from mtg_collector.tenancy import images as image_store
from mtg_collector.tenancy.connection import require_tenant


def _md5_file(filepath: str) -> str:
    h = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _compute_card_crop(fragments, indices, image_w=None, image_h=None):
    """Compute union bounding box of fragment indices with 10% buffer, constrained to 63:88."""
    if not indices:
        return None
    xs, ys, xws, yhs = [], [], [], []
    for i in indices:
        if i < len(fragments):
            b = fragments[i]["bbox"]
            xs.append(b["x"])
            ys.append(b["y"])
            xws.append(b["x"] + b["w"])
            yhs.append(b["y"] + b["h"])
    if not xs:
        return None
    x1, y1 = min(xs), min(ys)
    x2, y2 = max(xws), max(yhs)
    w, h = x2 - x1, y2 - y1
    # Add 10% buffer
    bx, by = w * 0.1, h * 0.1
    x1 -= bx
    y1 -= by
    w += 2 * bx
    h += 2 * by
    # Constrain to 63:88 aspect ratio
    target_ratio = 63 / 88
    current_ratio = w / h if h > 0 else target_ratio
    if current_ratio > target_ratio:
        # Too wide, increase height
        new_h = w / target_ratio
        y1 -= (new_h - h) / 2
        h = new_h
    else:
        # Too tall, increase width
        new_w = h * target_ratio
        x1 -= (new_w - w) / 2
        w = new_w
    # Clamp to image bounds
    if image_w and image_h:
        x1 = max(0, x1)
        y1 = max(0, y1)
        if x1 + w > image_w:
            w = image_w - x1
        if y1 + h > image_h:
            h = image_h - y1
    return {"x": round(x1), "y": round(y1), "w": round(w), "h": round(h)}


def _merge_overlapping_cards(claude_cards, ocr_fragments):
    """Merge Claude-identified cards whose fragment bounding boxes heavily overlap.

    Sometimes Claude splits fragments from a single card into two objects (e.g. a
    full card + a ghost card with just the artist name from the bottom corner).
    This detects when one card's fragment bbox is mostly contained in another's
    and merges the smaller into the larger, combining fragment_indices and filling
    in any fields the larger card was missing.
    """
    if len(claude_cards) <= 1:
        return claude_cards

    def _fragment_bbox(card):
        """Compute raw union bbox of a card's fragment indices (no buffer)."""
        indices = card.get("fragment_indices", [])
        if not indices:
            return None
        xs, ys, xws, yhs = [], [], [], []
        for i in indices:
            if i < len(ocr_fragments):
                b = ocr_fragments[i]["bbox"]
                xs.append(b["x"])
                ys.append(b["y"])
                xws.append(b["x"] + b["w"])
                yhs.append(b["y"] + b["h"])
        if not xs:
            return None
        return (min(xs), min(ys), max(xws), max(yhs))

    def _overlap_fraction(inner, outer):
        """What fraction of inner's area is contained within outer?"""
        ix1, iy1, ix2, iy2 = inner
        ox1, oy1, ox2, oy2 = outer
        # Intersection
        xx1 = max(ix1, ox1)
        yy1 = max(iy1, oy1)
        xx2 = min(ix2, ox2)
        yy2 = min(iy2, oy2)
        if xx2 <= xx1 or yy2 <= yy1:
            return 0.0
        intersection = (xx2 - xx1) * (yy2 - yy1)
        inner_area = (ix2 - ix1) * (iy2 - iy1)
        return intersection / inner_area if inner_area > 0 else 0.0

    def _fields_conflict(a, b):
        """Check if two cards have conflicting non-null fields."""
        for key in ("name",):
            va = a.get(key)
            vb = b.get(key)
            if va and vb and str(va).lower() != str(vb).lower():
                return True
        # If both have printing_ids, check for any overlap (overlap = same card = no conflict)
        a_ids = set(a.get("printing_ids", []))
        b_ids = set(b.get("printing_ids", []))
        if a_ids and b_ids and not a_ids & b_ids:
            return True
        return False

    # Compute bboxes
    bboxes = [_fragment_bbox(c) for c in claude_cards]

    # Find pairs to merge: smaller card absorbed into larger card
    absorbed = set()  # indices of cards absorbed into another
    merge_into = {}   # absorbed_idx -> target_idx

    for i in range(len(claude_cards)):
        if i in absorbed:
            continue
        for j in range(len(claude_cards)):
            if j == i or j in absorbed:
                continue
            if bboxes[i] is None or bboxes[j] is None:
                continue
            # Check if j is mostly inside i
            frac = _overlap_fraction(bboxes[j], bboxes[i])
            if frac >= 0.7 and not _fields_conflict(claude_cards[i], claude_cards[j]):
                absorbed.add(j)
                merge_into[j] = i

    if not absorbed:
        return claude_cards

    # Perform merges
    merged = [dict(c) for c in claude_cards]  # shallow copy each
    for src_idx, dst_idx in merge_into.items():
        src = claude_cards[src_idx]
        dst = merged[dst_idx]
        # Merge fragment_indices
        dst_frags = set(dst.get("fragment_indices", []))
        dst_frags.update(src.get("fragment_indices", []))
        dst["fragment_indices"] = sorted(dst_frags)
        # Merge printing_ids (union, preserving dst order first)
        dst_pids = list(dst.get("printing_ids", []))
        src_pids = src.get("printing_ids", [])
        dst_pid_set = set(dst_pids)
        for pid in src_pids:
            if pid not in dst_pid_set:
                dst_pids.append(pid)
                dst_pid_set.add(pid)
        dst["printing_ids"] = dst_pids
        # Fill in missing fields from src
        for key in ("name", "notes"):
            if not dst.get(key) and src.get(key):
                dst[key] = src[key]

    result = [merged[i] for i in range(len(merged)) if i not in absorbed]
    _log_ingest(f"Merged overlapping cards: {len(claude_cards)} -> {len(result)}")
    return result


def _merge_nearby_fragments(fragments, gap_threshold=2.0):
    """Merge OCR fragments whose bounding boxes are within gap_threshold pixels of each other.

    Uses union-find to group fragments, then merges each group into a single
    fragment with combined text (left-to-right) and union bounding box.
    """
    n = len(fragments)
    if n == 0:
        return fragments

    parent = list(range(n))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        a, b = find(a), find(b)
        if a != b:
            parent[b] = a

    # Check all pairs for proximity
    for i in range(n):
        bi = fragments[i]["bbox"]
        i_x1, i_y1 = bi["x"], bi["y"]
        i_x2, i_y2 = i_x1 + bi["w"], i_y1 + bi["h"]
        for j in range(i + 1, n):
            bj = fragments[j]["bbox"]
            j_x1, j_y1 = bj["x"], bj["y"]
            j_x2, j_y2 = j_x1 + bj["w"], j_y1 + bj["h"]

            # Gap = distance between nearest edges; negative means overlap
            gap_x = max(i_x1 - j_x2, j_x1 - i_x2, 0)
            gap_y = max(i_y1 - j_y2, j_y1 - i_y2, 0)

            if gap_x <= gap_threshold and gap_y <= gap_threshold:
                union(i, j)

    # Group by root
    groups: dict[int, list[int]] = {}
    for i in range(n):
        r = find(i)
        groups.setdefault(r, []).append(i)

    merged = []
    for indices in groups.values():
        # Sort left-to-right by x position so text reads naturally
        indices.sort(key=lambda i: fragments[i]["bbox"]["x"])
        text = " ".join(fragments[i]["text"] for i in indices)
        confidence = min(fragments[i]["confidence"] for i in indices)

        xs = [fragments[i]["bbox"]["x"] for i in indices]
        ys = [fragments[i]["bbox"]["y"] for i in indices]
        x2s = [fragments[i]["bbox"]["x"] + fragments[i]["bbox"]["w"] for i in indices]
        y2s = [fragments[i]["bbox"]["y"] + fragments[i]["bbox"]["h"] for i in indices]

        merged.append({
            "text": text,
            "bbox": {
                "x": min(xs),
                "y": min(ys),
                "w": max(x2s) - min(xs),
                "h": max(y2s) - min(ys),
            },
            "confidence": round(confidence, 3),
        })

    # Sort top-to-bottom, left-to-right
    merged.sort(key=lambda f: (f["bbox"]["y"], f["bbox"]["x"]))
    return merged


def _extract_ocr_name(ocr_fragments, fragment_indices):
    """Extract the card name from OCR fragments by finding the topmost text.

    The card name sits at the top of the card. We take the fragments assigned
    to this card, find the topmost ones (within 3px of each other vertically,
    to handle overlapping/nearby bounding boxes), and merge their text
    left-to-right.
    """
    if not ocr_fragments or not fragment_indices:
        return ""
    # Gather the fragments for this card
    frags = []
    for i in fragment_indices:
        if i < len(ocr_fragments):
            frags.append(ocr_fragments[i])
    if not frags:
        return ""
    # Find the minimum y (topmost fragment)
    min_y = min(f["bbox"]["y"] for f in frags)
    # Collect all fragments within 3px of the topmost
    top_frags = [f for f in frags if f["bbox"]["y"] - min_y <= 3]
    # Sort left-to-right and join
    top_frags.sort(key=lambda f: f["bbox"]["x"])
    return " ".join(f["text"] for f in top_frags)


def _narrow_candidates(candidates, card_info):
    """Narrow candidates using agent's printing_id ordering.

    When the agent emits printing_ids, candidates are already in preference
    order from _resolve_candidates. For legacy card_info format (user edits),
    falls back to narrowing by set and collector number.
    """
    if len(candidates) <= 1:
        return candidates
    # New format: agent already ordered by preference via printing_ids
    if card_info.get("printing_ids"):
        return candidates
    # Legacy format: narrow by set_code/collector_number
    result = candidates
    artist = (card_info.get("artist") or "").strip()
    if artist:
        al = _normalize_artist(artist)
        matched = [c for c in result if al in _normalize_artist(c.get("artist") or "")]
        if matched:
            result = matched
    set_code = (card_info.get("set_code") or "").strip()
    if set_code:
        sl = set_code.lower()
        matched = [c for c in result if c.get("set_code", "").lower() == sl]
        if matched:
            result = matched
    cn = (card_info.get("collector_number") or "").strip()
    if cn:
        matched = [c for c in result if c.get("collector_number") == cn]
        if matched:
            result = matched
    return result


def _format_candidates(raw_cards):
    """Format raw card dicts into the candidate shape the client expects."""
    formatted = []
    for c in raw_cards:
        image_uri = None
        if "image_uris" in c:
            image_uri = c["image_uris"].get("normal") or c["image_uris"].get("small")
        elif "card_faces" in c and c["card_faces"]:
            face = c["card_faces"][0]
            if "image_uris" in face:
                image_uri = face["image_uris"].get("normal") or face["image_uris"].get("small")

        prices = c.get("prices", {})
        price = prices.get("usd") or prices.get("usd_foil")

        formatted.append({
            "printing_id": c["id"],
            "name": c.get("name", "???"),
            "layout": c.get("layout"),
            "set_code": c.get("set", "???"),
            "set_name": c.get("set_name", ""),
            "collector_number": c.get("collector_number", "???"),
            "rarity": c.get("rarity", "unknown"),
            "image_uri": image_uri,
            "foil": "foil" in c.get("finishes", []),
            "finishes": c.get("finishes", []),
            "promo": c.get("promo", False),
            "full_art": c.get("full_art", False),
            "border_color": c.get("border_color", ""),
            "frame_effects": c.get("frame_effects", []),
            "price": price,
            "artist": c.get("artist", ""),
        })
    return formatted


def _strip_accents(s):
    """Normalize unicode to ASCII for accent-insensitive comparison."""
    import unicodedata
    return "".join(
        c for c in unicodedata.normalize("NFKD", s)
        if not unicodedata.combining(c)
    )


def _normalize_artist(s):
    """Normalize artist name for fuzzy comparison.

    Strips accents, casefolds, removes punctuation (. and -), collapses whitespace.
    """
    import re
    n = _strip_accents(s).casefold()
    n = n.replace(".", "").replace("-", "")
    n = re.sub(r"\s+", " ", n).strip()
    return n


def _resolve_candidates(conn, card_infos):
    """Resolve agent card entries to candidate printings.

    The agent emits printing_ids directly from DB queries. We look up each ID
    and return the raw card data. Results merged and deduplicated across entries.
    Falls back to name/set/cn lookup for legacy card_info format (e.g. user edits).
    """
    all_candidates = {}  # printing_id → raw dict (dedup)

    for ci in card_infos:
        printing_ids = ci.get("printing_ids", [])

        if printing_ids:
            # New format: agent emitted printing_ids directly
            placeholders = ",".join("?" for _ in printing_ids)
            rows = conn.execute(
                f"SELECT printing_id, raw_json FROM printings WHERE printing_id IN ({placeholders})",
                printing_ids,
            ).fetchall()
            row_map = {}
            for r in rows:
                if r["raw_json"]:
                    row_map[r["printing_id"]] = json.loads(r["raw_json"])
            # Insert in agent's preferred order (most likely first)
            for pid in printing_ids:
                if pid in row_map and pid not in all_candidates:
                    all_candidates[pid] = row_map[pid]
        else:
            # Legacy format: name/set_code/collector_number (user card edits)
            conditions = ["s.digital = 0"]
            params = []

            name = (ci.get("name") or "").strip()
            sc = (ci.get("set_code") or "").strip().lower()
            cn = (ci.get("collector_number") or "").strip()

            if name:
                conditions.append("c.name COLLATE NOCASE = ?")
                params.append(name)
            if sc:
                conditions.append("p.set_code = ?")
                params.append(sc)
            if cn:
                stripped = cn.lstrip("0") or "0"
                if stripped != cn:
                    conditions.append("p.collector_number IN (?, ?)")
                    params.extend([cn, stripped])
                else:
                    conditions.append("p.collector_number = ?")
                    params.append(cn)
            if len(conditions) == 1:
                continue

            where = " AND ".join(conditions)
            rows = conn.execute(
                f"""SELECT DISTINCT p.raw_json, p.artist FROM printings p
                    JOIN cards c ON p.oracle_id = c.oracle_id
                    JOIN sets s ON p.set_code = s.set_code
                    WHERE {where}""",
                params,
            ).fetchall()

            # Post-filter by artist in Python (soft — fall back to all rows if no match)
            artist = (ci.get("artist") or "").strip()
            sql_matched = [r for r in rows if r[0]]
            if artist and sql_matched:
                artist_norm = _normalize_artist(artist)
                artist_filtered = [
                    r for r in sql_matched
                    if not r["artist"] or artist_norm in _normalize_artist(r["artist"])
                ]
                use = artist_filtered if artist_filtered else sql_matched
            else:
                use = sql_matched
            for r in use:
                data = json.loads(r[0])
                all_candidates[data["id"]] = data

    # Return in insertion order (agent's preferred order preserved)
    return list(all_candidates.values())


def _log_ingest(msg):
    sys.stderr.write(f"[INGEST] {msg}\n")
    sys.stderr.flush()


def _has_api_key(tenant_id=None):
    """Whether this tenant can call Claude: ANTHROPIC_API_KEY single-tenant, the tenant's own key otherwise."""
    from mtg_collector.tenancy.apikey import has_tenant_api_key

    return has_tenant_api_key(tenant_id)


def _has_fake_agent():
    """Check if fake agent mode is enabled."""
    return bool(os.environ.get("MTGC_FAKE_AGENT"))


def _can_process(tenant_id=None):
    """Check if image processing is possible (real or fake agent)."""
    return _has_api_key(tenant_id) or _has_fake_agent()


def _no_key_error(tenant_id, what):
    """The 503 body for a tenant who cannot call Claude."""
    from mtg_collector.tenancy.apikey import NO_KEY_MESSAGE

    if tenant_id is None:
        return {"error": f"ANTHROPIC_API_KEY not set — {what} requires an API key"}
    return {"error": NO_KEY_MESSAGE}


def _process_image_core(conn, image_id, img, log_fn, tenant_id=None):
    """Process a single image: OCR -> Claude -> DB lookup.

    Used by both the SSE endpoint and background workers.
    log_fn(event_type, data_dict) is called for progress events. The image is
    read from the store into a temp file that is gone when the step ends.
    """
    with image_store.open_temp(tenant_id, "ingest", img["stored_name"]) as local:
        return _process_image_local(conn, image_id, img, log_fn, str(local), tenant_id)


def _process_image_local(conn, image_id, img, log_fn, image_path, tenant_id=None):
    from mtg_collector.services.agent import run_agent as real_agent
    from mtg_collector.services.fake_agent import run_agent as fake_agent
    from mtg_collector.services.ocr import run_ocr_with_boxes

    def run_agent(image_path, ocr_fragments, status_callback=None, trace_out=None, set_hint=None):
        """Dispatch to fake or real agent based on env config.

        API key only: always real agent.
        API key + FAKE_AGENT: try fake, fall back to real on miss.
        FAKE_AGENT only: fake only, error on miss.
        """
        if _has_fake_agent():
            try:
                return fake_agent(image_path, ocr_fragments=ocr_fragments,
                                  status_callback=status_callback, trace_out=trace_out)
            except ValueError:
                if _has_api_key(tenant_id):
                    _log_ingest("Fake agent miss, falling back to real agent")
                else:
                    raise
        return real_agent(image_path, ocr_fragments=ocr_fragments,
                          status_callback=status_callback, trace_out=trace_out,
                          set_hint=set_hint, api_key=tenant_api_key(tenant_id),
                          tenant_id=tenant_id)
    from mtg_collector.tenancy.apikey import tenant_api_key
    from mtg_collector.utils import now_iso

    stored_name = img["stored_name"]
    md5 = img["md5"]

    _log_ingest(f"Processing image {image_id}: {img['filename']} (MD5={md5})")

    ocr_fragments = None
    claude_cards = None
    agent_trace = []

    api_usage = None

    # Check cache
    cache_row = conn.execute(
        "SELECT ocr_result, claude_result, agent_trace, api_usage FROM ingest_cache WHERE image_md5 = ?",
        (md5,),
    ).fetchone()
    if cache_row:
        _log_ingest(f"Cache hit for MD5={md5}")
        ocr_fragments = json.loads(cache_row["ocr_result"])
        log_fn("cached", {"step": "ocr"})
        log_fn("ocr_complete", {"fragment_count": len(ocr_fragments), "fragments": ocr_fragments})
        if cache_row["claude_result"]:
            claude_cards = json.loads(cache_row["claude_result"])
            agent_trace = json.loads(cache_row["agent_trace"]) if cache_row["agent_trace"] else []
            api_usage = json.loads(cache_row["api_usage"]) if cache_row["api_usage"] else None
            log_fn("cached", {"step": "claude"})
            log_fn("claude_complete", {"cards": claude_cards})

    # Step 1: OCR
    if ocr_fragments is None:
        log_fn("status", {"message": "Running OCR..."})
        t0 = time.time()
        raw_fragments = run_ocr_with_boxes(image_path)
        elapsed = time.time() - t0
        _log_ingest(f"OCR complete: {len(raw_fragments)} fragments in {elapsed:.1f}s")
        ocr_fragments = _merge_nearby_fragments(raw_fragments)
        _log_ingest(f"Merged {len(raw_fragments)} -> {len(ocr_fragments)} fragments")
        log_fn("ocr_complete", {"fragment_count": len(ocr_fragments), "fragments": ocr_fragments})

    # Resolve set_hint early so we can pass it to the agent
    hint_set_code = None
    raw_hint = (img.get("set_hint") or "").strip()
    if raw_hint:
        from mtg_collector.db.models import SetRepository
        set_repo = SetRepository(conn)
        s = set_repo.get(raw_hint.lower())
        if not s:
            s = set_repo.get_by_name(raw_hint)
        if s:
            hint_set_code = s.set_code
            _log_ingest(f"Resolved set_hint '{raw_hint}' -> {hint_set_code}")

    # Step 2: Agent extraction
    if claude_cards is None:
        log_fn("status", {"message": "Calling agent..."})
        t0 = time.time()
        try:
            claude_cards, _, api_usage = run_agent(
                image_path,
                ocr_fragments=ocr_fragments,
                status_callback=lambda msg: log_fn("status", {"message": msg}),
                trace_out=agent_trace,
                set_hint=hint_set_code,
            )
        except Exception as e:
            e.agent_trace = agent_trace
            raise
        elapsed = time.time() - t0
        _log_ingest(f"Agent complete: {len(claude_cards)} cards in {elapsed:.1f}s")
        _log_ingest(f"Agent structured output: {json.dumps(claude_cards, indent=2)}")
        log_fn("claude_complete", {"cards": claude_cards})

    # Merge cards whose fragment bboxes heavily overlap (e.g. ghost artist-only card)
    claude_cards = _merge_overlapping_cards(claude_cards, ocr_fragments)

    best = claude_cards[0] if claude_cards else None

    # Save to cache
    conn.execute(
        """INSERT OR REPLACE INTO ingest_cache
           (image_md5, image_path, ocr_result, claude_result, agent_trace, api_usage, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (md5, stored_name, json.dumps(ocr_fragments),
         json.dumps(claude_cards), json.dumps(agent_trace),
         json.dumps(api_usage) if api_usage else None, now_iso()),
    )
    conn.commit()

    # Step 3: Local DB resolution
    log_fn("status", {"message": "Resolving card..."})

    all_matches = []
    all_crops = []

    if best:
        candidates = _resolve_candidates(conn, claude_cards)

        # If the user provided a set hint, promote candidates from that set
        # to the front of the list so the correct printing is auto-selected.
        if hint_set_code and candidates:
            hinted = [c for c in candidates if c.get("set", "").lower() == hint_set_code]
            others = [c for c in candidates if c.get("set", "").lower() != hint_set_code]
            if hinted:
                candidates = hinted + others
                _log_ingest(f"Set hint '{hint_set_code}': promoted {len(hinted)} candidate(s) to front")

        formatted = _format_candidates(candidates)
        all_matches.append(formatted)
        _log_ingest(f"Resolved {len(formatted)} candidates for '{best.get('name', '???')}'")

        frag_indices = best.get("fragment_indices", [])
        all_crops.append(_compute_card_crop(ocr_fragments, frag_indices))
    else:
        all_matches.append([])
        all_crops.append(None)

    # Check lineage for already-ingested card
    lineage_row = conn.execute(
        "SELECT card_index FROM ingest_lineage WHERE image_md5 = ? AND card_index = 0",
        (md5,),
    ).fetchone()
    disambiguated = ["already_ingested" if lineage_row else None]

    return ocr_fragments, claude_cards, all_matches, all_crops, disambiguated, agent_trace, api_usage


def _process_image_background(db_path, image_id, tenant_id=None):
    """Background worker: process one image end-to-end in its own thread."""
    from mtg_collector.cli import crack_pack_server as cps
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import now_iso

    _log_ingest(f"[bg:{image_id}] Background worker started")
    require_tenant(tenant_id)

    conn = open_connection(db_path, cps._shared_db_path, wal=False)
    init_db(conn)

    # Atomic claim
    cursor = conn.execute(
        "UPDATE ingest_images SET status='PROCESSING', updated_at=? WHERE id=? AND status='READY_FOR_OCR'",
        (now_iso(), image_id),
    )
    conn.commit()
    if cursor.rowcount == 0:
        _log_ingest(f"[bg:{image_id}] Skipped — not READY_FOR_OCR")
        conn.close()
        return

    row = conn.execute("SELECT * FROM ingest_images WHERE id = ?", (image_id,)).fetchone()
    img = dict(row)

    def log_fn(event_type, data_obj):
        # Background worker just logs, no SSE
        if event_type == "status":
            _log_ingest(f"[bg:{image_id}] {data_obj.get('message', '')}")

    try:
        ocr_fragments, claude_cards, all_matches, all_crops, disambiguated, agent_trace, api_usage = _process_image_core(
            conn, image_id, img, log_fn, tenant_id,
        )

        final_status = "READY_FOR_DISAMBIGUATION"

        # Auto-select best candidate for each card slot.
        # Single printing → auto-confirm. Multiple → narrow and pick first.
        # Does NOT create collection/lineage — batch ingest does that.
        confirmed_finishes = [None] * len(disambiguated) if disambiguated else []
        for idx in range(len(disambiguated or [])):
            if disambiguated[idx] is not None:
                continue
            candidates = all_matches[idx] if idx < len(all_matches) else []
            if not candidates:
                continue
            card_info = claude_cards[idx] if idx < len(claude_cards) else {}

            unique_ids = {c.get("printing_id") or c.get("scryfall_id") for c in candidates}
            if len(unique_ids) == 1:
                pick = candidates[0]
            else:
                narrowed = _narrow_candidates(candidates, card_info)
                pick = narrowed[0]

            sid = pick.get("printing_id") or pick.get("scryfall_id")
            finishes = pick.get("finishes", ["nonfoil"])
            finish = "nonfoil" if "nonfoil" in finishes else finishes[0]
            disambiguated[idx] = sid
            confirmed_finishes[idx] = finish
            _log_ingest(f"[bg:{image_id}] Auto-selected {sid} as {finish}")

        if disambiguated and all(d is not None for d in disambiguated):
            final_status = "DONE"

        # Save state
        conn.execute(
            """UPDATE ingest_images SET
                status=?, ocr_result=?, claude_result=?, agent_trace=?, api_usage=?,
                scryfall_matches=?, crops=?, disambiguated=?, confirmed_finishes=?,
                picked_by_person=NULL, updated_at=?
               WHERE id=?""",
            (final_status, json.dumps(ocr_fragments), json.dumps(claude_cards),
             json.dumps(agent_trace), json.dumps(api_usage) if api_usage else None,
             json.dumps(all_matches), json.dumps(all_crops),
             json.dumps(disambiguated), json.dumps(confirmed_finishes),
             now_iso(), image_id),
        )
        conn.commit()
        _log_ingest(f"[bg:{image_id}] Finished -> {final_status}")

    except Exception as e:
        tb = traceback.format_exc()
        _log_ingest(f"[bg:{image_id}] ERROR: {e}\n{tb}")
        partial_trace = getattr(e, "agent_trace", [])
        conn.execute(
            "UPDATE ingest_images SET status='ERROR', agent_trace=?, error_message=?, updated_at=? WHERE id=?",
            (json.dumps(partial_trace) if partial_trace else None, f"{e}\n{tb}", now_iso(), image_id),
        )
        conn.commit()
    finally:
        conn.close()


def _recover_pending_images(single_db_path):
    """On startup, re-queue pending OCR for every tenant database (just the one in single-tenant mode)."""
    from mtg_collector.tenancy.images import recovery_targets

    for tenant_id, db_path in recovery_targets(single_db_path):
        _recover_pending_images_for(db_path, tenant_id)


def _recover_pending_images_for(db_path, tenant_id):
    from mtg_collector.cli import crack_pack_server as cps
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import now_iso

    print("[startup] Running database migrations ...", flush=True)
    conn = open_connection(db_path, cps._shared_db_path, wal=False)
    init_db(conn)
    print("[startup] Database ready", flush=True)

    # Reset stale PROCESSING (>10 min old) back to READY_FOR_OCR
    cutoff = datetime.now(timezone.utc).isoformat()
    conn.execute(
        """UPDATE ingest_images SET status='READY_FOR_OCR', updated_at=?
           WHERE status='PROCESSING'
           AND updated_at < datetime(?, '-600 seconds')""",
        (now_iso(), cutoff),
    )
    conn.commit()

    # Re-queue all READY_FOR_OCR (only if processing is possible)
    rows = conn.execute("SELECT id FROM ingest_images WHERE status='READY_FOR_OCR'").fetchall()
    conn.close()

    if rows and _can_process(tenant_id):
        print(f"[startup] Re-queuing {len(rows)} pending image(s) for OCR", flush=True)
        for row in rows:
            _log_ingest(f"Recovering image {row['id']} for background processing")
            cps._ingest_executor.submit(tenant_id, _process_image_background, db_path, row["id"], tenant_id)
    elif rows:
        print(f"[startup] {len(rows)} pending image(s) waiting — no Anthropic API key for tenant {tenant_id or '(single)'}, skipping processing", flush=True)
