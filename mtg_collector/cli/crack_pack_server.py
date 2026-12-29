"""Crack-a-pack web server: mtg crack-pack-server --port 8080"""

import gzip
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, quote, unquote, urlparse

from mtg_collector.access import multitenant_enabled
from mtg_collector.cli.page_routes import PageRoute, match_page_route
from mtg_collector.db.browse_cards import attach_browse_fields
from mtg_collector.db.card_entry import owned_copies, shown_printing
from mtg_collector.db.card_rules import card_rules, with_rules
from mtg_collector.db.connection import get_db_path, open_catalog_connection, open_connection
from mtg_collector.db.enrich import (
    CK_PRICE_SQL,
    ROW_IS_FOIL,
    TCG_PRICE_SQL,
    enrich_columns,
    enrich_joins,
    enrich_price_joins,
    first_price_source,
    price_sql,
)
from mtg_collector.db.mtgjson_faces import front_face_bulk_sql
from mtg_collector.db.set_value import set_value_cards
from mtg_collector.http_cache import (
    CACHE_API,
    CACHE_DOCUMENT,
    CACHE_HASHED_ASSET,
    CACHE_IMAGE_REDIRECT,
    RangeNotSatisfiable,
    compute_etag,
    etag_matches,
    negotiate_gzip,
    parse_range,
)
from mtg_collector.search.keywords import load_keywords
from mtg_collector.services import ingest
from mtg_collector.services.pack_generator import PackGenerator, UnknownSheet, ck_url_of
from mtg_collector.services.sealed import JUMPSTART_TYPES
from mtg_collector.static_assets import hasher_for
from mtg_collector.tenancy import current_tenant
from mtg_collector.tenancy import images as image_store
from mtg_collector.tenancy import paths as tenant_paths
from mtg_collector.tenancy.connection import require_tenant, tenant_connection, tenant_db_path
from mtg_collector.tenancy.fairpool import FairPool


def price_history(conn, set_code: str, collector_number: str) -> dict[str, list]:
    """A printing's price series, oldest first, under one "<source>_<type>" key each.

    Shared by GET /api/price-history/<set>/<cn> and the /mcp `get_price_history` tool.
    """
    rows = conn.execute(
        "SELECT source, price_type, price, observed_at FROM prices "
        "WHERE set_code = ? AND collector_number = ? ORDER BY observed_at",
        (set_code.lower(), collector_number),
    ).fetchall()
    result: dict[str, list] = {}
    for row in rows:
        key = f"{row['source']}_{row['price_type']}"
        result.setdefault(key, []).append({
            "date": row["observed_at"],
            "price": row["price"],
        })
    return result


def card_detail(conn, printing_id: str) -> dict | None:
    """Full card data for one printing: what /api/card and the MCP get_card serve."""
    return card_details(conn, [printing_id]).get(printing_id)


def card_details(conn, printing_ids: list[str]) -> dict[str, dict]:
    """``card_detail`` of each of these that is a printing, in the same few statements
    however many there are."""
    wanted = (json.dumps(printing_ids),)
    rows = conn.execute(
        """
        SELECT
            card.oracle_id, card.name, card.type_line, card.mana_cost, card.cmc,
            card.colors, card.color_identity,
            p.set_code, s.set_name, p.collector_number, p.rarity,
            p.printing_id, p.image_uri, p.artist,
            p.frame_effects, p.border_color, p.full_art, p.promo,
            p.promo_types, p.finishes,
            p.flavor_name,
            p.layout,
            p.face0_mana_cost as face0_mana,
            p.face1_mana_cost as face1_mana
        FROM printings p
        JOIN cards card ON p.oracle_id = card.oracle_id
        JOIN sets s ON p.set_code = s.set_code
        WHERE p.printing_id IN (SELECT value FROM json_each(?))
        """,
        wanted,
    ).fetchall()
    ids = [row["printing_id"] for row in rows]
    rules = card_rules(conn, ids)
    prices = {
        (r["printing_id"], r["source"], r["price_type"]): str(r["price"])
        for r in conn.execute(
            """SELECT p.printing_id, lp.source, lp.price_type, lp.price
                 FROM json_each(?) want
                CROSS JOIN printings p ON p.printing_id = want.value
                CROSS JOIN latest_prices lp ON lp.set_code = lower(p.set_code)
                                           AND lp.collector_number = p.collector_number""", wanted)
    }
    urls = {
        r["printing_id"]: r for r in conn.execute(
            front_face_bulk_sql("mp.printing_id, mp.ck_url, mp.ck_url_foil", "SELECT value FROM json_each(?)"), wanted)
    }
    return {row["printing_id"]: _card_detail(row, rules[row["printing_id"]], prices, urls.get(row["printing_id"])) for row in rows}


def _card_detail(row, rules: dict, prices: dict, url) -> dict:
    mana_cost = row["mana_cost"]
    if not mana_cost:
        face0 = row["face0_mana"] or ""
        face1 = row["face1_mana"] or ""
        if face0 or face1:
            mana_cost = " // ".join(p for p in [face0, face1] if p)

    result = {
        "oracle_id": row["oracle_id"],
        "name": row["flavor_name"] or row["name"],
        "oracle_name": row["name"] if row["flavor_name"] and row["flavor_name"] != row["name"] else None,
        "type_line": row["type_line"],
        "mana_cost": mana_cost,
        "cmc": row["cmc"],
        "colors": row["colors"],
        "color_identity": row["color_identity"],
        "set_code": row["set_code"],
        "set_name": row["set_name"],
        "collector_number": row["collector_number"],
        "rarity": row["rarity"],
        "printing_id": row["printing_id"],
        "image_uri": row["image_uri"],
        "artist": row["artist"],
        "frame_effects": row["frame_effects"],
        "border_color": row["border_color"],
        "full_art": bool(row["full_art"]),
        "promo": bool(row["promo"]),
        "promo_types": row["promo_types"],
        "finishes": row["finishes"],
        "layout": row["layout"] or "normal",
        **rules,
    }

    printing_id = row["printing_id"]
    finishes = json.loads(row["finishes"]) if row["finishes"] else []
    foil_only = "nonfoil" not in finishes
    price_type = "foil" if foil_only else "normal"
    result["ck_price"] = (prices.get((printing_id, "cardkingdom", f"buylist_{price_type}"))
                          or prices.get((printing_id, "cardkingdom", price_type)))
    result["tcg_price"] = prices.get((printing_id, "tcgplayer", price_type))
    result["ck_url"] = ck_url_of(url, foil_only)
    return result


def cube_page(repo, cube_id: int) -> dict:
    """The cube's document, and ``printings``: ``card_detail`` of each printing its lines and
    loose copies show and of each you have a copy of among its cards, with those ``copies``.
    So the page's card modal opens whole. The page alone reads them; the /mcp cube tools
    answer the document without."""
    from mtg_collector.db.models import CollectionRepository

    cube = repo.document(cube_id)
    entries = cube["lines"] + cube["not_on_list"]
    shown = sorted({(e["set_code"], e["collector_number"]) for e in entries if e["set_code"]})
    cards = sorted({e["oracle_id"] for e in entries})
    ids = [row["printing_id"] for row in repo.conn.execute(
        """SELECT p.printing_id FROM json_each(?) want
             JOIN printings p ON p.set_code = want.value ->> 0
                             AND p.collector_number = want.value ->> 1
           UNION
           SELECT p.printing_id FROM json_each(?) card
             JOIN printings p ON p.oracle_id = card.value
             JOIN collection c ON c.printing_id = p.printing_id
            WHERE c.status IN ('owned', 'ordered', 'listed')
            ORDER BY 1""",
        (json.dumps(shown), json.dumps(cards)))]
    cards, copies = card_details(repo.conn, ids), CollectionRepository(repo.conn).copies_by_printing(ids)
    return {**cube, "printings": [{**cards[i], "copies": copies[i]} for i in ids]}


class DeckCreateRefused(ValueError):
    """A deck the caller has to describe differently."""


def _resolve_state_id(state_name: str) -> int:
    from mtg_collector.db.models import DECK_STATE_IDEA, STATE_NAME_TO_ID
    return STATE_NAME_TO_ID.get(state_name, DECK_STATE_IDEA)


def create_deck(conn, data: dict) -> dict:
    """Add the deck ``data`` describes; the caller commits."""
    from mtg_collector.db.models import Deck, DeckGroupRepository, DeckRepository

    name = data.get("name")
    if not name:
        raise DeckCreateRefused("name is required")
    repo = DeckRepository(conn)
    origin_var = data.get("origin_variation")
    if origin_var is not None:
        origin_var = int(origin_var)
    deck = Deck(
        id=None, name=name, description=data.get("description"),
        format=data.get("format"), is_precon=bool(data.get("is_precon")),
        sleeve_color=data.get("sleeve_color"), deck_box=data.get("deck_box"),
        storage_location=data.get("storage_location"),
        origin_set_code=data.get("origin_set_code"),
        origin_theme=data.get("origin_theme"),
        origin_variation=origin_var,
        state_id=_resolve_state_id(data.get("state", "idea")),
        deck_group=data.get("deck_group"),
    )
    if deck.deck_group is not None:
        try:
            DeckGroupRepository(conn).require(deck.deck_group)
        except ValueError as e:
            raise DeckCreateRefused(str(e)) from None
    return repo.get(repo.add(deck))


#: Distinct (set_code, collector_number) pairs looked up per price statement.
#: Each pair binds two parameters, so a statement holds at most 1,000 of them
#: however many cards were asked for -- the point of the constant, and the whole
#: point of the batching.  Statements sized by the caller's result set are the
#: defect de-ckq removed from /api/collection, where 112,809 rows built one
#: statement with 225,618 bound parameters against a SQLITE_MAX_VARIABLE_NUMBER
#: of 250,000.  The callers left here are nowhere near that -- the largest real
#: booster product measured 779 distinct cards -- so this is the pattern being
#: closed, not a live overflow being averted.
_PRICE_LOOKUP_BATCH = 500


def _bulk_attach_prices(conn, cards: list[dict]) -> None:
    """Batch-attach tcg_price and ck_price to a list of card dicts.

    Uses batched SQL queries instead of per-card connections.
    Each card dict must have set_code, collector_number, and foil (bool).
    """
    if not cards:
        return
    unique_pairs = list({(c.get("set_code", "").lower(), c.get("collector_number", "")) for c in cards})
    if not unique_pairs:
        return
    price_map: dict[tuple, str] = {}
    for start in range(0, len(unique_pairs), _PRICE_LOOKUP_BATCH):
        batch = unique_pairs[start:start + _PRICE_LOOKUP_BATCH]
        ph = ",".join("(?,?)" for _ in batch)
        params = [v for pair in batch for v in pair]
        for r in conn.execute(
            f"SELECT set_code, collector_number, source, price_type, price "
            f"FROM latest_prices WHERE (set_code, collector_number) IN ({ph})",
            params,
        ).fetchall():
            price_map[(r["set_code"], r["collector_number"], r["source"], r["price_type"])] = str(r["price"])
    for card in cards:
        sc = card.get("set_code", "").lower()
        cn = card.get("collector_number", "")
        pt = "foil" if card.get("foil") else "normal"
        card["tcg_price"] = price_map.get((sc, cn, "tcgplayer", pt))
        card["ck_price"] = price_map.get((sc, cn, "cardkingdom", f"buylist_{pt}")) or price_map.get((sc, cn, "cardkingdom", pt))


# ── Background ingest worker ──
_ingest_executor: FairPool | None = None
_scryfall_rate_lock = threading.Lock()
_scryfall_last_request: float = 0.0
_background_db_path: str | None = None
_shared_db_path: str | None = None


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


def _scryfall_rate_limit():
    """Enforce 100ms spacing between bulk import requests."""
    global _scryfall_last_request
    with _scryfall_rate_lock:
        now = time.time()
        elapsed = now - _scryfall_last_request
        if elapsed < 0.1:
            time.sleep(0.1 - elapsed)
        _scryfall_last_request = time.time()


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


def _process_image_background(db_path, image_id, tenant_id=None):
    """Background worker: process one image end-to-end in its own thread."""
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import now_iso

    _log_ingest(f"[bg:{image_id}] Background worker started")
    require_tenant(tenant_id)

    conn = open_connection(db_path, _shared_db_path, wal=False)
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
    from mtg_collector.db.schema import init_db
    from mtg_collector.utils import now_iso

    print("[startup] Running database migrations ...", flush=True)
    conn = open_connection(db_path, _shared_db_path, wal=False)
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
            _ingest_executor.submit(tenant_id, _process_image_background, db_path, row["id"], tenant_id)
    elif rows:
        print(f"[startup] {len(rows)} pending image(s) waiting — no Anthropic API key for tenant {tenant_id or '(single)'}, skipping processing", flush=True)


# ── Photo and corner ingest: one implementation per step, for the routes and /mcp ──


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
    if _ingest_executor is not None and _can_process(tenant_id):
        _ingest_executor.submit(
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


#: Stand-in for "the card name", substituted per template in _api_collection.
#: The name is denormalised onto both `printings` and `collection` so that
#: whichever table a template drives from carries its own sort key; which of
#: the two copies a query reads is a property of the template, not of the sort.
_NAME = "<card_name>"


# /api/collection prices and Card Kingdom link, folded into the main query.
# The joins themselves live in mtg_collector/db/enrich.py, because the deck
# page and the binder-page view render the same three values and used to each
# carry their own copy of the logic; see that module for why every join binds
# zero parameters and matches at most one row.
# This endpoint lists *copies*, so it prices each one in the finish it was
# recorded in, and a row with no copy (is:unowned) as its printing is. The Card Kingdom link resolves to the front face's uuid
# (mtgjson_faces, via enrich.py) so this page, /card/:set/:cn, the binder grid
# and the deck page cannot drift into linking one card to two products.
_ENRICH_JOINS = enrich_joins(ROW_IS_FOIL)

# The price joins alone -- every _ENRICH_JOINS entry that a display price can be
# built from, without the ck_url lookup.  The totals scan the whole result, so
# they take this rather than the full set.
_ENRICH_PRICE_JOINS = enrich_price_joins(ROW_IS_FOIL)

_ENRICH_COLUMNS = enrich_columns(ROW_IS_FOIL)


# The one price the client renders, and the joins that expression is built from.
# The `price_sources` setting picks it: the first entry is the column the table
# shows, so it is also what `sort=price` orders by, what the status-line totals
# are summed from, and what the `price:` search keyword filters on.  One number
# on screen, one number every control acts on.
_CK_PRICE_SQL = CK_PRICE_SQL
_TCG_PRICE_SQL = TCG_PRICE_SQL
_CK_PRICE_JOINS = _ENRICH_JOINS[:2]
_TCG_PRICE_JOINS = _ENRICH_JOINS[2:3]


def _display_price(conn) -> tuple[str, str, list[str]]:
    """(first source, the price expression, the joins that expression needs)."""
    first_source = first_price_source(conn)
    joins = _CK_PRICE_JOINS if first_source == "ck" else _TCG_PRICE_JOINS
    return first_source, price_sql(first_source), list(joins)


#: The count body's whole SELECT list.  It reads no column, which is why the
#: count can drop more joins than the totals can.
_COUNT_SELECT = "1"


def _keep_join(alias: str, join_sql: str) -> str:
    """Every join, unconditionally -- what the page and the totals bodies take."""
    return join_sql


# `total`, `total_qty` and `total_value` are produced by aggregating over a
# body whose SELECT list reads almost nothing -- the literal 1 for the count,
# a qty expression and a price for the totals.  Every join that list does not
# reach, and that the WHERE and the conditional joins do not reach either, is
# one the body walks 110,018 times for columns nothing reads.  Measured
# in-process on a 110,018-printing catalogue with 15,045 owned copies and
# 440,072 price rows, no ANALYZE, changing only this code: `is:unowned`'s first
# paint 1,602 ms -> 183 ms, the owned page's 472 ms -> 319 ms (de-5l08).
#
# Most of that is one plan change rather than the seeks themselves.  The count
# body scans idx_printings_card_name, and reading `p.oracle_id` for the `cards`
# join is what stops that scan being a *covering* one -- the count alone
# measured 1,004 ms with cards/sets/orders and 65 ms without.
#
# Three separate arguments say a dropped join cannot change the answer, and
# each join is dropped on the strength of exactly one of them:
#
#   `orders`, `decks`, `binders` -- joined on an INTEGER PRIMARY KEY, so each
#   matches at most one row, and each is a LEFT JOIN, so each matches at least
#   one.  Row count is unchanged whatever the data holds.
#
#   `cards`, `sets` -- joined on the other table's PRIMARY KEY, so at most one
#   row again; INNER, so dropping them can only change the answer if a printing
#   exists whose oracle_id or set_code has no parent row.  It cannot:
#   `PrintingRepository.upsert` is the only INSERT INTO printings in this
#   codebase, both columns are NOT NULL REFERENCES, and every path that writes
#   printings opens its connection through
#   `get_connection(get_shared_write_path(...))` -- which is the branch that
#   sets `PRAGMA foreign_keys = ON`, in split-DB mode and monolithic mode
#   alike, so SQLite rejects the orphan at INSERT.  The 110,018-printing
#   production catalogue holds zero of them in either direction.
#
#   `deck_cards` -- the one join here that can fan a row out, so it is dropped
#   only on a template that GROUPs, where the key names no dc column and the
#   duplicates collapse back into the same groups.  `expand=copies` has no
#   GROUP BY and pages those duplicates, so it passes `groups=False` and keeps
#   the join.
#
# None of this applies to the page body, whose SELECT list renders columns from
# all of them.
def _aggregate_body_joins(*fragments: str, groups: bool):
    """Return `keep(alias, join_sql)` for one aggregate body: the SQL, or "".

    `fragments` is every piece of SQL that body will carry apart from the joins
    themselves -- its SELECT list, its WHERE, and its conditional-join block.
    An alias can be needed by any of the three: `is:wanted`'s wishlist join
    reads `card.oracle_id`, and the totals' SELECT list reads whichever price
    the `price_sources` setting picked.  Passing the real strings rather than
    trusting a comment is what makes a later edit to any of them keep its join.
    """
    def reads(alias: str) -> bool:
        # Anchored on the left so the `s.` in `printings.set_code` is not read
        # as a reference to the `sets` alias.
        pattern = re.compile(rf"(?<![\w.]){re.escape(alias)}\.")
        return any(pattern.search(f) for f in fragments)

    def keep(alias: str, join_sql: str) -> str:
        if alias == "dc" and (not groups or reads("d")):
            # `decks` is joined through `deck_cards`, so the two go together.
            return join_sql
        return join_sql if reads(alias) else ""

    return keep


# Page bounds for /api/collection. Measured on the real payload (108,630 rows
# for is:unowned): a 250-row page is 212 KB raw / 28 KB gzipped and 434 round
# trips to walk the catalog; 1000 is 855 KB / 103 KB and 108 trips. There is no
# unbounded escape hatch and no sentinel — every caller takes these semantics.
COLLECTION_LIMIT_DEFAULT = 250
COLLECTION_LIMIT_MAX = 1000


def _normalize_page_path(path: str) -> str:
    """Drop a trailing slash from a page path: `/sets/` is `/sets`.

    Every page route here is a pair -- an exact match for the parent (`/sets`,
    `/decks`, `/orders`) and a prefix match for the child (`/sets/:code`,
    `/decks/:id`) -- and a trailing slash falls to the child with an empty
    name.  `/sets/` served the binder grid for a set whose code was `""`, which
    rendered as a set you own nothing from.  A trailing slash is not a request
    for a child called nothing, so it is stripped once here rather than guarded
    at each of the pairs.

    API paths are left exactly as they arrive.  They are built by our own JS
    rather than typed, and `/api/set-browse/` has to keep reaching its handler
    so the answer is a 400 naming the empty code -- normalising it away would
    turn that into a bare 404.
    """
    if path.startswith("/api/"):
        return path
    return path.rstrip("/") or "/"


class PageParamError(ValueError):
    """A limit/offset the caller must fix. Surfaced as a 400, never clamped."""


def _parse_page_params(params: dict) -> tuple[int, int]:
    """Return (limit, offset) from query params, or raise PageParamError."""
    limit = _page_int(params, "limit", COLLECTION_LIMIT_DEFAULT)
    offset = _page_int(params, "offset", 0)
    if not 1 <= limit <= COLLECTION_LIMIT_MAX:
        raise PageParamError(f"limit must be between 1 and {COLLECTION_LIMIT_MAX}")
    if offset < 0:
        raise PageParamError("offset must be 0 or greater")
    return limit, offset


def _parse_known_total(params: dict) -> int | None:
    """Return the whole-result count the caller already holds, or None.

    `total` describes the result, not the window, so a client walking a result
    it is holding on screen receives the same number over and over -- and every
    window after the first re-derives it by walking the entire grouped body.
    Measured on 110,018 printings, one window at offset=50000 of an is:unowned
    result: 2251 ms for the page, 929 ms to count what the client already had
    (de-j9b).

    A caller that has the number says so and is given it back. Absent, the
    server counts as it always did -- a caller that opens a window cold has no
    number to echo, and taking `total` off later windows entirely would leave
    it no way to get one.
    """
    if not params.get("known_total", [""])[0].strip():
        return None
    total = _page_int(params, "known_total", 0)
    if total < 0:
        raise PageParamError("known_total must be 0 or greater")
    return total


def _page_int(params: dict, name: str, default: int) -> int:
    raw = params.get(name, [""])[0].strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise PageParamError(f"{name} must be an integer") from None


#: A set code as Scryfall and MTGJSON both write it: lowercase alphanumeric.
#: Length is deliberately unbounded -- codes have grown from three characters
#: to six and a cap here would reject a real set as malformed.
_SET_CODE_RE = re.compile(r"[a-z0-9]+")


def _parse_set_code(raw: str) -> str:
    """Return the canonical set code, or raise PageParamError.

    "Not cached (run `mtg cache all` to populate)" is the right answer only for
    a code that could name a set and does not.  `/sets/` asked for the empty
    code and got that message, which names a plausible wrong cause: it sends
    the reader to the catalogue -- a fetch, an import, a backfill -- while the
    fault is entirely in the URL.  An error that is trusted and wrong costs
    more than a generic one, so a code that cannot name a set is a 400 about
    the code and says nothing about the cache.
    """
    code = raw.strip().lower()
    if not _SET_CODE_RE.fullmatch(code):
        raise PageParamError(
            f"set code must be a non-empty alphanumeric code, got {raw!r}"
        )
    return code


def _parse_set_browse_params(params: dict):
    """Return the /api/set-browse view params, or raise PageParamError.

    Every unknown value is a 400 rather than a fallback to the default. A view
    that quietly ignored `sort=collector` would hand back a grid in the wrong
    order and look like the endpoint was broken; the caller can fix a typo, and
    cannot fix a silent one.
    """
    from mtg_collector.db.set_browse import (
        DEFAULT_SECTIONS,
        FILTERS,
        SECTIONS,
        SORT_KEYS,
        BrowseParams,
    )

    def _one(name: str, default: str, allowed) -> str:
        value = params.get(name, [""])[0].strip() or default
        if value not in allowed:
            raise PageParamError(f"{name} must be one of {', '.join(allowed)}")
        return value

    raw_sections = params.get("sections", [""])[0].strip()
    if raw_sections:
        sections = tuple(s.strip() for s in raw_sections.split(",") if s.strip())
        unknown = [s for s in sections if s not in SECTIONS]
        if unknown or not sections:
            raise PageParamError(f"sections must be a comma-separated subset of {', '.join(SECTIONS)}")
    else:
        sections = DEFAULT_SECTIONS

    return BrowseParams(
        sort=_one("sort", "number", SORT_KEYS),
        order=_one("order", "asc", ("asc", "desc")),
        filter=_one("filter", "all", FILTERS),
        sections=sections,
        q=params.get("q", [""])[0].strip(),
    )


class SetNotCached(LookupError):
    """A set with no cached card list, so no binder to show."""


def parse_set_browse_request(raw_set_code: str, params: dict) -> tuple:
    """(set_code, limit, offset, view) for set_browse_page, or PageParamError.

    ``params`` is the query string as ``parse_qs`` reads it. Apart from the
    read so that a bad request is refused without opening a database.
    """
    return (_parse_set_code(raw_set_code), *_parse_page_params(params),
            _parse_set_browse_params(params))


def set_browse_page(conn, set_code: str, limit: int, offset: int, view) -> dict:
    """What /api/set-browse and the MCP get_set_cards serve, or SetNotCached."""
    from mtg_collector.db.models import SetRepository
    from mtg_collector.db.set_browse import browse_set

    # A set with no cached card list has no binder to render, and inventing an
    # empty one would read as a set you own none of.
    if not SetRepository(conn).is_cards_cached(set_code):
        raise SetNotCached(f"Set '{set_code}' not cached (run `mtg cache all` to populate)")

    row = conn.execute("SELECT value FROM settings WHERE key = 'price_sources'").fetchone()
    first_source = (row["value"] if row else "tcg,ck").split(",")[0]
    return browse_set(conn, set_code, view, limit=limit, offset=offset,
                      display_source=first_source)


NO_BOOSTER_DATA = "AllPrintings.json not loaded — run: mtg data fetch"


def booster_pack(generator: PackGenerator, conn, set_code: str, product: str,
                 seed: int | None = None) -> dict:
    """What /api/generate and the MCP generate_booster serve."""
    result = generator.generate_pack(set_code, product, seed=seed)
    _bulk_attach_prices(conn, result["cards"])
    attach_browse_fields(conn, result["cards"])
    return result


def booster_sheets(generator: PackGenerator, conn, set_code: str, product: str,
                   sheet: str | None = None, cards: bool = True) -> dict:
    """What /api/sheets and the MCP get_booster_sheets serve."""
    result = generator.get_sheet_data(set_code, product, sheet=sheet, cards=cards)
    if cards:
        found = [c for entry in result["sheets"].values() for c in entry["cards"]]
        _bulk_attach_prices(conn, found)
        attach_browse_fields(conn, found)
    return result


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


class CrackPackHandler(BaseHTTPRequestHandler):
    """HTTP handler for crack-a-pack web UI."""

    @property
    def tenant_id(self):
        """The requesting tenant's database_id; None is single-tenant mode.

        Read from the tenant the front door bound for this request, never stored
        on the handler: the only thing image paths and OCR jobs are keyed on, and
        a value nobody had to remember to set cannot be left at None in multi mode
        (it was, and every image path fell through to the global directory).
        """
        tenant = current_tenant()
        return tenant.value if multitenant_enabled() else None

    # HTTP/1.1 keep-alive: reuses one TCP+TLS connection for the whole page's
    # assets instead of a fresh handshake per request. Requires Content-Length
    # on every response that has a body -- `_respond` sets it, and the 304 and
    # 416 paths deliberately do not, because neither carries one.
    protocol_version = "HTTP/1.1"

    def __init__(self, generator: PackGenerator, static_dir: Path, db_path: str, *args, **kwargs):
        self.generator = generator
        self.static_dir = static_dir
        self.db_path = db_path
        # Process-wide, not per-handler: a handler is constructed per request,
        # so a cache living here would re-hash every asset on every page load.
        self.assets = hasher_for(static_dir)
        super().__init__(*args, **kwargs)

    def _get_conn(self):
        """Get a DB connection, optionally ATTACHing a shared reference DB."""
        return tenant_connection(self.db_path, _shared_db_path)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = _normalize_page_path(parsed.path)
        params = parse_qs(parsed.query)

        page = match_page_route(path)
        if page is not None:
            self._serve_page(page)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("GET", path, params)
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("GET", path, params)
        elif path.startswith("/api/cubes"):
            self._cubes_route("GET", path, params)
        elif path == "/api/sets":
            self._api_sets()
        elif path == "/api/sets/index":
            self._api_sets_index()
        elif path == "/api/cached-sets":
            self._api_cached_sets()
        elif path == "/api/search-suggest":
            self._api_search_suggest(params)
        elif path == "/api/products":
            set_code = params.get("set", [""])[0]
            self._api_products(set_code)
        elif path == "/api/sheets":
            set_code = params.get("set", [""])[0]
            product = params.get("product", [""])[0]
            # A blank `sheet=` names no sheet, so it must not read as absent.
            sheet = parse_qs(parsed.query, keep_blank_values=True).get("sheet", [None])[0]
            cards = params.get("cards", [""])[0] != "0"
            self._api_sheets(set_code, product, sheet, cards)
        elif path.startswith("/api/collection/") and path.endswith("/history"):
            cid = path[len("/api/collection/"):-len("/history")]
            if cid.isdigit():
                self._api_collection_history(int(cid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/collection/copies":
            self._api_collection_copies(params)
        elif path == "/api/collection/growth":
            self._api_collection_growth(params)
        elif path == "/api/collection":
            self._api_collection(params)
        elif path == "/api/search":
            # Legacy alias for /api/collection, kept for external callers since
            # 24fc389. Not a redirect and not a second implementation: the same
            # handler runs, so both routes take the same params, the same page
            # bounds and the same response shape, and neither can drift from the
            # other. tests/integration/test_search_alias.py pins that. Anything
            # /api/search should do differently belongs in _api_collection.
            self._api_collection(params)
        elif path == "/api/wishlist":
            self._api_wishlist_list(params)
        elif path.startswith("/api/wishlist/") and path[len("/api/wishlist/"):].isdigit():
            self._api_wishlist_get(int(path[len("/api/wishlist/"):]))
        elif path == "/api/cards/by-name":
            self._api_card_by_name(params)
        elif path == "/api/cards/search":
            self._api_cards_search(params)
        elif path == "/api/card/by-set-cn":
            self._api_card_by_set_cn(params)
        elif path == "/api/card/page":
            self._api_card_page(params)
        elif path.startswith("/api/card/"):
            printing_id = path[len("/api/card/"):]
            self._api_card(printing_id)
        elif path.startswith("/api/set-browse/"):
            set_code = path[len("/api/set-browse/"):]
            self._api_set_browse(set_code, params)
        elif path in ("/api/batches", "/api/corner-batches"):
            self._api_batches_list(params)
        elif (path.startswith("/api/batches/") or path.startswith("/api/corner-batches/")) and path.endswith("/cards"):
            prefix = "/api/batches/" if path.startswith("/api/batches/") else "/api/corner-batches/"
            bid = path[len(prefix):-len("/cards")]
            if bid.isdigit():
                self._api_batch_cards(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/orders":
            self._api_orders_list(params)
        elif path.startswith("/api/orders/") and path.endswith("/cards"):
            oid = path[len("/api/orders/"):-len("/cards")]
            self._api_order_cards(int(oid))
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                self._api_order_get(int(oid))
        elif path == "/api/settings":
            self._api_get_settings()
        elif path == "/api/prices-status":
            self._api_prices_status()
        elif path.startswith("/api/price-history/"):
            parts = path[len("/api/price-history/"):].split("/", 1)
            if len(parts) == 2:
                self._api_price_history(parts[0], parts[1])
            else:
                self._send_json({"error": "Expected /api/price-history/{set_code}/{collector_number}"}, 400)
        elif path == "/api/shorten":
            self._api_shorten(params)
        # Ingest2 API routes
        elif path == "/api/ingest2/images":
            self._api_ingest2_images(params)
        elif path == "/api/ingest2/counts":
            self._api_ingest2_counts()
        elif path == "/api/ingest2/usage-stats":
            self._api_ingest2_usage_stats(params)
        elif path == "/api/ingest2/recent":
            self._api_ingest2_recent(params)
        elif path == "/api/ingest2/pending-disambiguation":
            self._api_ingest2_pending_disambiguation()
        elif path.startswith("/api/ingest2/images/"):
            image_id = path[len("/api/ingest2/images/"):]
            self._api_ingest2_image_detail(int(image_id))
        elif path.startswith("/api/ingest2/process/"):
            image_id = path[len("/api/ingest2/process/"):]
            self._api_ingest2_process_sse(int(image_id))
        elif path == "/api/ingest2/next-card":
            image_id = params.get("image_id", [""])[0]
            self._api_ingest2_next_card(int(image_id) if image_id else None)
        elif path.startswith("/api/ingest/image/"):
            filename = unquote(path[len("/api/ingest/image/"):])
            self._api_serve_image("ingest", filename)
        elif path.startswith("/api/source-image/"):
            self._api_serve_image("source", unquote(path[len("/api/source-image/"):]))
        # Sealed product API routes
        elif path == "/api/sealed/products/sets":
            self._api_sealed_products_sets()
        elif path.startswith("/api/sealed/products/") and path.endswith("/contents"):
            uuid = path[len("/api/sealed/products/"):-len("/contents")]
            self._api_sealed_product_contents(uuid)
        elif path.startswith("/api/sealed/products/"):
            uuid = path[len("/api/sealed/products/"):]
            self._api_sealed_product_detail(uuid)
        elif path == "/api/sealed/products":
            self._api_sealed_products(params)
        elif path == "/api/sealed/prices-status":
            self._api_sealed_prices_status()
        elif path.startswith("/api/sealed/prices/"):
            tcg_id = path[len("/api/sealed/prices/"):]
            self._api_sealed_price_history(tcg_id)
        elif path == "/api/sealed/collection/stats":
            self._api_sealed_collection_stats()
        elif path == "/api/sealed/collection":
            self._api_sealed_collection_list(params)
        # Deck Builder API routes
        elif path == "/api/deck-builder/commanders":
            self._api_builder_commanders(params)
        elif path == "/api/deck-builder/commanders/browse":
            self._api_builder_browse_commanders(params)
        elif path.startswith("/api/deck-builder/") and path.endswith("/search"):
            did = path[len("/api/deck-builder/"):-len("/search")]
            if did.isdigit():
                self._api_builder_search(int(did), params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith(("/build", "/owned")):
            did, _, what = path[len("/api/deck-builder/"):].rpartition("/")
            if did.isdigit():
                self._api_builder_page_read(int(did), what, params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/mana-analysis"):
            did = path[len("/api/deck-builder/"):-len("/mana-analysis")]
            if did.isdigit():
                self._api_builder_mana_analysis(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and not path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):]
            if did.isdigit():
                self._api_builder_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Printing API routes
        elif path.startswith("/api/printings/by-oracle/"):
            oracle_id = path[len("/api/printings/by-oracle/"):]
            self._api_printings_by_oracle(oracle_id)
        # Deck API routes
        elif path == "/api/decks/by-origin":
            self._api_deck_by_origin(params)
        elif path == "/api/decks":
            self._api_decks_list(params)
        elif path.startswith("/api/decks/") and path.endswith("/expected"):
            did = path[len("/api/decks/"):-len("/expected")]
            if did.isdigit():
                self._api_deck_expected_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/acquire"):
            did = path[len("/api/decks/"):-len("/acquire")]
            if did.isdigit():
                self._api_deck_acquire_preview(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/completeness"):
            did = path[len("/api/decks/"):-len("/completeness")]
            if did.isdigit():
                self._api_deck_completeness(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/validate"):
            did = path[len("/api/decks/"):-len("/validate")]
            if did.isdigit():
                self._api_deck_validate(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                self._api_deck_cards(int(did), params)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                self._api_deck_get(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Precon / Jumpstart import picker
        elif path == "/api/precons/sets":
            self._api_precons_sets(params)
        elif path == "/api/precons/decks":
            self._api_precons_decks(params)
        # Binder API routes
        elif path == "/api/binders":
            self._api_binders_list(params)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                self._api_binder_cards(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid = path[len("/api/binders/"):]
            if bid.isdigit():
                self._api_binder_get(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        # Collection view API routes
        elif path == "/api/views":
            self._api_views_list()
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                self._api_view_get(int(vid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/generate":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_generate(data)
        elif path == "/api/ingest2/upload":
            self._api_ingest2_upload()
        elif path == "/api/ingest2/set-params":
            self._api_ingest2_set_params()
        elif path == "/api/ingest2/confirm":
            self._api_ingest2_confirm()
        elif path == "/api/ingest2/skip":
            self._api_ingest2_skip()
        elif path == "/api/ingest2/correct":
            self._api_ingest2_correct()
        elif path == "/api/ingest2/search-card":
            self._api_ingest2_search_card()
        elif path == "/api/ingest2/update-cards":
            self._api_ingest2_update_cards()
        elif path == "/api/ingest2/add-card":
            self._api_ingest2_add_card()
        elif path == "/api/ingest2/remove-card":
            self._api_ingest2_remove_card()
        elif path == "/api/ingest2/delete":
            self._api_ingest2_delete()
        elif path == "/api/ingest2/reset":
            self._api_ingest2_reset()
        elif path == "/api/ingest2/refinish":
            self._api_ingest2_refinish()
        elif path == "/api/ingest2/batch-ingest":
            self._api_ingest2_batch_ingest()
        elif path == "/api/wishlist":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_wishlist_add(data)
        elif path == "/api/wishlist/bulk":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_wishlist_bulk_add(data)
        elif path == "/api/corners/detect":
            self._api_corners_detect()
        elif path == "/api/corners/commit":
            self._api_corners_commit()
        elif (path.startswith("/api/batches/") or path.startswith("/api/corner-batches/")) and path.endswith("/assign-deck"):
            prefix = "/api/batches/" if path.startswith("/api/batches/") else "/api/corner-batches/"
            bid = path[len(prefix):-len("/assign-deck")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_batch_assign_deck(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/batches/") and path.endswith("/update"):
            bid = path[len("/api/batches/"):-len("/update")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_batch_update(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path == "/api/ingest-ids/resolve":
            self._api_ingest_ids_resolve()
        elif path == "/api/ingest-ids/commit":
            self._api_ingest_ids_commit()
        elif path == "/api/order/parse":
            self._api_order_parse()
        elif path == "/api/order/resolve":
            self._api_order_resolve()
        elif path == "/api/order/commit":
            self._api_order_commit()
        elif path == "/api/orders":
            self._api_order_create()
        elif path.startswith("/api/collection/") and path.endswith("/receive"):
            cid = path[len("/api/collection/"):-len("/receive")]
            self._api_collection_receive(int(cid))
        elif path.startswith("/api/orders/") and path.endswith("/receive"):
            oid = path[len("/api/orders/"):-len("/receive")]
            self._api_order_receive(int(oid))
        elif path.startswith("/api/orders/") and path.endswith("/add-card"):
            oid = path[len("/api/orders/"):-len("/add-card")]
            self._api_order_add_card(int(oid))
        elif path.startswith("/api/wishlist/") and path.endswith("/fulfill"):
            wid = path[len("/api/wishlist/"):-len("/fulfill")]
            self._api_wishlist_fulfill(int(wid))
        elif path == "/api/collection":
            data = self._read_json_body()
            if data is None:
                return
            self._api_collection_add(data)
        elif path == "/api/collection/bulk-delete":
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_collection_bulk_delete(data)
        elif path.startswith("/api/collection/") and path.endswith("/dispose"):
            entry_id = path[len("/api/collection/"):-len("/dispose")]
            content_length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(content_length)
            try:
                data = json.loads(body)
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            self._api_collection_dispose(int(entry_id), data)
        elif path == "/api/import/parse":
            self._api_import_parse()
        elif path == "/api/import/resolve":
            self._api_import_resolve()
        elif path == "/api/import/commit":
            self._api_import_commit()
        # Sealed price fetch + TCGPlayer lookup
        elif path == "/api/sealed/from-tcgplayer":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_from_tcgplayer(data)
        # Sealed collection POST routes
        elif path == "/api/sealed/collection":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_add(data)
        elif path == "/api/sealed/open":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_open(data)
        elif path == "/api/sealed/jumpstart-crack":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_jumpstart_crack(data)
        elif path == "/api/sealed/collection/bulk-dispose":
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_bulk_dispose(data)
        elif path.startswith("/api/sealed/collection/") and path.endswith("/dispose"):
            entry_id = path[len("/api/sealed/collection/"):-len("/dispose")]
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_dispose(int(entry_id), data)
        # Deck Builder POST routes
        elif path == "/api/deck-builder":
            data = self._read_json_body()
            if data is None:
                return
            self._api_builder_create(data)
        elif path.startswith("/api/deck-builder/") and path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_add_card(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/sql-search"):
            did = path[len("/api/deck-builder/"):-len("/sql-search")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_sql_search(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/add-basics"):
            did = path[len("/api/deck-builder/"):-len("/add-basics")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_add_basics(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/bling"):
            did = path[len("/api/deck-builder/"):-len("/bling")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_bling(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Deck POST routes
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("POST", path, {})
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("POST", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("POST", path)
        elif path == "/api/decks":
            data = self._read_json_body()
            if data is None:
                return
            self._api_deck_create(data)
        elif path == "/api/precons/import":
            data = self._read_json_body()
            if data is None:
                return
            self._api_precons_import(data)
        elif path.startswith("/api/decks/") and path.endswith("/expected"):
            did = path[len("/api/decks/"):-len("/expected")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_set(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/acquire"):
            did = path[len("/api/decks/"):-len("/acquire")]
            if did.isdigit():
                self._api_deck_acquire(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/release"):
            did = path[len("/api/decks/"):-len("/release")]
            if did.isdigit():
                self._api_deck_release(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/materialize"):
            did = path[len("/api/decks/"):-len("/materialize")]
            if did.isdigit():
                # The body is optional: {"leave": [copy ids]} names free copies not to take.
                data = {}
                if int(self.headers.get("Content-Length", 0)):
                    data = self._read_json_body()
                    if data is None:
                        return
                self._api_deck_materialize(int(did), data.get("leave", []))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/reassemble"):
            did = path[len("/api/decks/"):-len("/reassemble")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_reassemble(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/add"):
            did = path[len("/api/decks/"):-len("/expected-cards/add")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_add(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/remove"):
            did = path[len("/api/decks/"):-len("/expected-cards/remove")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_remove(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/quantity"):
            did = path[len("/api/decks/"):-len("/cards/quantity")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_adjust_quantity(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/expected-cards/swap"):
            did = path[len("/api/decks/"):-len("/expected-cards/swap")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_expected_swap(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/lines/move"):
            did = path[len("/api/decks/"):-len("/lines/move")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_move_line(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/move"):
            did = path[len("/api/decks/"):-len("/cards/move")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_move_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/swap"):
            did = path[len("/api/decks/"):-len("/cards/swap")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_swap_copy(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards/by-name"):
            did = path[len("/api/decks/"):-len("/cards/by-name")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_add_card_by_name(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_add_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Binder POST routes
        elif path == "/api/binders":
            data = self._read_json_body()
            if data is None:
                return
            self._api_binder_create(data)
        elif path.startswith("/api/binders/") and path.endswith("/cards/move"):
            bid = path[len("/api/binders/"):-len("/cards/move")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_move_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_add_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        # Collection view POST routes
        elif path == "/api/views":
            data = self._read_json_body()
            if data is None:
                return
            self._api_view_create(data)
        elif path == "/api/set-value-data":
            data = self._read_json_body()
            if data is None:
                return
            self._api_set_value_data(data)
        # Jumpstart API routes
        elif path == "/api/jumpstart/find-card":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_find_card(data)
        elif path == "/api/jumpstart/insert-deck":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_insert_deck(data)
        elif path == "/api/jumpstart/printings-by-name":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_printings_by_name(data)
        elif path == "/api/jumpstart/sql-search":
            data = self._read_json_body()
            if data is None:
                return
            self._api_jumpstart_sql_search(data)
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/settings":
            self._api_put_settings()
        elif path.startswith("/api/wishlist/") and path[len("/api/wishlist/"):].isdigit():
            data = self._read_json_body()
            if data is None:
                return
            self._api_wishlist_update(int(path[len("/api/wishlist/"):]), data)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("PUT", path, {})
        elif path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("PUT", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("PUT", path)
        elif path.startswith("/api/deck-builder/") and path.endswith("/basics"):
            did = path[len("/api/deck-builder/"):-len("/basics")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_set_basics(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/category"):
            did = path[len("/api/deck-builder/"):-len("/category")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_set_category(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/plan"):
            did = path[len("/api/deck-builder/"):-len("/plan")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_save_plan(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/sealed/collection/"):
            entry_id = path[len("/api/sealed/collection/"):]
            data = self._read_json_body()
            if data is None:
                return
            self._api_sealed_collection_update(int(entry_id), data)
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_order_update(int(oid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/collection/"):
            entry_id = path[len("/api/collection/"):]
            if entry_id.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_collection_update(int(entry_id), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_update(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid, _, rest = path[len("/api/binders/"):].partition("/")
            copy_id = rest[len("cards/"):] if rest.startswith("cards/") else ""
            if bid.isdigit() and not rest:
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_update(int(bid), data)
            elif bid.isdigit() and copy_id.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_set_position(int(bid), int(copy_id), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_view_update(int(vid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)

        if path == "/api/boxes" or path.startswith("/api/boxes/"):
            self._boxes_route("DELETE", path)
        elif path.startswith("/api/cubes"):
            self._cubes_route("DELETE", path, params)
        elif path.startswith("/api/deck-groups"):
            self._deck_groups_route("DELETE", path, params)
        elif path.startswith("/api/sealed/collection/"):
            entry_id = path[len("/api/sealed/collection/"):]
            confirm = params.get("confirm", [""])[0]
            if confirm != "true":
                self._send_json({"error": "Must pass ?confirm=true"}, 400)
                return
            self._api_sealed_collection_delete(int(entry_id))
        elif path.startswith("/api/collection/") and not path.startswith("/api/collection/bulk"):
            entry_id = path[len("/api/collection/"):]
            confirm = params.get("confirm", [""])[0]
            if confirm != "true":
                self._send_json({"error": "Must pass ?confirm=true"}, 400)
                return
            self._api_collection_delete(int(entry_id))
        elif path.startswith("/api/wishlist/"):
            wid = path[len("/api/wishlist/"):]
            self._api_wishlist_delete(int(wid))
        elif path.startswith("/api/orders/"):
            oid = path[len("/api/orders/"):]
            if oid.isdigit():
                self._api_order_delete(int(oid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/deck-builder/") and path.endswith("/cards"):
            did = path[len("/api/deck-builder/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_builder_remove_card(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/") and path.endswith("/cards"):
            did = path[len("/api/decks/"):-len("/cards")]
            if did.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_deck_remove_cards(int(did), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/decks/"):
            did = path[len("/api/decks/"):]
            if did.isdigit():
                self._api_deck_delete(int(did))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/") and path.endswith("/cards"):
            bid = path[len("/api/binders/"):-len("/cards")]
            if bid.isdigit():
                data = self._read_json_body()
                if data is None:
                    return
                self._api_binder_remove_cards(int(bid), data)
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/binders/"):
            bid = path[len("/api/binders/"):]
            if bid.isdigit():
                self._api_binder_delete(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/views/"):
            vid = path[len("/api/views/"):]
            if vid.isdigit():
                self._api_view_delete(int(vid))
            else:
                self._send_json({"error": "Not found"}, 404)
        elif path.startswith("/api/batches/"):
            bid = path[len("/api/batches/"):]
            if bid.isdigit():
                self._api_batch_delete(int(bid))
            else:
                self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json({"error": "Not found"}, 404)

    _CONTENT_TYPES = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".ico": "image/x-icon",
        ".jpeg": "image/jpeg",
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".eot": "application/vnd.ms-fontobject",
        ".svg": "image/svg+xml",
    }

    def _serve_page(self, route: PageRoute):
        """Serve one page from the route table (see cli/page_routes.py)."""
        if route.init_data is None:
            self._serve_static(route.template)
        else:
            self._serve_static_with_data(route.template, getattr(self, route.init_data))

    def _respond(self, body: bytes, content_type: str, cache_control: str, *,
                 status: int = 200, ranges: bool = False):
        """The one way a body leaves this server (de-dai).

        Every caller names what the response IS -- a document, a
        content-addressed asset, an API payload -- and the caching rules follow
        from that.  Nobody passes a Cache-Control string any more, because the
        bug this replaces was a correct-looking string at the wrong call site.

        Handles, in order: conditional revalidation (If-None-Match -> 304), byte
        ranges, then content encoding.  A Range request forces identity so the
        range is always a range of the representation whose ETag we quote.
        """
        # A Range request forces identity: the range must be a range of the
        # representation whose ETag we quote, and the compressed one has a
        # different ETag by construction.
        ranging = status == 200 and ranges and bool(self.headers.get("Range"))
        encoding = None
        if not ranging and negotiate_gzip(
                self.headers.get("Accept-Encoding"), content_type, len(body)):
            encoding = "gzip"

        etag = compute_etag(body, encoding=encoding) if status == 200 else None

        def _common_headers():
            self.send_header("Cache-Control", cache_control)
            self.send_header("Vary", "Accept-Encoding")
            if etag:
                self.send_header("ETag", etag)

        if etag and etag_matches(self.headers.get("If-None-Match"), etag):
            # No body, and no Content-Length: a 304 describes a response the
            # client already holds, so quoting a length here would describe
            # bytes that are not on the wire.
            self.send_response(304)
            _common_headers()
            self.end_headers()
            return

        if encoding == "gzip":
            body = gzip.compress(body)

        if ranging:
            try:
                span = parse_range(self.headers.get("Range"), len(body))
            except RangeNotSatisfiable:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(body)}")
                self.send_header("Content-Length", "0")
                _common_headers()
                self.end_headers()
                return
            if span:
                start, end = span
                chunk = body[start:end + 1]
                self.send_response(206)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(body)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                _common_headers()
                self.end_headers()
                self.wfile.write(chunk)
                return

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        if encoding:
            self.send_header("Content-Encoding", encoding)
        elif ranges:
            # Advertised only on identity responses.  A client that ranged a
            # gzipped representation would be quoting an ETag we never minted.
            self.send_header("Accept-Ranges", "bytes")
        _common_headers()
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, filename: str):
        """Serve one file out of the static directory (de-l23 for the digest).

        `resolve` decides which file a URL names and whether the URL earned a
        promise; it answers None for a name that is not on disk *and* for a
        hashed URL whose digest no longer matches, both of which are the same
        404 to a client. Documents are rewritten on the way out so their asset
        references carry digests — see `static_assets.rewrite`.
        """
        asset = self.assets.resolve(filename)
        if asset is None:
            self._send_json({"error": "Not found"}, 404)
            return
        content = asset.path.read_bytes()
        content_type = self._CONTENT_TYPES.get(asset.path.suffix, "application/octet-stream")
        if content_type == "text/html; charset=utf-8":
            content = self.assets.rewrite(content)
        policy = CACHE_HASHED_ASSET if asset.content_addressed else CACHE_DOCUMENT
        self._respond(content, content_type, policy, ranges=True)

    def _serve_static_with_data(self, filename: str, data_fn):
        """Serve a static HTML file with /*INIT_DATA*/ replaced by JSON."""
        import json as _json
        filepath = self.static_dir / filename
        if not filepath.resolve().is_relative_to(self.static_dir.resolve()):
            self._send_json({"error": "Not found"}, 404)
            return
        if not filepath.is_file():
            self._send_json({"error": "Not found"}, 404)
            return
        html = filepath.read_text(encoding="utf-8")
        html = html.replace("/*INIT_DATA*/", _json.dumps(data_fn()))
        body = self.assets.rewrite(html.encode("utf-8"))
        self._respond(body, "text/html; charset=utf-8", CACHE_DOCUMENT)

    def _search_help_init_data(self):
        """The search registry `query_help` answers with, read as the page is served."""
        return load_keywords()

    def _api_sets(self):
        """Sets that have MTGJSON **booster data** — not every set that exists.

        `PackGenerator.list_sets()` reads `mtgjson_booster_configs`, so a set
        with no booster config is silently absent: Commander decks, Secret
        Lairs, Jumpstart-style products, most supplemental releases. That is
        correct for its caller, which needs a set you can open a pack from:
        `boosters.html` (/crack and /sheets). It would break on a rename,
        which is why this endpoint kept its path when `/api/sets/index` was added under it.

        For "every set the app has cards for", use `/api/sets/index` (whole
        rows, completion counts) or `/api/cached-sets` (code + name only).
        Neither goes through MTGJSON booster data.
        """
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        sets = self.generator.list_sets()
        self._send_json([{"code": code, "name": name} for code, name in sets])

    def _api_sets_index(self):
        """Every locally cached set with its completion counts, newest first.

        Backs the `/sets` page. Unpaginated: 993 sets qualify in prod and the
        set count is small and bounded, unlike collection rows.

        The population is `cards_fetched_at IS NOT NULL`, *not* `/api/sets` —
        that one is booster-data-only and drops any set without a booster
        config, which is most of what a binder holds.

        The query does no per-set work; see `db/set_index.py` for why that is
        load-bearing (21,460 ms as correlated subqueries, 39 ms aggregated
        once and joined).
        """
        from mtg_collector.db import set_index

        conn = self._get_conn()
        try:
            rows = set_index.set_index(conn)
        finally:
            conn.close()
        self._send_json(rows)

    def _api_cached_sets(self):
        """Return all sets whose card list has been fully cached."""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT set_code, set_name FROM sets WHERE cards_fetched_at IS NOT NULL ORDER BY set_name"
        )
        result = [{"code": row["set_code"], "name": row["set_name"]} for row in cursor]
        conn.close()
        self._send_json(result)

    def _api_search_suggest(self, params: dict):
        """Return autocomplete suggestions for a search keyword's value.

        Restricted to the user's actual collection corpus — suggestions only
        include values present on printings the user owns. Free-text keys
        (oracle, flavor) aren't supported because suggesting substrings
        from those isn't useful.
        """
        key = params.get("key", [""])[0].lower().strip()
        prefix = params.get("prefix", [""])[0].strip()
        limit = 12

        conn = self._get_conn()
        suggestions: list = []

        if key == "added":
            aliases = [
                ("today",     "today",     "Today (local)"),
                ("yesterday", "yesterday", "Yesterday (local)"),
                ("7d",        "7d",        "7 days ago"),
                ("30d",       "30d",       "30 days ago"),
                ("90d",       "90d",       "90 days ago"),
                ("1y",        "1y",        "1 year ago"),
            ]
            plow = prefix.lower()
            for value, label, hint in aliases:
                if not prefix or value.startswith(plow):
                    suggestions.append({"value": value, "label": label, "hint": hint})
            for row in conn.execute(
                "SELECT DISTINCT SUBSTR(acquired_at, 1, 4) AS y FROM collection "
                "WHERE acquired_at IS NOT NULL ORDER BY y DESC"
            ):
                y = row["y"]
                if y and (not prefix or y.startswith(prefix)):
                    suggestions.append({"value": y, "label": y, "hint": "Year"})
            for row in conn.execute(
                "SELECT DISTINCT SUBSTR(acquired_at, 1, 7) AS ym FROM collection "
                "WHERE acquired_at IS NOT NULL ORDER BY ym DESC LIMIT 36"
            ):
                ym = row["ym"]
                if ym and (not prefix or ym.startswith(prefix)):
                    suggestions.append({"value": ym, "label": ym, "hint": "Month"})

        elif key in ("artist", "a"):
            like = f"%{prefix}%"
            for row in conn.execute(
                "SELECT DISTINCT p.artist FROM printings p "
                "INNER JOIN collection c ON c.printing_id = p.printing_id "
                "WHERE p.artist IS NOT NULL AND p.artist LIKE ? COLLATE NOCASE "
                "ORDER BY p.artist LIMIT ?",
                (like, limit),
            ):
                artist = row[0]
                # Wrap in quotes if the artist name has whitespace.
                value = f'"{artist}"' if " " in artist else artist
                suggestions.append({"value": value, "label": artist, "hint": "Artist"})

        elif key in ("keyword", "kw"):
            like = f"%{prefix}%"
            for row in conn.execute(
                "SELECT DISTINCT je.value AS kw FROM cards card "
                "INNER JOIN printings p ON p.oracle_id = card.oracle_id "
                "INNER JOIN collection c ON c.printing_id = p.printing_id, "
                "json_each(card.keywords) je "
                "WHERE card.keywords IS NOT NULL AND card.keywords != '[]' "
                "AND je.value LIKE ? COLLATE NOCASE "
                "ORDER BY kw LIMIT ?",
                (like, limit),
            ):
                kw = row["kw"]
                value = f'"{kw}"' if " " in kw else kw
                suggestions.append({"value": value, "label": kw, "hint": "Keyword"})

        elif key == "set":
            like = f"%{prefix}%"
            plow = prefix.lower()
            for row in conn.execute(
                "SELECT DISTINCT p.set_code, s.set_name FROM printings p "
                "INNER JOIN collection c ON c.printing_id = p.printing_id "
                "LEFT JOIN sets s ON s.set_code = p.set_code "
                "WHERE p.set_code LIKE ? OR s.set_name LIKE ? COLLATE NOCASE "
                "ORDER BY s.set_name LIMIT ?",
                (like, like, limit),
            ):
                code = (row["set_code"] or "").lower()
                if not code or (prefix and not code.startswith(plow) and plow not in (row["set_name"] or "").lower()):
                    continue
                suggestions.append({"value": code, "label": code.upper(),
                                    "hint": row["set_name"] or ""})

        elif key == "deck":
            like = f"%{prefix}%"
            for row in conn.execute(
                "SELECT id, name FROM decks WHERE name LIKE ? COLLATE NOCASE "
                "ORDER BY name LIMIT ?",
                (like, limit),
            ):
                name = row["name"] or ""
                value = f'"{name}"' if " " in name else name
                suggestions.append({"value": value, "label": name, "hint": "Deck"})

        elif key == "binder":
            like = f"%{prefix}%"
            for row in conn.execute(
                "SELECT id, name FROM binders WHERE name LIKE ? COLLATE NOCASE "
                "ORDER BY name LIMIT ?",
                (like, limit),
            ):
                name = row["name"] or ""
                value = f'"{name}"' if " " in name else name
                suggestions.append({"value": value, "label": name, "hint": "Binder"})

        elif key == "box":
            for row in conn.execute(
                "SELECT id, name FROM boxes WHERE name LIKE ? COLLATE NOCASE "
                "ORDER BY name LIMIT ?",
                (f"%{prefix}%", limit),
            ):
                name = row["name"]
                value = f'"{name}"' if " " in name else name
                suggestions.append({"value": value, "label": name, "hint": "Box"})

        elif key == "cube":
            for row in conn.execute(
                "SELECT id, name FROM cubes WHERE name LIKE ? COLLATE NOCASE "
                "ORDER BY name LIMIT ?",
                (f"%{prefix}%", limit),
            ):
                name = row["name"]
                # A cube term reads a bare number as an id.
                value = f'"{name}"' if " " in name else name
                if name.isdecimal():
                    value = str(row["id"])
                suggestions.append({"value": value, "label": name, "hint": "Cube"})

        conn.close()
        self._send_json(suggestions[:limit])

    def _api_products(self, set_code: str):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        if not set_code:
            self._send_json({"error": "Missing 'set' parameter"}, 400)
            return
        products = self.generator.list_products(set_code)
        self._send_json(products)

    def _api_sheets(self, set_code: str, product: str, sheet: str | None = None,
                    cards: bool = True):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        if not set_code or not product:
            self._send_json({"error": "Missing 'set' or 'product' parameter"}, 400)
            return
        conn = self._get_conn()
        try:
            result = booster_sheets(self.generator, conn, set_code, product,
                                    sheet=sheet, cards=cards)
        except UnknownSheet as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()

        self._send_json(result)

    def _api_generate(self, data: dict):
        if not self.generator:
            self._send_json({"error": NO_BOOSTER_DATA}, 503)
            return
        set_code = data.get("set_code", "")
        product = data.get("product", "")
        if not set_code or not product:
            self._send_json({"error": "Missing set_code or product"}, 400)
            return
        seed = data.get("seed")
        if seed is not None:
            seed = int(seed)
        conn = self._get_conn()
        result = booster_pack(self.generator, conn, set_code, product, seed=seed)
        conn.close()

        self._send_json(result)

    def _api_collection(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_list(self._get_conn, params))

    def _api_card(self, printing_id: str):
        """Return full card data for a single printing by printing_id."""
        conn = self._get_conn()
        result = card_detail(conn, printing_id)
        conn.close()
        if result is None:
            self._send_json({"error": "Card not found"}, 404)
            return
        self._send_json(result)

    def _api_card_by_set_cn(self, params):
        """Return full card data for a printing looked up by set_code + collector_number."""
        set_code = params.get("set", [""])[0].lower()
        cn = params.get("cn", [""])[0]
        if not set_code or not cn:
            self._send_json({"error": "Missing set or cn parameter"}, 400)
            return

        from mtg_collector.db.models import PrintingRepository

        conn = self._get_conn()
        printing = PrintingRepository(conn).get_by_set_cn(set_code, cn)
        result = None if printing is None else card_detail(conn, printing.printing_id)
        conn.close()
        if result is None:
            self._send_json({"error": "Card not found"}, 404)
            return
        self._send_json(result)

    def _api_card_page(self, params):
        """The card page's read, for the card a link names: ``set`` and ``cn`` for one
        printing of it, or ``name``. ``printing_id`` is the named printing's, else null."""
        from mtg_collector.db.card_page import card_page, oracle_id_of_name
        from mtg_collector.db.models import PrintingRepository

        set_code = params.get("set", [""])[0].lower()
        cn = params.get("cn", [""])[0]
        name = params.get("name", [""])[0]
        if not name and not (set_code and cn):
            self._send_json({"error": "Missing set and cn, or name"}, 400)
            return
        conn = self._get_conn()
        printing_id = oracle_id = None
        if name:
            oracle_id = oracle_id_of_name(conn, name)
        else:
            printing = PrintingRepository(conn).get_by_set_cn(set_code, cn)
            if printing is not None:
                printing_id, oracle_id = printing.printing_id, printing.oracle_id
        page = None if oracle_id is None else card_page(conn, oracle_id)
        if not page or not page["printings"]:
            conn.close()
            self._send_json({"error": "Card not found"}, 404)
            return
        card = card_detail(conn, printing_id or page["printings"][0]["printing_id"])
        conn.close()
        self._send_json({"card": card, "printing_id": printing_id, **page})

    def _api_prices_status(self):
        conn = self._get_conn()
        log = conn.execute(
            "SELECT fetched_at FROM price_fetch_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        count = conn.execute("SELECT COUNT(*) FROM prices").fetchone()[0]
        conn.close()
        if log and count > 0:
            self._send_json({"available": True, "last_modified": log["fetched_at"]})
        else:
            self._send_json({"available": False, "last_modified": None})

    def _api_collection_growth(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_growth(self._get_conn, params))

    def _api_price_history(self, set_code: str, collector_number: str):
        """Return full price time series for a card."""
        conn = self._get_conn()
        history = price_history(conn, set_code, collector_number)
        conn.close()
        self._send_json(history)

    def _api_get_settings(self):
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        conn.close()
        self._send_json({row["key"]: row["value"] for row in rows})

    def _api_put_settings(self):
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()
        if data is None:
            return
        conn = self._get_conn()
        try:
            init_db(conn)
            for key, value in data.items():
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (str(key), str(value)),
                )
            conn.commit()
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        finally:
            conn.close()
        self._send_json({row["key"]: row["value"] for row in rows})

    # ── Ingest2 API endpoints (DB-backed) ──

    def _ingest2_db(self):
        """Get a DB connection with schema init."""
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        # FK setting handled by _get_conn (skipped when ATTACH'd shared DB).
        init_db(conn)
        return conn

    def _ingest2_run(self, step, *args):
        """Answer with what a shared ingest step returns, or with its refusal."""
        conn = self._ingest2_db()
        try:
            self._send_json(step(conn, *args))
        except IngestRefused as e:
            self._send_json({"error": str(e)}, e.status)
        finally:
            conn.close()

    def _api_ingest2_counts(self):
        """Return counts per status for badge display."""
        conn = self._ingest2_db()
        rows = conn.execute(
            "SELECT status, COUNT(*) as cnt FROM ingest_images GROUP BY status"
        ).fetchall()
        conn.close()
        counts = {row["status"]: row["cnt"] for row in rows}
        self._send_json(counts)

    def _api_ingest2_recent(self, params):
        """Return all non-INGESTED images with computed status info.

        Optional ?id=X filters to a single image (for per-image polling).
        """
        image_id = params.get("id", [None])[0]
        self._ingest2_run(
            recent_ingest_images, self.tenant_id, None if image_id is None else int(image_id))

    def _api_ingest2_usage_stats(self, params):
        """Aggregate API token usage and estimated cost for non-INGESTED images."""
        conn = self._ingest2_db()
        rows = conn.execute(
            """SELECT api_usage FROM ingest_images
               WHERE api_usage IS NOT NULL
               AND status != 'INGESTED'""",
        ).fetchall()
        conn.close()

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
        self._send_json({
            "images_with_usage": images_with_usage,
            "usage": totals,
            "estimated_cost_usd": round(estimated_cost, 6),
        })

    def _api_ingest2_pending_disambiguation(self):
        """Return flat list of all cards needing disambiguation across all images."""
        self._ingest2_run(pending_disambiguation)

    def _api_ingest2_images(self, params):
        """List images filtered by status."""
        status = params.get("status", [""])[0]
        conn = self._ingest2_db()
        if status:
            rows = conn.execute(
                "SELECT id, filename, stored_name, md5, status, mode, claude_result, error_message, created_at, updated_at FROM ingest_images WHERE status = ? ORDER BY id",
                (status,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, filename, stored_name, md5, status, mode, claude_result, error_message, created_at, updated_at FROM ingest_images ORDER BY id"
            ).fetchall()
        conn.close()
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
        self._send_json(result)

    def _api_ingest2_image_detail(self, image_id):
        """Get full state for one image."""
        conn = self._ingest2_db()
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
            self._send_json({"error": "Not found"}, 404)
            return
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
        self._send_json(img)

    def _api_ingest2_upload(self):
        """Upload files and create DB rows."""
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._send_json({"error": "Expected multipart/form-data"}, 400)
            return

        boundary = content_type.split("boundary=")[1].strip()
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        uploaded = []
        collisions = []
        parts = body.split(f"--{boundary}".encode())

        conn = self._ingest2_db()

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
                    conn, self.db_path, self.tenant_id, original_name, file_content, set_hint))
            except image_store.ImageExists:
                collisions.append(original_name)
            except IngestRefused as e:
                conn.close()
                self._send_json({"error": str(e)}, e.status)
                return

        conn.close()
        self._send_json({"uploaded": uploaded, "collisions": collisions})

    def _api_ingest2_set_params(self):
        """Set mode for an image."""
        data = self._read_json_body()
        if data is None:
            return
        image_id = data.get("image_id")
        conn = self._ingest2_db()
        updates = {}
        if "mode" in data:
            updates["mode"] = data["mode"]
        if updates:
            update_ingest_image(conn, image_id, **updates)
        conn.close()
        self._send_json({"ok": True})

    def _api_ingest2_process_sse(self, image_id):
        """SSE endpoint: process one image through OCR -> Claude -> DB lookup, DB-backed."""
        if not _can_process(self.tenant_id):
            self._send_json(_no_key_error(self.tenant_id, "card identification"), 503)
            return
        conn = self._ingest2_db()
        img = find_ingest_image(conn, image_id)
        if not img:
            conn.close()
            self._send_json({"error": "Image not found"}, 404)
            return

        # Stale processing recovery
        if img["status"] == "PROCESSING":
            from datetime import datetime, timezone

            updated = datetime.fromisoformat(img["updated_at"].replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - updated).total_seconds() > 600:
                update_ingest_image(conn, image_id, status="READY_FOR_OCR")
                img["status"] = "READY_FOR_OCR"

        if img["status"] not in ("READY_FOR_OCR",):
            conn.close()
            self._send_json({"error": f"Image status is {img['status']}, not READY_FOR_OCR"}, 400)
            return

        # Mark as processing
        update_ingest_image(conn, image_id, status="PROCESSING")

        # Set up SSE response
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        def send_event(event_type, data_obj):
            payload = f"event: {event_type}\ndata: {json.dumps(data_obj)}\n\n"
            try:
                self.wfile.write(payload.encode())
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass

        try:
            self._process_image2_sse(conn, image_id, img, send_event)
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

    def _process_image2_sse(self, conn, image_id, img, send_event):
        """Process a single image: OCR -> Claude -> DB lookup, streaming SSE events. DB-backed."""
        ocr_fragments, claude_cards, all_matches, all_crops, disambiguated, agent_trace, api_usage = _process_image_core(
            conn, image_id, img, send_event, self.tenant_id,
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

    def _api_ingest2_next_card(self, image_id):
        """Find the next undisambiguated card for an image. Auto-confirms single-candidate cards."""
        from mtg_collector.db.models import (
            CollectionEntry,
            CollectionRepository,
            PrintingRepository,
        )
        from mtg_collector.utils import now_iso

        conn = self._ingest2_db()
        img = find_ingest_image(conn, image_id)
        if not img:
            conn.close()
            self._send_json({"error": "Image not found"}, 404)
            return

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
            self._send_json({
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
            return

        # All cards done (possibly all auto-confirmed)
        if all(d is not None for d in disambiguated):
            update_ingest_image(conn, image_id, status="DONE")
            conn.commit()

        total_cards = len(disambiguated)
        total_done = sum(1 for s in disambiguated if s is not None)
        conn.close()
        self._send_json({"done": True, "total_cards": total_cards, "total_done": total_done, "auto_confirmed": auto_confirmed})

    def _api_ingest2_confirm(self):
        data = self._read_json_body()
        if data is None:
            return
        self._ingest2_run(
            confirm_card, data["image_id"], data["card_idx"], data["printing_id"],
            data.get("finish", "nonfoil"))

    def _api_ingest2_add_card(self):
        """Add a new card slot to an existing image and confirm it."""
        from mtg_collector.db.models import (
            CollectionEntry,
            CollectionRepository,
            PrintingRepository,
        )
        from mtg_collector.utils import now_iso

        data = self._read_json_body()
        if data is None:
            return

        image_id = data["image_id"]
        printing_id = data["printing_id"]
        finish = data.get("finish", "nonfoil")

        conn = self._ingest2_db()
        img = find_ingest_image(conn, image_id)
        if not img:
            conn.close()
            self._send_json({"error": "Image not found"}, 404)
            return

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
            self._send_json({"error": f"Printing {printing_id} not in local cache"}, 404)
            return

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

        self._send_json({"ok": True, "entry_id": entry_id, "name": name, "set_code": set_code, "card_idx": card_idx})

    def _api_ingest2_remove_card(self):
        """Remove a card slot from an image. If confirmed, also remove from collection."""
        from mtg_collector.db.models import CollectionRepository

        data = self._read_json_body()
        if data is None:
            return

        image_id = data["image_id"]
        card_idx = data["card_idx"]

        conn = self._ingest2_db()
        img = find_ingest_image(conn, image_id)
        if not img:
            conn.close()
            self._send_json({"error": "Image not found"}, 404)
            return

        disambiguated = json.loads(img["disambiguated"]) if img.get("disambiguated") else []
        scryfall_matches = json.loads(img["scryfall_matches"]) if img.get("scryfall_matches") else []
        claude_result = json.loads(img["claude_result"]) if img.get("claude_result") else []
        crops = json.loads(img["crops"]) if img.get("crops") else []

        if card_idx < 0 or card_idx >= len(disambiguated):
            conn.close()
            self._send_json({"error": "Invalid card index"}, 400)
            return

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
                    self._send_json({"error": str(e)}, 400)
                    return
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

        flags = _json_list(img, "picked_by_person")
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
        self._send_json({"ok": True, "removed_collection": removed_collection})

    def _api_ingest2_skip(self):
        """Skip a card."""
        data = self._read_json_body()
        if data is None:
            return

        def skip(conn):
            skip_card(conn, data["image_id"], data["card_idx"])
            return {"ok": True}

        self._ingest2_run(skip)

    def _api_ingest2_correct(self):
        data = self._read_json_body()
        if data is None:
            return
        self._ingest2_run(
            correct_card, data["image_id"], data["card_idx"], data["printing_id"],
            data.get("finish", "nonfoil"))

    def _api_ingest2_search_card(self):
        """Manual card search during disambiguation."""
        data = self._read_json_body()
        if data is None:
            return

        image_id = data.get("image_id")
        card_idx = data.get("card_idx")
        query = (data.get("query") or "").strip()

        if not query:
            self._send_json({"error": "Empty query"}, 400)
            return

        conn = self._ingest2_db()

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

        self._send_json({"candidates": formatted})

    def _api_ingest2_update_cards(self):
        """Stage 3.1: save corrected card list after count mismatch resolution."""
        data = self._read_json_body()
        if data is None:
            return

        image_id = data["image_id"]
        corrected_cards = data["cards"]  # [{name, set_code, collector_number, ...}]

        conn = self._ingest2_db()
        img = find_ingest_image(conn, image_id)
        if not img:
            conn.close()
            self._send_json({"error": "Image not found"}, 404)
            return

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

        self._send_json({"ok": True, "card_count": len(corrected_cards)})

    def _api_ingest2_reset(self):
        """Reset an image: clear all artifacts + ingest_cache, remove ingested collection entries, requeue for processing."""
        data = self._read_json_body()
        if data is None:
            return

        def reset(conn):
            reset_image(conn, self.db_path, self.tenant_id, data["image_id"])
            return {"ok": True, "processing": _can_process(self.tenant_id)}

        self._ingest2_run(reset)

    def _api_ingest2_refinish(self):
        """Remove all collection entries for an image so it reappears on Recents for finish re-selection."""
        data = self._read_json_body()
        if data is None:
            return

        def refinish(conn):
            refinish_image(conn, data["image_id"])
            return {"ok": True}

        self._ingest2_run(refinish)

    def _api_ingest2_batch_ingest(self):
        data = self._read_json_body()
        if data is None:
            return

        def file(conn):
            count, _ = file_ingest_images(
                conn, data.get("image_id"), data.get("assign_target", ""),
                data.get("assign_zone"))
            return {"ok": True, "count": count}

        self._ingest2_run(file)

    def _api_ingest2_delete(self):
        data = self._read_json_body()
        if data is None:
            return

        def delete(conn):
            delete_image(conn, self.tenant_id, data["image_id"])
            return {"ok": True}

        self._ingest2_run(delete)

    # ── Ingest image serving (shared by ingest2 frontend) ──

    # The cache window of the redirect: under the link's own life (LINK_EXPIRES),
    # so a browser never reuses a link S3 has already stopped honouring.
    _IMAGE_REDIRECT_CACHE = CACHE_IMAGE_REDIRECT

    def _api_serve_image(self, kind, name):
        """302 to a presigned S3 link, after proving the name is this tenant's row."""
        try:
            image_store._check_name(name)
        except ValueError:
            self._send_json({"error": "Not found"}, 404)
            return
        conn = self._get_conn()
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
            self._send_json({"error": "Not found"}, 404)
            return
        try:
            if not image_store.exists(self.tenant_id, kind, name):
                self._send_json({"error": "Not found"}, 404)
                return
            location = image_store.link(self.tenant_id, kind, name)
        except image_store.ImageStoreUnavailable as exc:
            self._send_json({"error": str(exc)}, 503)
            return
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Cache-Control", self._IMAGE_REDIRECT_CACHE)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # (Legacy session-based ingest pipeline removed — use ingest2 endpoints)

    # ── Order API endpoints ──

    def _api_orders_list(self, params: dict):
        """List orders with card counts: all, or those the query's filters keep."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        numbers = [n for v in params.get("order_numbers", []) for n in v.split(",") if n]
        try:
            orders = repo.list_all(
                source=params.get("source", [None])[0],
                order_numbers=numbers or None,
                pending=params.get("pending", [""])[0].lower() in ("1", "true"),
                since=params.get("since", [None])[0])
        except ValueError:
            self._send_json({"error": "since must be an ISO date, YYYY-MM-DD"}, 400)
            return
        finally:
            conn.close()
        self._send_json(orders)

    def _api_order_cards(self, order_id: int):
        """Get cards in an order."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        cards = with_rules(conn, repo.get_order_cards(order_id))
        conn.close()
        self._send_json(cards)

    def _api_order_get(self, order_id: int):
        """Get a single order by ID."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        init_db(conn)
        repo = OrderRepository(conn)
        order = repo.get(order_id)
        conn.close()
        if order is None:
            self._send_json({"error": "Not found"}, 404)
            return
        from dataclasses import asdict
        self._send_json(asdict(order))

    def _api_order_update(self, order_id: int, data: dict):
        """Update order metadata (partial update)."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                updated = OrderRepository(conn).update_fields(order_id, data)
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
            if not updated:
                self._send_json({"error": "Not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_collection_update(self, entry_id: int, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_update(self._get_conn, entry_id, data))

    def _api_order_delete(self, order_id: int):
        """Delete an order under the rule the /mcp `delete_order` tool follows."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                deleted = OrderRepository(conn).delete(order_id)
            except ValueError as e:
                self._send_json({"error": str(e)}, 409)
                return
            if not deleted:
                self._send_json({"error": "order not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"deleted": order_id})

    def _api_order_add_card(self, order_id: int):
        """Add a new card to an existing order."""
        from mtg_collector.db.models import OrderRepository, PrintingRepository
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()
        if data is None:
            return
        printing_id = data.get("printing_id")
        if not printing_id:
            self._send_json({"error": "printing_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            init_db(conn)
            try:
                finish = data.get("finish")
                if finish is None:
                    # Non-foil unless the printing comes only otherwise; an unknown
                    # printing is add_card's to refuse.
                    printing = PrintingRepository(conn).get(printing_id)
                    finishes = printing.finishes if printing else []
                    finish = finishes[0] if finishes and "nonfoil" not in finishes else "nonfoil"
                new_id = OrderRepository(conn).add_card(
                    order_id, printing_id, finish,
                    data.get("condition", "Near Mint"), data.get("purchase_price"))
            except LookupError as e:
                self._send_json({"error": str(e)}, 404)
                return
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"id": new_id})

    def _api_order_parse(self):
        """Parse order text into structured data."""
        data = self._read_json_body()
        if data is None:
            return
        self._send_json(ingest.parse_orders(data))

    def _api_order_resolve(self):
        """Resolve parsed orders against local card database."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(
            ingest.resolve_order_data, data.get("orders", []), data.get("corrections", []))

    def _api_order_commit(self):
        """Commit resolved orders to the database."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.commit_order_data, data)

    def _api_order_create(self):
        """Record an order typed by hand on the Orders page."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.create_hand_order, data)

    def _ingest_step(self, step, *args, answer=lambda result: result):
        """Run one services.ingest step on this request's database and send its answer."""
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            result = step(conn, *args)
        except ingest.IngestError as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()
        self._send_json(answer(result))

    def _api_collection_history(self, collection_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_history(self._get_conn, collection_id))


    def _api_collection_receive(self, collection_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_receive(self._get_conn, collection_id))

    def _api_order_receive(self, order_id: int):
        """Mark ordered cards in an order as owned. Accepts optional card_ids in JSON body."""
        from mtg_collector.db.models import OrderRepository
        from mtg_collector.db.schema import init_db
        data = self._read_json_body()  # None when no body — backward-compatible
        card_ids = data.get("card_ids") if data else None
        conn = self._get_conn()
        try:
            init_db(conn)
            repo = OrderRepository(conn)
            count = repo.receive_order(order_id, card_ids=card_ids)
            conn.commit()
        finally:
            conn.close()
        self._send_json({"received": count})

    # ── Corner Ingest API endpoints ──

    def _api_corners_detect(self):
        """Upload a photo, run Claude Vision corner detection, resolve cards."""
        try:
            require_recognition(self.tenant_id, "corner detection")
        except IngestRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._send_json({"error": "Expected multipart/form-data"}, 400)
            return

        boundary = content_type.split("boundary=")[1].strip()
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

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
            self._send_json({"error": "No image file found in upload"}, 400)
            return

        try:
            result = detect_card_corners(
                self._get_conn, self.tenant_id, original_name, file_content)
        except IngestRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        self._send_json(result)

    def _api_corners_commit(self):
        """Commit reviewed corner-detected cards to collection."""
        data = self._read_json_body()
        if data is None:
            return
        conn = self._get_conn()
        try:
            result = commit_corner_cards(conn, self.tenant_id, data)
        except IngestRefused as e:
            self._send_json({"error": str(e), **e.details}, e.status)
            return
        finally:
            conn.close()
        self._send_json(result)

    # ── Batch API endpoints ──

    def _api_batches_list(self, params=None):
        """List all batches with optional type filter."""
        from mtg_collector.db.models import BatchRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = BatchRepository(conn)
        batch_type = None
        if params and "type" in params:
            batch_type = params["type"][0]
        self._send_json(repo.list_all(batch_type=batch_type))
        conn.close()

    def _api_batch_cards(self, batch_id: int):
        """Get cards in a batch."""
        from mtg_collector.db.models import BatchRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = BatchRepository(conn)
        batch = repo.get(batch_id)
        if not batch:
            conn.close()
            self._send_json({"error": "Batch not found"}, 404)
            return
        cards = with_rules(conn, repo.get_cards(batch_id))
        for card in cards:
            # As the deck, binder and box card lists send them: prices as strings.
            card["tcg_price"] = None if card["tcg_price"] is None else str(card["tcg_price"])
            card["ck_price"] = None if card["ck_price"] is None else str(card["ck_price"])
        photos = ingest.batch_photos(conn, self.tenant_id, batch_id)
        conn.close()
        self._send_json({"batch": batch, "cards": cards, "photos": photos})

    def _api_batch_delete(self, batch_id: int):
        """DELETE /api/batches/:id — delete a batch and the cards it added.

        404 for an unknown batch, 409 once any of its cards or packs has moved.
        """
        self._ingest_step(ingest.delete_batch, batch_id)

    def _api_batch_assign_deck(self, batch_id: int, data: dict):
        """Retroactively assign a batch's cards to a deck."""
        self._ingest_step(
            ingest.assign_batch_to_deck, batch_id, data.get("deck_id"),
            data.get("deck_zone", "mainboard"),
            answer=lambda assigned: {"ok": True, "assigned": assigned})

    def _api_batch_update(self, batch_id: int, data: dict):
        """Update batch metadata (name, product_type, set_code, notes)."""
        self._ingest_step(ingest.update_batch, batch_id, data,
                          answer=lambda updated: {"ok": True, "updated": updated})

    # ── Manual ID Ingest API endpoints ──

    def _api_ingest_ids_resolve(self):
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.resolve_ids, data)

    def _api_ingest_ids_commit(self):
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.commit_ids, data)

    # ── CSV Import API endpoints ──

    def _api_import_parse(self):
        """Parse CSV text into structured rows."""
        data = self._read_json_body()
        if data is None:
            return
        try:
            parsed = ingest.parse_csv(data.get("text", ""), data.get("format", "auto"))
        except ingest.IngestError as e:
            self._send_json({"error": str(e)}, e.status)
            return
        self._send_json(parsed)

    def _api_import_resolve(self):
        """Resolve parsed CSV rows using local DB."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.resolve_csv, data)

    def _api_import_commit(self):
        """Commit resolved CSV import cards to the collection."""
        data = self._read_json_body()
        if data is None:
            return
        self._ingest_step(ingest.commit_csv, data)

    def _api_set_value_data(self, data):
        sets = data.get("sets", [])
        if not sets:
            self._send_json({"error": "Missing 'sets'"}, 400)
            return
        conn = self._get_conn()
        result = set_value_cards(
            conn, sets, data.get("source", "tcgplayer"), data.get("price_type", "normal"))
        conn.close()
        self._send_json(result)

    def _read_json_body(self):
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length == 0:
            return None
        body = self.rfile.read(content_length)
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON"}, 400)
            return None

    # ===== Deck API handlers =====

    def _api_decks_list(self, params: dict | None = None):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        self._send_json(repo.list_all((params or {}).get("q", [None])[0]))
        conn.close()

    def _cubes_route(self, method: str, path: str, params: dict | None = None):
        """/api/cubes[/:id[/list | /paste | /build | /hold | /release | /swap | /add-packs
        | /remove-packs | /lines/:oracle_id]] -- CRUDL plus the list ops.  DELETE takes packs=detach|delete."""
        parts = path[len("/api/cubes"):].strip("/").split("/") if path != "/api/cubes" else [""]
        cid = parts[0]
        action = parts[1] if len(parts) > 1 else ""
        oracle_id = parts[2] if len(parts) > 2 else ""
        shape = (action, bool(oracle_id))
        if cid and not cid.isdigit() or len(parts) > 3 or shape not in (
                ("", False), ("list", False), ("build", False), ("hold", False),
                ("release", False), ("swap", False), ("add-packs", False), ("remove-packs", False),
                ("paste", False), ("lines", True)):
            self._send_json({"error": "Not found"}, 404)
            return
        body = None
        if method in ("POST", "PUT"):
            body = self._read_json_body()
            if body is None:
                return
        from mtg_collector.db.models import CubePasteError, CubeRepository
        conn = self._get_conn()
        try:
            repo = CubeRepository(conn)
            try:
                status, out = self._cubes_dispatch(
                    repo, method, int(cid) if cid else None, action, oracle_id, body,
                    (params or {}).get("packs", [None])[0],
                    (params or {}).get("q", [None])[0])
            except CubePasteError as e:
                conn.rollback()
                self._send_json({"error": "Some lines could not be resolved",
                                 "details": e.details}, 400)
                return
            except ValueError as e:
                conn.rollback()
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json(out, status)

    @staticmethod
    def _cubes_dispatch(repo, method, cid, action, oracle_id, body, packs=None, q=None):
        not_allowed = (405, {"error": "Method not allowed"})
        if method in ("POST", "PUT") and not isinstance(body, dict):
            raise ValueError("the body must be a JSON object")
        if cid is None:
            if method == "GET":
                return 200, repo.list_all(q=q)
            if method == "POST":
                return 201, cube_page(repo, repo.add(body))
            return not_allowed
        if repo.get(cid) is None:
            return 404, {"error": "Cube not found"}
        if action == "list":
            if method != "PUT" or not isinstance(body.get("lines"), list):
                return (400, {"error": "PUT {lines: [...]} sets the whole list"}) \
                    if method == "PUT" else not_allowed
            repo.set_list(cid, body["lines"])
        elif action == "paste":
            if method != "POST":
                return not_allowed
            if not isinstance(body.get("decklist"), str):
                raise ValueError("decklist is required")
            repo.set_list_from_text(cid, body["decklist"])
        elif action == "build":
            if method != "POST":
                return not_allowed
            for key in ("set_code", "no_basics", "qty"):
                if key not in body:
                    raise ValueError(f"{key} is required")
            repo.build_from_rule(cid, body["set_code"], body["no_basics"], body["qty"])
        elif action in ("hold", "release"):
            ids = body.get("copy_ids")
            if method != "POST":
                return not_allowed
            if not isinstance(ids, list) or not all(
                    isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ValueError("copy_ids must be a list of copy ids")
            (repo.hold_copies if action == "hold" else repo.release_copies)(cid, ids)
        elif action == "swap":
            if method != "POST":
                return not_allowed
            repo.swap_copies(cid, body.get("swaps"))
        elif action in ("add-packs", "remove-packs"):
            ids = body.get("deck_ids")
            if method != "POST":
                return not_allowed
            if not isinstance(ids, list) or not ids or not all(
                    isinstance(i, int) and not isinstance(i, bool) for i in ids):
                raise ValueError("deck_ids must be a list of deck ids")
            (repo.add_packs if action == "add-packs" else repo.remove_packs)(cid, ids)
        elif action == "lines":
            if method != "PUT":
                return not_allowed
            if not isinstance(body.get("qty"), int):
                raise ValueError("qty is required")
            repo.set_line(cid, oracle_id, body["qty"], body.get("printing_id"))
        elif method == "GET":
            return 200, cube_page(repo, cid)
        elif method == "PUT":
            repo.update(cid, body)
        elif method == "DELETE":
            if packs is None:
                raise ValueError("packs=detach|delete is required")
            repo.delete(cid, packs)
            return 200, {"deleted": cid}
        else:
            return not_allowed
        return 200, cube_page(repo, cid)

    def _deck_groups_route(self, method: str, path: str, params: dict):
        """/api/deck-groups[/:id[/release]] -- full CRUDL plus release-all."""
        rest = path[len("/api/deck-groups"):].strip("/")
        gid, _, action = rest.partition("/")
        if gid and not gid.isdigit() or action not in ("", "release"):
            self._send_json({"error": "Not found"}, 404)
            return
        body = None
        if method in ("POST", "PUT"):
            body = self._read_json_body()
            if body is None:
                return
        from mtg_collector.db.models import DeckGroupRepository
        conn = self._get_conn()
        try:
            repo = DeckGroupRepository(conn)
            try:
                status, out = self._deck_groups_dispatch(
                    repo, method, int(gid) if gid else None, action, body, params)
            except ValueError as e:
                conn.rollback()
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json(out, status)

    @staticmethod
    def _deck_groups_dispatch(repo, method, gid, action, body, params):
        missing = (404, {"error": "Deck group not found"})
        if gid is None:
            if method == "GET":
                return 200, repo.list_all()
            if method == "POST":
                return 201, repo.get(repo.add(body))
            return 405, {"error": "Method not allowed"}
        if repo.get(gid) is None:
            return missing
        if action == "release":
            if method != "POST":
                return 405, {"error": "Method not allowed"}
            return 200, {"released": repo.release_all(gid), "group": repo.get(gid)}
        if method == "GET":
            return 200, {**repo.get(gid), "decks": repo.decks_of(gid)}
        if method == "PUT":
            repo.update(gid, body)
            return 200, repo.get(gid)
        if method == "DELETE":
            mode = params.get("decks", [None])[0]
            if mode is None:
                raise ValueError("decks=ungroup|delete_decks is required")
            return 200, repo.delete(gid, mode)
        return 405, {"error": "Method not allowed"}

    def _api_deck_by_origin(self, params: dict):
        set_code = params.get("set_code", [None])[0]
        theme = params.get("theme", [None])[0]
        if not set_code or not theme:
            self._send_json({"error": "set_code and theme are required"}, 400)
            return
        variation = params.get("variation", [None])[0]
        if variation is not None:
            variation = int(variation)
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        deck = repo.find_by_origin(set_code, theme, variation)
        conn.close()
        self._send_json(deck)

    # ---------- Precon / Jumpstart import picker ----------

    # Jumpstart decks go in their own kind because of the variant grouping;
    # everything else (including types MTGJSON adds in the future) lives under
    # "precon".  The precon predicate is the complement: type IS NULL OR type
    # NOT IN _JUMPSTART_TYPES.  type IS NULL is required because data_cmd.py
    # writes deck.get("type"), which is None when the field is absent, and a
    # bare NOT IN evaluates to NULL for those rows, silently dropping them.
    _JUMPSTART_TYPES = JUMPSTART_TYPES

    def _precon_kind_predicate(self, kind: str, col: str = "type") -> tuple:
        """Return (WHERE predicate SQL, bind params) for a deck-kind filter."""
        placeholders = ",".join("?" * len(self._JUMPSTART_TYPES))
        if kind == "jumpstart":
            return f"{col} IN ({placeholders})", self._JUMPSTART_TYPES
        return f"({col} IS NULL OR {col} NOT IN ({placeholders}))", self._JUMPSTART_TYPES

    def _api_precons_sets(self, params: dict):
        """List sets that have decks of the requested kind, with deck counts.

        Query params: kind=jumpstart|precon (default: precon)
        """
        kind = params.get("kind", ["precon"])[0]
        predicate, bind_params = self._precon_kind_predicate(kind, col="d.type")
        conn = self._get_conn()
        rows = conn.execute(
            f"""SELECT d.set_code, COALESCE(s.set_name, d.set_code) AS set_name,
                       COUNT(*) AS deck_count
                FROM mtgjson_decks d
                LEFT JOIN sets s ON s.set_code = d.set_code
                WHERE {predicate}
                GROUP BY d.set_code
                ORDER BY MAX(d.release_date) DESC, set_name""",
            bind_params,
        ).fetchall()
        conn.close()
        self._send_json([dict(r) for r in rows])

    def _api_precons_decks(self, params: dict):
        """List decks in a set, grouped by base_name for jumpstart.

        Query params: set_code=X (required), kind=jumpstart|precon (default: precon)

        For jumpstart groups with multiple variations, each variation carries a
        `distinct` list: the card names (or "N× Name" for quantity differences)
        that are present in this variation but absent from at least one sibling.
        """
        set_code = params.get("set_code", [None])[0]
        if not set_code:
            self._send_json({"error": "set_code is required"}, 400)
            return
        kind = params.get("kind", ["precon"])[0]
        if kind == "jumpstart":
            from mtg_collector.services import sealed

            conn = self._get_conn()
            groups = sealed.jumpstart_themes(conn, set_code)
            conn.close()
            self._send_json(groups)
            return
        predicate, bind_params = self._precon_kind_predicate(kind)
        conn = self._get_conn()
        rows = conn.execute(
            f"""SELECT name, base_name, variation, type, main_count, release_date,
                       deck_data
                FROM mtgjson_decks
                WHERE set_code = ? AND {predicate}
                ORDER BY base_name, variation, name""",
            (set_code.lower(), *bind_params),
        ).fetchall()

        conn.close()
        self._send_json([
            {
                "name": r["name"],
                "type": r["type"],
                "main_count": r["main_count"],
                "release_date": r["release_date"],
            }
            for r in rows
        ])

    def _api_precons_import(self, data: dict):
        """Create a new deck from a known MTGJSON decklist.

        Body: {set_code, deck_name, custom_name?, sleeve_color?, deck_box?, storage_location?, state?}

        Always populates deck_expected_cards from the MTGJSON deck data.
        UUIDs that can't be resolved to a local printing are reported in
        the response under `unresolved` but do not abort the import — the
        user can populate those cards manually or run `mtg cache all`.
        """
        set_code = (data.get("set_code") or "").lower()
        deck_name = data.get("deck_name")
        if not set_code or not deck_name:
            self._send_json(
                {"error": "set_code and deck_name are required"}, 400)
            return

        conn = self._get_conn()
        try:
            row = conn.execute(
                """SELECT set_code, name, base_name, variation, type, deck_data
                   FROM mtgjson_decks WHERE set_code = ? AND name = ?""",
                (set_code, deck_name),
            ).fetchone()
            if not row:
                self._send_json(
                    {"error": f"No MTGJSON deck '{deck_name}' in set {set_code}"},
                    404)
                return

            set_name_row = conn.execute(
                "SELECT set_name FROM sets WHERE set_code = ?", (set_code,)
            ).fetchone()
            set_name = set_name_row["set_name"] if set_name_row else set_code.upper()

            zones = json.loads(row["deck_data"])
            # Resolve each UUID through mtgjson_uuid_map → printings.
            # isFoil is carried so foil cards in precons acquire with the right finish.
            uuids = []
            for zone in ("mainBoard", "sideBoard", "commander"):
                for c in zones.get(zone, []):
                    uuids.append((zone, c["uuid"], c.get("count", 1), c.get("isFoil", False)))

            if uuids:
                placeholders = ",".join("?" * len(uuids))
                resolved = conn.execute(
                    f"""SELECT m.uuid, p.printing_id
                        FROM mtgjson_uuid_map m
                        JOIN printings p ON p.set_code = m.set_code
                                        AND p.collector_number = m.collector_number
                        WHERE m.uuid IN ({placeholders})""",
                    [u[1] for u in uuids],
                ).fetchall()
                uuid_to_pid = {r["uuid"]: r["printing_id"] for r in resolved}
            else:
                uuid_to_pid = {}

            ZONE_MAP = {"mainBoard": "mainboard", "sideBoard": "sideboard",
                        "commander": "commander"}
            expected = []
            unresolved = []
            for zone, uuid, count, is_foil in uuids:
                pid = uuid_to_pid.get(uuid)
                if pid is None:
                    unresolved.append({"zone": zone, "uuid": uuid, "count": count})
                    continue
                entry = {
                    "printing_id": pid,
                    "zone": ZONE_MAP[zone],
                    "quantity": count,
                }
                if is_foil:
                    entry["finish"] = "foil"
                expected.append(entry)

            # Build deck record.
            from mtg_collector.db.models import Deck, DeckRepository
            repo = DeckRepository(conn)
            base_name = row["base_name"]
            variation = row["variation"]
            deck_type = row["type"] or ""
            is_jumpstart = "jumpstart" in deck_type.lower()
            default_label = f"{deck_name} ({set_name})"
            name = (data.get("custom_name") or "").strip() or default_label
            fmt = data.get("format")
            if not fmt and is_jumpstart:
                fmt = "jumpstart"
            elif not fmt and "commander" in deck_type.lower():
                fmt = "commander"
            deck = Deck(
                id=None,
                name=name,
                description=data.get("description") or deck_type or None,
                format=fmt,
                is_precon=True,
                sleeve_color=data.get("sleeve_color"),
                deck_box=data.get("deck_box"),
                storage_location=data.get("storage_location"),
                origin_set_code=set_code,
                origin_theme=base_name,
                origin_variation=variation,
                state_id=_resolve_state_id(data.get("state", "idea")),
            )
            deck_id = repo.add(deck)
            if expected:
                repo.set_expected_cards(deck_id, expected)
            # A list with no commander zone entry still names its commander.
            repo.record_commander(deck_id)
            conn.commit()
            created = repo.get(deck_id)
        finally:
            conn.close()

        self._send_json({
            "deck": created,
            "expected_count": len(expected),
            "unresolved": unresolved,
        }, 201)

    def _api_deck_get(self, deck_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        deck = repo.get(deck_id)
        conn.close()
        if deck is None:
            self._send_json({"error": "Deck not found"}, 404)
            return
        self._send_json(deck)

    def _api_deck_create(self, data: dict):
        conn = self._get_conn()
        try:
            try:
                result = create_deck(conn, data)
            except DeckCreateRefused as e:
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json(result, 201)

    def _api_deck_update(self, deck_id: int, data: dict):
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            if not repo.get(deck_id):
                self._send_json({"error": "Deck not found"}, 404)
                return
            if "state" in data:
                data["state_id"] = _resolve_state_id(data.pop("state"))
            try:
                repo.update(deck_id, data)
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
            conn.commit()
            result = repo.get(deck_id)
        finally:
            conn.close()
        self._send_json(result)

    def _api_deck_delete(self, deck_id: int):
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            if not repo.delete(deck_id):
                self._send_json({"error": "Deck not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    @staticmethod
    def _finish_deck_cards(cards: list) -> list:
        """Normalise the rows both deck endpoints send.

        Prices and ck_url arrive on the row from the query's enrichment joins
        (mtg_collector/db/enrich.py).  They used to be two follow-up passes in
        _api_deck_cards, whose `IN (...)` clauses were sized by the deck; that
        shape is gone from /api/collection and from here for the same reason,
        and the ck_url the joins resolve is the one the collection list and the
        card detail page show for the same double-faced card.  As on
        /api/collection, the payload carries prices as strings.
        """
        for card in cards:
            card["layout"] = card.get("layout") or "normal"
            card["tcg_price"] = None if card["tcg_price"] is None else str(card["tcg_price"])
            card["ck_price"] = None if card["ck_price"] is None else str(card["ck_price"])
        return cards

    def _api_deck_cards(self, deck_id: int, params: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        zone = params.get("zone", [None])[0]
        cards = self._finish_deck_cards(with_rules(conn, repo.get_cards_for_state(deck_id, zone=zone)))
        conn.close()
        self._send_json(cards)

    def _api_deck_add_cards(self, deck_id: int, data: dict):
        collection_ids = data.get("collection_ids", [])
        zone = data.get("zone", "mainboard")
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            count = repo.add_cards(deck_id, collection_ids, zone=zone)
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_deck_add_card_by_name(self, deck_id: int, data: dict):
        name = data.get("name", "").strip()
        if not name:
            self._send_json({"error": "name is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            added = repo.add_card_by_name(deck_id, name)
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, **added})

    def _api_deck_remove_cards(self, deck_id: int, data: dict):
        collection_ids = data.get("collection_ids", [])
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            count = repo.remove_cards(deck_id, collection_ids)
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_deck_adjust_quantity(self, deck_id: int, data: dict):
        """Adjust card quantity by +1 or -1. Works for all deck states."""
        printing_id = data.get("printing_id")
        zone = data.get("zone", "mainboard")
        delta = data.get("delta")
        if not printing_id or delta not in (1, -1):
            self._send_json({"error": "printing_id and delta (+1/-1) required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            result = repo.adjust_card_quantity(deck_id, printing_id, zone, delta)
            conn.commit()
        except (ValueError, Exception) as e:
            conn.close()
            code = 409 if isinstance(e, ValueError) else 500
            self._send_json({"error": str(e)}, code)
            return
        conn.close()
        self._send_json(result)

    def _api_deck_move_cards(self, deck_id: int, data: dict):
        collection_ids = data.get("collection_ids", [])
        zone = data.get("zone", "mainboard")
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            count = repo.move_cards(collection_ids, deck_id, zone=zone)
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_deck_swap_copy(self, deck_id: int, data: dict):
        out_copy, in_copy = data.get("out_copy_id"), data.get("in_copy_id")
        if not isinstance(out_copy, int) or not isinstance(in_copy, int):
            self._send_json({"error": "out_copy_id and in_copy_id are required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        try:
            DeckRepository(conn).swap_copy(deck_id, out_copy, in_copy)
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_deck_move_line(self, deck_id: int, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository, LineMoveInvalid
        repo = DeckRepository(conn)
        try:
            moved = repo.move_line(
                deck_id, data.get("printing_id"), data.get("from_zone"), data.get("zone"),
                data.get("not_on_list", False))
            conn.commit()
        except LineMoveInvalid as e:
            self._send_json({"error": str(e)}, 400)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, **moved})

    def _api_deck_expected_get(self, deck_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        cards = repo.get_expected_cards(deck_id)
        conn.close()
        self._send_json(cards)

    def _api_deck_expected_set(self, deck_id: int, data: dict):
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            if not repo.get(deck_id):
                self._send_json({"error": "Deck not found"}, 404)
                return

            if "decklist" in data:
                # Parse text decklist and resolve to printing_ids
                from mtg_collector.db.models import CardRepository, PrintingRepository
                from mtg_collector.importers.decklist import parse_line
                card_repo = CardRepository(conn)
                printing_repo = PrintingRepository(conn)
                lines = data["decklist"].strip().split("\n")
                cards = []
                errors = []
                for i, line in enumerate(lines, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        parsed = parse_line(line, i)
                    except ValueError as e:
                        errors.append(str(e))
                        continue
                    name = parsed["Name"]
                    set_code = (parsed.get("Edition") or "").strip().lower() or None
                    cn = parsed.get("Collector Number") or None
                    qty = int(parsed.get("Count", 1))
                    # Resolve card: try set+CN first, then name lookup
                    printing_id = None
                    if set_code and cn:
                        p = printing_repo.get_by_set_cn(set_code, cn)
                        if p:
                            printing_id = p.printing_id
                    if not printing_id:
                        card = card_repo.get_by_name(name) or card_repo.search_by_name(name)
                        if card:
                            # Prefer owned printing, fallback to most recent non-digital
                            owned = conn.execute(
                                """SELECT p.printing_id FROM collection col
                                   JOIN printings p ON col.printing_id = p.printing_id
                                   JOIN sets s ON p.set_code = s.set_code
                                   WHERE p.oracle_id = ? AND col.status = 'owned'
                                   ORDER BY s.released_at DESC LIMIT 1""",
                                (card.oracle_id,),
                            ).fetchone()
                            if owned:
                                printing_id = owned[0]
                            else:
                                printings = printing_repo.get_by_oracle_id(card.oracle_id)
                                if printings:
                                    printing_id = printings[0].printing_id
                    if not printing_id:
                        errors.append(f"Line {i}: card not found: {name}")
                        continue
                    cards.append({
                        "printing_id": printing_id,
                        "zone": "mainboard",
                        "quantity": qty,
                    })
                if errors:
                    self._send_json({"error": "Some cards could not be resolved",
                                     "details": errors}, 400)
                    return
                count = repo.set_expected_cards(deck_id, cards)
            elif "cards" in data:
                count = repo.set_expected_cards(deck_id, data["cards"])
            else:
                self._send_json({"error": "Provide 'cards' or 'decklist'"}, 400)
                return

            conn.commit()
            result = repo.get_expected_cards(deck_id)
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count, "cards": result})

    def _api_deck_expected_add(self, deck_id: int, data: dict):
        """Add cards to an idea/ready deck's expected list by printing_id."""
        printing_ids = data.get("printing_ids", [])
        zone = data.get("zone", "mainboard")
        if not printing_ids:
            self._send_json({"error": "printing_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            count = repo.add_expected_cards(deck_id, printing_ids, zone)
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_deck_expected_remove(self, deck_id: int, data: dict):
        """Remove entries from a deck's expected list.

        Accepts either a specific printing_id, or an oracle_id + zone to
        drop every printing of that card in the given zone (used by the
        completeness UI, which groups by oracle_id).
        """
        printing_id = data.get("printing_id")
        oracle_id = data.get("oracle_id")
        zone = data.get("zone", "mainboard")
        if not printing_id and not oracle_id:
            self._send_json(
                {"error": "printing_id or oracle_id is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        try:
            if printing_id:
                count = repo.remove_expected_cards(deck_id, [printing_id])
            else:
                count = repo.remove_expected_cards_by_oracle(
                    deck_id, oracle_id, zone)
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True, "removed": count})

    def _api_printings_by_oracle(self, oracle_id: str):
        """Return all printings for an oracle_id with set name and owned count."""
        conn = self._get_conn()
        # `+` keeps the status term off its index: see docs/agents/queries.md.
        rows = conn.execute(
            """SELECT p.printing_id, p.oracle_id, p.set_code,
                      p.collector_number, p.rarity, p.image_uri, p.finishes,
                      s.set_name,
                      (SELECT COUNT(*) FROM collection c
                       WHERE c.printing_id = p.printing_id
                       AND +c.status = 'owned') as owned_count
               FROM printings p
               JOIN sets s ON p.set_code = s.set_code
               WHERE p.oracle_id = ? AND s.digital = 0
               ORDER BY s.released_at DESC, p.collector_number""",
            (oracle_id,),
        ).fetchall()
        conn.close()
        self._send_json([dict(r) for r in rows])

    def _api_deck_expected_swap(self, deck_id: int, data: dict):
        """Swap one printing for another in a deck's expected list."""
        old_pid = data.get("old_printing_id")
        new_pid = data.get("new_printing_id")
        if not old_pid or not new_pid:
            self._send_json(
                {"error": "old_printing_id and new_printing_id required"}, 400)
            return
        conn = self._get_conn()
        try:
            old = conn.execute(
                "SELECT oracle_id FROM printings WHERE printing_id = ?",
                (old_pid,),
            ).fetchone()
            new = conn.execute(
                "SELECT oracle_id FROM printings WHERE printing_id = ?",
                (new_pid,),
            ).fetchone()
            if not old or not new:
                self._send_json({"error": "Printing not found"}, 404)
                return
            if old["oracle_id"] != new["oracle_id"]:
                self._send_json(
                    {"error": "Printings must be the same card"}, 400)
                return
            row = conn.execute(
                "SELECT zone, quantity FROM deck_expected_cards "
                "WHERE deck_id = ? AND printing_id = ?",
                (deck_id, old_pid),
            ).fetchone()
            if not row:
                self._send_json({"error": "Card not in expected list"}, 404)
                return
            zone, quantity = row["zone"], row["quantity"]
            conn.execute(
                "DELETE FROM deck_expected_cards "
                "WHERE deck_id = ? AND printing_id = ?",
                (deck_id, old_pid),
            )
            conn.execute(
                "INSERT OR REPLACE INTO deck_expected_cards "
                "(deck_id, printing_id, zone, quantity) VALUES (?, ?, ?, ?)",
                (deck_id, new_pid, zone, quantity),
            )
            conn.execute(
                "DELETE FROM deck_cards "
                "WHERE deck_id = ? AND printing_id = ? "
                "AND collection_id IS NULL",
                (deck_id, old_pid),
            )
            conn.execute(
                "INSERT INTO deck_cards "
                "(deck_id, printing_id, collection_id, zone, quantity) "
                "VALUES (?, ?, NULL, ?, ?)",
                (deck_id, new_pid, zone, quantity),
            )
            if zone == "commander":
                from mtg_collector.db.models import DeckRepository
                DeckRepository(conn).record_commander(deck_id)
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_deck_completeness(self, deck_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            conn.close()
            self._send_json({"error": "Deck not found"}, 404)
            return
        result = repo.get_deck_completeness(deck_id)
        conn.close()
        self._send_json(result)

    def _api_deck_acquire_preview(self, deck_id: int):
        """GET /api/decks/:id/acquire — return previous acquisitions without modifying anything."""
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        if not repo.get(deck_id):
            conn.close()
            self._send_json({"error": "Deck not found"}, 404)
            return
        previous_rows = conn.execute(
            "SELECT id, created_at, card_count FROM batches "
            "WHERE batch_type = 'deck_acquire' AND deck_id = ? "
            "ORDER BY created_at DESC",
            (deck_id,),
        ).fetchall()
        conn.close()
        self._send_json({
            "previous": [
                {"batch_id": r["id"], "created_at": r["created_at"], "card_count": r["card_count"]}
                for r in previous_rows
            ]
        })

    def _api_deck_acquire(self, deck_id: int):
        """POST /api/decks/:id/acquire — add expected cards to the collection."""
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            deck = repo.get(deck_id)
            if not deck:
                self._send_json({"error": "Deck not found"}, 404)
                return
            if not repo.cards_to_acquire(deck_id):
                self._send_json({"error": "Deck has no expected cards"}, 400)
                return
            result = repo.acquire_expected_cards(deck_id)
            conn.commit()
        finally:
            conn.close()
        self._send_json(result)

    def _api_deck_release(self, deck_id: int):
        """POST /api/decks/:id/release — what the /mcp `release_deck` tool does."""
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            if not repo.get(deck_id):
                self._send_json({"error": "Deck not found"}, 404)
                return
            released = repo.release(deck_id)
            conn.commit()
            deck = repo.get(deck_id)
        finally:
            conn.close()
        self._send_json({"released": released, "deck": deck})

    def _api_deck_validate(self, deck_id: int):
        """GET /api/decks/:id/validate — what the /mcp `validate_deck` tool answers."""
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            result = DeckRepository(conn).validate(deck_id)
        finally:
            conn.close()
        if result is None:
            self._send_json({"error": "Deck not found"}, 404)
            return
        self._send_json(result)

    def _api_deck_materialize(self, deck_id: int, leave: tuple | list = ()):
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            deck = repo.get(deck_id)
            if not deck:
                self._send_json({"error": "Deck not found"}, 404)
                return
            from mtg_collector.db.models import DECK_STATE_CONSTRUCTED
            if deck["state_id"] == DECK_STATE_CONSTRUCTED:
                self._send_json({"error": "Deck is already constructed"}, 400)
                return
            result = repo.materialize_deck(deck_id, leave=leave)
            conn.commit()
        finally:
            conn.close()
        self._send_json(result)

    def _api_deck_reassemble(self, deck_id: int, data: dict):
        collection_ids = data.get("collection_ids", [])
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            if not repo.get(deck_id):
                self._send_json({"error": "Deck not found"}, 404)
                return
            count = repo.move_cards(collection_ids, deck_id, zone="mainboard")
            conn.commit()
            result = repo.get_deck_completeness(deck_id)
        finally:
            conn.close()
        self._send_json({"ok": True, "moved": count, "completeness": result})

    # ===== Deck Builder API handlers =====

    def _api_builder_commanders(self, params: dict):
        """Autocomplete legendary creatures from collection."""
        from mtg_collector.services.deck_builder import DeckBuilderService

        conn = self._get_conn()
        try:
            results = DeckBuilderService(conn).find_commanders(params.get("q", [""])[0])
        finally:
            conn.close()
        self._send_json(results)

    def _api_builder_create(self, data: dict):
        """Create a new commander deck."""
        from mtg_collector.services.deck_builder import DeckBuilderService

        commander_oracle_id = data.get("commander_oracle_id")
        if not commander_oracle_id:
            self._send_json({"error": "commander_oracle_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            if not conn.execute("SELECT 1 FROM cards WHERE oracle_id = ?",
                                (commander_oracle_id,)).fetchone():
                self._send_json({"error": "Commander not found"}, 404)
                return
            try:
                result = DeckBuilderService(conn).create_deck(
                    commander_oracle_id, data.get("name"), data.get("commander_printing_id"),
                    data.get("state", "idea"), data.get("start", "empty"))
            except ValueError as e:
                self._send_json({"error": str(e)}, 400)
                return
        finally:
            conn.close()
        self._send_json(result, 201)

    def _categorize_card_type(self, type_line: str) -> str:
        """Categorize a card by its type line, priority order."""
        if not type_line:
            return "Other"
        tl = type_line.lower()
        if "creature" in tl:
            return "Creatures"
        if "planeswalker" in tl:
            return "Planeswalkers"
        if "instant" in tl:
            return "Instants"
        if "sorcery" in tl:
            return "Sorceries"
        if "enchantment" in tl:
            return "Enchantments"
        if "artifact" in tl:
            return "Artifacts"
        if "land" in tl:
            return "Lands"
        return "Other"

    def _api_builder_get(self, deck_id: int):
        """Get deck data with commander info and type-grouped cards."""
        conn = self._get_conn()
        from mtg_collector.db.models import DeckRepository
        repo = DeckRepository(conn)
        deck = repo.get(deck_id)
        if not deck:
            conn.close()
            self._send_json({"error": "Deck not found"}, 404)
            return
        # Get commander info
        commander = None
        commander_pid = deck.get("commander_printing_id")
        commander_oid = deck.get("commander_oracle_id")
        if commander_pid:
            row = conn.execute(
                """SELECT c.oracle_id, c.name, c.mana_cost, c.color_identity, c.type_line,
                          p.printing_id, p.image_uri, p.set_code, p.collector_number
                   FROM printings p
                   JOIN cards c ON c.oracle_id = p.oracle_id
                   WHERE p.printing_id = ?""",
                (commander_pid,),
            ).fetchone()
            if row:
                commander = dict(row)
        elif commander_oid:
            row = conn.execute(
                """SELECT c.oracle_id, c.name, c.mana_cost, c.color_identity, c.type_line,
                          p.printing_id, p.image_uri, p.set_code, p.collector_number
                   FROM cards c
                   JOIN printings p ON p.oracle_id = c.oracle_id
                   WHERE c.oracle_id = ?
                   LIMIT 1""",
                (commander_oid,),
            ).fetchone()
            if row:
                commander = dict(row)
        # Get deck cards grouped by type, collapsed by printing_id
        cards = self._finish_deck_cards(repo.get_cards_for_state(deck_id))
        groups = {}
        type_order = ["Creatures", "Planeswalkers", "Instants", "Sorceries",
                      "Enchantments", "Artifacts", "Lands", "Other"]
        for c in cards:
            cat = self._categorize_card_type(c.get("type_line", ""))
            group = groups.setdefault(cat, {})
            pid = c.get("printing_id", c["id"])
            if pid in group:
                group[pid]["quantity"] += 1
                group[pid]["collection_ids"].append(c["id"])
            else:
                entry = dict(c)
                entry["quantity"] = c.get("quantity") or 1
                entry["collection_ids"] = [c["id"]]
                group[pid] = entry
        ordered_groups = {}
        for t in type_order:
            if t in groups:
                ordered_groups[t] = list(groups[t].values())
        plan = repo.plan_status(deck_id)
        by_category = {}
        if deck["format"] == "commander":
            from mtg_collector.services.deck_builder import DeckBuilderService
            by_category = DeckBuilderService(conn).deck_read(deck_id)
        conn.close()
        self._send_json({
            "deck": deck,
            "commander": commander,
            "groups": ordered_groups,
            "plan": plan,
            **by_category,
        })

    def _api_builder_search(self, deck_id: int, params: dict):
        """Search owned cards filtered by commander color identity."""
        q = params.get("q", [""])[0].strip()
        if len(q) < 2:
            self._send_json([])
            return
        conn = self._get_conn()
        deck = conn.execute("SELECT commander_oracle_id, state_id FROM decks WHERE id = ?",
                            (deck_id,)).fetchone()
        if not deck:
            conn.close()
            self._send_json({"error": "Deck not found"}, 404)
            return
        # Get commander color identity for filtering
        cmd_colors = None
        if deck["commander_oracle_id"]:
            row = conn.execute("SELECT color_identity FROM cards WHERE oracle_id = ?",
                               (deck["commander_oracle_id"],)).fetchone()
            if row and row["color_identity"]:
                cmd_colors = json.loads(row["color_identity"]) if isinstance(row["color_identity"], str) else row["color_identity"]
        # Get IDs already in this deck
        from mtg_collector.db.models import DECK_STATE_CONSTRUCTED, FREE_COPY_SQL
        if deck["state_id"] != DECK_STATE_CONSTRUCTED:
            in_deck = {r["printing_id"] for r in conn.execute(
                "SELECT printing_id FROM deck_expected_cards WHERE deck_id = ?", (deck_id,)
            ).fetchall()}
        else:
            in_deck = {r["printing_id"] for r in conn.execute(
                "SELECT printing_id FROM deck_cards WHERE deck_id = ?", (deck_id,)
            ).fetchall()}
        # Search owned cards matching color identity
        search = f"%{q}%"
        if deck["state_id"] != DECK_STATE_CONSTRUCTED:
            # Idea/Ready: search all owned cards regardless of deck assignment
            rows = conn.execute(
                """SELECT col.id, col.printing_id, col.finish, col.condition,
                          p.set_code, p.collector_number, p.rarity, p.image_uri,
                          c.name, c.type_line, c.mana_cost, c.cmc,
                          c.color_identity, c.oracle_id
                   FROM collection col
                   JOIN printings p ON col.printing_id = p.printing_id
                   JOIN cards c ON p.oracle_id = c.oracle_id
                   WHERE col.status = 'owned'
                     AND (c.name LIKE ? OR c.type_line LIKE ? OR c.oracle_text LIKE ?)
                   ORDER BY c.name
                   LIMIT 50""",
                (search, search, search),
            ).fetchall()
        else:
            # Physical: only cards not already in a constructed deck, binder or box
            rows = conn.execute(
                f"""SELECT col.id, col.printing_id, col.finish, col.condition,
                          p.set_code, p.collector_number, p.rarity, p.image_uri,
                          c.name, c.type_line, c.mana_cost, c.cmc,
                          c.color_identity, c.oracle_id
                   FROM collection col
                   JOIN printings p ON col.printing_id = p.printing_id
                   JOIN cards c ON p.oracle_id = c.oracle_id
                   WHERE {FREE_COPY_SQL}
                     AND (c.name LIKE ? OR c.type_line LIKE ? OR c.oracle_text LIKE ?)
                   ORDER BY c.name
                   LIMIT 50""",
                (search, search, search),
            ).fetchall()
        conn.close()
        # Filter by color identity subset and exclude already-in-deck
        results = []
        for r in rows:
            if r["printing_id"] in in_deck:
                continue
            card_ci = json.loads(r["color_identity"]) if isinstance(r["color_identity"], str) and r["color_identity"] else []
            # Colorless cards always pass; otherwise check subset
            if cmd_colors is not None and not set(card_ci) <= set(cmd_colors):
                continue
            results.append(dict(r))
            if len(results) >= 30:
                break
        self._send_json(results)

    def _api_builder_add_card(self, deck_id: int, data: dict):
        """Add a copy to the deck, or a card to its plan. Categories are optional."""
        from mtg_collector.services.deck_builder import CardRefused, DeckBuilderService

        collection_id = data.get("collection_id")
        printing_id = data.get("printing_id")
        zone = data.get("zone", "mainboard")
        categories = data.get("categories")
        new = bool(data.get("new"))
        if bool(collection_id) == bool(printing_id):
            self._send_json({"error": "collection_id or printing_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            svc = DeckBuilderService(conn)
            deck = conn.execute("SELECT format FROM decks WHERE id = ?", (deck_id,)).fetchone()
            if not deck:
                self._send_json({"error": "Deck not found"}, 404)
                return
            try:
                if printing_id:
                    result = svc.add_planned(deck_id, printing_id, categories)
                elif categories:
                    result = svc.add_card(deck_id, collection_id, categories, zone, new=new)
                elif new or deck["format"] == "commander":
                    svc.add_card(deck_id, collection_id, zone=zone, new=new)
                    result = {"ok": True, "added": 1}
                else:
                    result = {"ok": True,
                              "added": svc.hold_copy(deck_id, collection_id, zone)}
                    conn.commit()
            except CardRefused as e:
                self._send_json({"error": str(e), "refusal": e.refusal}, 409)
                return
            except ValueError as e:
                self._send_json({"error": str(e)}, 409)
                return
        finally:
            conn.close()
        self._send_json(result)

    def _api_builder_set_category(self, deck_id: int, data: dict):
        """Set a card's template category in a deck, or clear it."""
        from mtg_collector.services.deck_builder import DeckBuilderService

        oracle_id = data.get("oracle_id")
        if not oracle_id:
            self._send_json({"error": "oracle_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            result = DeckBuilderService(conn).set_category(
                deck_id, oracle_id, data.get("category"))
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_builder_page_read(self, deck_id: int, what: str, params: dict):
        """The builder page's two reads: the deck as it draws it, and owned cards by name."""
        from mtg_collector.services.deck_builder import DeckBuilderService

        conn = self._get_conn()
        try:
            svc = DeckBuilderService(conn)
            result = (svc.build_view(deck_id) if what == "build"
                      else svc.owned_by_name(deck_id, params.get("q", [""])[0].strip()))
            if what == "build":
                with_rules(conn, result["lines"] + ([result["commander"]] if result["commander"] else []))
        except ValueError as e:
            self._send_json({"error": str(e)}, 404)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_builder_set_basics(self, deck_id: int, data: dict):
        """Set how many of each basic land the deck has: ``{name: count}``, and
        optionally ``plan_shortfall`` (see ``set_basics``)."""
        from mtg_collector.services.deck_builder import CardRefused, DeckBuilderService

        conn = self._get_conn()
        try:
            plan_shortfall = bool(data.pop("plan_shortfall", False))
            short = DeckBuilderService(conn).set_basics(
                deck_id, {name: int(n) for name, n in data.items()}, plan_shortfall)
        except CardRefused as e:
            self._send_json({"error": str(e), "refusal": e.refusal}, 409)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "short": short})

    def _api_builder_remove_card(self, deck_id: int, data: dict):
        """Remove a copy from the deck, or a card with its planned lines."""
        oracle_id = data.get("oracle_id")
        if oracle_id:
            from mtg_collector.services.deck_builder import DeckBuilderService

            conn = self._get_conn()
            try:
                removed = DeckBuilderService(conn).cut(deck_id, oracle_id)
            except ValueError as e:
                self._send_json({"error": str(e)}, 409)
                return
            finally:
                conn.close()
            self._send_json({"ok": True, "removed": removed})
            return
        collection_id = data.get("collection_id")
        if not collection_id:
            self._send_json({"error": "collection_id is required"}, 400)
            return
        conn = self._get_conn()
        try:
            from mtg_collector.db.models import DeckRepository
            repo = DeckRepository(conn)
            count = repo.remove_cards(deck_id, [collection_id])
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "removed": count})

    def _api_builder_browse_commanders(self, params: dict):
        """Browse owned legendary creatures with filters."""
        filters = {}
        for key in ("colors", "colors_min", "colors_max", "cmc_max",
                     "set_before", "set_after", "type", "text", "name",
                     "sort", "limit"):
            val = params.get(key, [""])[0]
            if val:
                filters[key] = val
        conn = self._get_conn()
        from mtg_collector.services.deck_builder import DeckBuilderService
        svc = DeckBuilderService(conn)
        results = svc.browse_commanders(filters)
        conn.close()
        self._send_json(results)

    def _api_builder_save_plan(self, deck_id: int, data: dict):
        """Save deck plan and optional sub-plans."""
        plan = data.get("plan")
        sub_plans = data.get("sub_plans")
        conn = self._get_conn()
        from mtg_collector.services.deck_builder import DeckBuilderService
        svc = DeckBuilderService(conn)
        if plan is not None:
            svc.save_plan(deck_id, plan)
        if sub_plans is not None:
            svc.save_sub_plans(deck_id, sub_plans)
        conn.close()
        self._send_json({"ok": True})

    def _api_builder_sql_search(self, deck_id: int, data: dict):
        """Search owned cards using a SQL WHERE clause."""
        where_clause = data.get("where_clause", "")
        if not where_clause:
            self._send_json({"error": "where_clause is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.services.deck_builder import DeckBuilderService
        svc = DeckBuilderService(conn)
        try:
            results = svc.sql_search(deck_id, where_clause)
        except ValueError as e:
            conn.close()
            self._send_json({"error": str(e)}, 400)
            return
        except Exception as e:
            conn.close()
            self._send_json({"error": f"SQL error: {e}"}, 400)
            return
        conn.close()
        self._send_json(results)

    def _api_builder_add_basics(self, deck_id: int, data: dict):
        """Add basic lands to a deck."""
        from mtg_collector.services.deck_builder import (
            DeckBuilderService,
            parse_basic_counts,
        )

        try:
            counts = parse_basic_counts(data)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        conn = self._get_conn()
        svc = DeckBuilderService(conn)
        try:
            result = svc.add_basics(deck_id, counts)
        except ValueError as e:
            conn.close()
            self._send_json({"error": str(e)}, 400)
            return
        conn.close()
        self._send_json(result)

    def _api_builder_bling(self, deck_id: int, data: dict):
        """Upgrade deck cards to blingiest printings."""
        dry_run = bool(data.get("dry_run", False))
        conn = self._get_conn()
        from mtg_collector.services.deck_builder import DeckBuilderService
        svc = DeckBuilderService(conn)
        result = svc.bling_upgrade(deck_id, dry_run=dry_run)
        conn.close()
        self._send_json(result)

    def _api_builder_mana_analysis(self, deck_id: int):
        """Analyze mana requirements for a deck."""
        conn = self._get_conn()
        from mtg_collector.services.deck_builder import DeckBuilderService
        svc = DeckBuilderService(conn)
        try:
            result = svc.mana_analysis(deck_id)
        except ValueError as e:
            conn.close()
            self._send_json({"error": str(e)}, 404)
            return
        conn.close()
        self._send_json(result)

    # ===== Card lookup API handlers =====

    def _api_cards_search(self, params: dict):
        """Catalogue cards whose name contains every word of q, owned or not."""
        words = params.get("q", [""])[0].split()
        if not words:
            self._send_json({"error": "q parameter is required"}, 400)
            return
        conn = self._get_conn()
        try:
            like = ["c.name LIKE ? ESCAPE '\\'"] * len(words)
            args = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                    for w in words]
            rows = conn.execute(
                f"""SELECT c.oracle_id, c.name, c.mana_cost, c.type_line FROM cards c
                     WHERE {' AND '.join(like)}
                       AND EXISTS (SELECT 1 FROM printings p WHERE p.oracle_id = c.oracle_id)
                     ORDER BY c.name LIKE ? DESC, c.name LIMIT 20""",
                [*args, words[0] + "%"]).fetchall()
            owned = owned_copies(conn, [r["oracle_id"] for r in rows])
            found = []
            for r in rows:
                copies = owned[r["oracle_id"]]
                shown = shown_printing(conn, r["oracle_id"], copies)
                found.append({
                    **dict(r),
                    "printing_id": shown["printing_id"],
                    "set_code": shown["set_code"],
                    "collector_number": shown["collector_number"],
                    "image_uri": shown["image_uri"],
                    "owned": sum(copies.values()),
                })
        finally:
            conn.close()
        self._send_json(found)

    def _api_card_by_name(self, params: dict):
        """Look up card(s) by name. Searches both oracle and printing names."""
        from mtg_collector.services.card_lookup import cards_by_name

        name = params.get("name", [""])[0].strip()
        if not name:
            self._send_json({"error": "name parameter is required"}, 400)
            return
        conn = self._get_conn()
        try:
            results = cards_by_name(conn, name)
        finally:
            conn.close()
        self._send_json(results)

    # ===== Jumpstart API handlers =====

    def _api_jumpstart_find_card(self, data: dict):
        """Search cards with jumpstart-style filters."""
        from mtg_collector.services.jumpstart import find_cards

        conn = self._get_conn()
        try:
            results = find_cards(conn, data)
        finally:
            conn.close()
        self._send_json(results)

    def _api_jumpstart_printings_by_name(self, data: dict):
        """Resolve card names to owned printing set_code/collector_number."""
        from mtg_collector.services.jumpstart import printings_by_name

        names = data.get("names", [])
        if not names:
            self._send_json({"error": "names array is required"}, 400)
            return
        conn = self._get_conn()
        try:
            results = printings_by_name(conn, names)
        finally:
            conn.close()
        self._send_json(results)

    def _api_jumpstart_sql_search(self, data: dict):
        """Search owned cards using a SQL WHERE clause for jumpstart building."""
        where_clause = data.get("where_clause", "")
        if not where_clause:
            self._send_json({"error": "where_clause is required"}, 400)
            return
        if ";" in where_clause:
            self._send_json({"error": "Semicolons are not allowed in WHERE clauses."}, 400)
            return
        if re.search(r"\b(ATTACH|DETACH|PRAGMA)\b", where_clause, re.IGNORECASE):
            self._send_json({"error": "Only read-only WHERE clauses are allowed."}, 400)
            return

        conn = self._get_conn()

        where = f"({where_clause})"
        params = []
        sql = f"""SELECT col.id, col.printing_id, col.finish, col.condition,
                         p.set_code, p.collector_number, p.rarity, p.image_uri,
                         c.name, c.type_line, c.mana_cost, c.cmc,
                         c.oracle_id, c.oracle_text,
                         (SELECT MIN(CASE p2.rarity
                            WHEN 'common' THEN 1 WHEN 'uncommon' THEN 2
                            WHEN 'rare' THEN 3 WHEN 'mythic' THEN 4 ELSE 5 END)
                          FROM printings p2 WHERE p2.oracle_id = c.oracle_id) AS min_rarity_rank
                  FROM collection col
                  JOIN printings p ON col.printing_id = p.printing_id
                  JOIN cards c ON p.oracle_id = c.oracle_id
                  WHERE col.status = 'owned'
                    AND {where}
                  ORDER BY c.cmc, c.name
                  LIMIT 200"""

        try:
            rows = conn.execute(sql, params).fetchall()
        except Exception as e:
            conn.close()
            self._send_json({"error": f"SQL error: {e}"}, 400)
            return

        # Dedup by oracle_id; override rarity with lowest across all printings
        rank_to_rarity = {1: "common", 2: "uncommon", 3: "rare", 4: "mythic"}
        seen = set()
        results = []
        for row in rows:
            oid = row["oracle_id"]
            if oid in seen:
                continue
            seen.add(oid)
            d = dict(row)
            rank = d.pop("min_rarity_rank", None)
            if rank and rank in rank_to_rarity:
                d["rarity"] = rank_to_rarity[rank]
            results.append(d)
            if len(results) >= 50:
                break

        conn.close()
        self._send_json(results)

    def _api_jumpstart_insert_deck(self, data: dict):
        """Create a Jumpstart idea deck with expected cards."""
        from mtg_collector.services.jumpstart import JumpstartRefused, insert_deck

        conn = self._get_conn()
        try:
            result = insert_deck(conn, data)
            conn.commit()
        except JumpstartRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()
        self._send_json(result, 201)

    # ===== Binder API handlers =====

    def _api_binders_list(self, params: dict | None = None):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        self._send_json(repo.list_all((params or {}).get("q", [None])[0]))
        conn.close()

    def _api_binder_get(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        binder = repo.get(binder_id)
        conn.close()
        if binder is None:
            self._send_json({"error": "Binder not found"}, 404)
            return
        self._send_json(binder)

    def _api_binder_create(self, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import Binder, BinderRepository
        repo = BinderRepository(conn)
        binder = Binder(
            id=None, name=data.get("name"), description=data.get("description"),
            color=data.get("color"), binder_type=data.get("binder_type"),
            storage_location=data.get("storage_location"),
            slots_per_page=data.get("slots_per_page"),
        )
        try:
            binder_id = repo.add(binder)
            conn.commit()
            result = repo.get(binder_id)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json(result, 201)

    def _api_binder_update(self, binder_id: int, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        try:
            if not repo.get(binder_id):
                self._send_json({"error": "Binder not found"}, 404)
                return
            repo.update(binder_id, data)
            conn.commit()
            result = repo.get(binder_id)
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_binder_delete(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        try:
            if not repo.delete(binder_id):
                self._send_json({"error": "Binder not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_binder_cards(self, binder_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import BinderRepository
        repo = BinderRepository(conn)
        cards = self._finish_deck_cards(with_rules(conn, repo.get_cards(binder_id)))
        conn.close()
        self._send_json(cards)

    def _api_binder_set_position(self, binder_id: int, collection_id: int, data: dict):
        if "page" not in data or "slot" not in data:
            self._send_json({"error": "page and slot are required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import BinderNotFound, BinderRepository
        try:
            BinderRepository(conn).set_position(binder_id, collection_id,
                                                data["page"], data["slot"])
            conn.commit()
        except BinderNotFound as e:
            self._send_json({"error": str(e)}, 404)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _binder_copy_call(self, data: dict, act):
        """Run ``act(repo, collection_ids)`` and answer with the number it changed."""
        collection_ids = data.get("collection_ids", [])
        if not collection_ids:
            self._send_json({"error": "collection_ids is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import BinderNotFound, BinderRepository
        try:
            count = act(BinderRepository(conn), collection_ids)
            conn.commit()
        except BinderNotFound as e:
            self._send_json({"error": str(e)}, 404)
            return
        except ValueError as e:
            self._send_json({"error": str(e)}, 409)
            return
        finally:
            conn.close()
        self._send_json({"ok": True, "count": count})

    def _api_binder_add_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.add_cards(binder_id, ids))

    def _api_binder_remove_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.remove_cards(binder_id, ids))

    def _api_binder_move_cards(self, binder_id: int, data: dict):
        self._binder_copy_call(data, lambda repo, ids: repo.move_cards(ids, binder_id))

    # ===== Box API handlers =====

    def _boxes_route(self, method: str, path: str, params: dict | None = None):
        """/api/boxes[/:id[/cards[/move]]] -- CRUDL plus the copies in a box.  A move
        targets the box named; POST /api/binders/:id/cards/move targets a binder."""
        parts = path[len("/api/boxes"):].strip("/").split("/")
        bid, rest = parts[0], tuple(parts[1:])
        if bid and not bid.isdigit() or rest not in ((), ("cards",), ("cards", "move")):
            self._send_json({"error": "Not found"}, 404)
            return
        body = None
        if method in ("POST", "PUT") or (method == "DELETE" and rest):
            body = self._read_json_body()
            if body is None:
                return
        from mtg_collector.db.models import BoxNotFound, BoxRepository
        conn = self._get_conn()
        try:
            try:
                status, out = self._boxes_dispatch(
                    BoxRepository(conn), method, int(bid) if bid else None, rest, body,
                    (params or {}).get("q", [None])[0])
            except BoxNotFound:
                status, out = 404, {"error": "Box not found"}
            except ValueError as e:
                # A refused placement is a conflict; a refused field is a bad request.
                status, out = (409 if rest else 400), {"error": str(e)}
            if status < 300:
                conn.commit()
            else:
                conn.rollback()
        finally:
            conn.close()
        self._send_json(out, status)

    @staticmethod
    def _boxes_dispatch(repo, method, bid, rest, body, q=None):
        from mtg_collector.db.models import Box, BoxNotFound

        not_allowed = (405, {"error": "Method not allowed"})
        if body is not None and not isinstance(body, dict):
            return 400, {"error": "the body must be a JSON object"}
        if bid is None:
            if method == "GET":
                return 200, repo.list_all(q)
            if method == "POST":
                new_id = repo.add(Box(id=None, name=body.get("name"),
                                      description=body.get("description")))
                return 201, repo.get(new_id)
            return not_allowed
        box = repo.get(bid)
        if box is None:
            raise BoxNotFound(bid)
        if not rest:
            if method == "GET":
                return 200, box
            if method == "PUT":
                repo.update(bid, body)
                return 200, repo.get(bid)
            if method == "DELETE":
                repo.delete(bid)
                return 200, {"ok": True}
            return not_allowed
        if method == "GET" and rest == ("cards",):
            return 200, CrackPackHandler._finish_deck_cards(with_rules(repo.conn, repo.get_cards(bid)))
        if method not in ("POST", "DELETE") or (method == "DELETE" and rest != ("cards",)):
            return not_allowed
        ids = body.get("collection_ids")
        if not isinstance(ids, list) or not ids or not all(
                isinstance(i, int) and not isinstance(i, bool) for i in ids):
            return 400, {"error": "collection_ids must be a list of copy ids"}
        if method == "DELETE":
            count = repo.remove_cards(bid, ids)
        elif rest == ("cards",):
            count = repo.add_cards(bid, ids)
        else:
            count = repo.move_cards(ids, bid)
        return 200, {"ok": True, "count": count}

    # ===== Collection View API handlers =====

    def _api_views_list(self):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        self._send_json(repo.list_all())
        conn.close()

    def _api_view_get(self, view_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        view = repo.get(view_id)
        conn.close()
        if view is None:
            self._send_json({"error": "View not found"}, 404)
            return
        self._send_json(view)

    def _api_view_create(self, data: dict):
        name = data.get("name")
        filters_json = data.get("filters_json")
        if not name:
            self._send_json({"error": "name is required"}, 400)
            return
        if filters_json is None:
            self._send_json({"error": "filters_json is required"}, 400)
            return
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionView, CollectionViewRepository
        repo = CollectionViewRepository(conn)
        if isinstance(filters_json, dict):
            filters_json = json.dumps(filters_json)
        view = CollectionView(
            id=None, name=name, description=data.get("description"),
            filters_json=filters_json,
        )
        try:
            view_id = repo.add(view)
            conn.commit()
            result = repo.get(view_id)
        finally:
            conn.close()
        self._send_json(result, 201)

    def _api_view_update(self, view_id: int, data: dict):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        try:
            if not repo.get(view_id):
                self._send_json({"error": "View not found"}, 404)
                return
            if "filters_json" in data and isinstance(data["filters_json"], dict):
                data["filters_json"] = json.dumps(data["filters_json"])
            repo.update(view_id, data)
            conn.commit()
            result = repo.get(view_id)
        finally:
            conn.close()
        self._send_json(result)

    def _api_view_delete(self, view_id: int):
        conn = self._get_conn()
        from mtg_collector.db.models import CollectionViewRepository
        repo = CollectionViewRepository(conn)
        try:
            if not repo.delete(view_id):
                self._send_json({"error": "View not found"}, 404)
                return
            conn.commit()
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_shorten(self, params):
        import requests

        url = params.get("url", [""])[0]
        shorteners = [
            ("https://da.gd/s", {"url": url}),
            ("https://is.gd/create.php", {"format": "simple", "url": url}),
        ]
        for base, qs in shorteners:
            try:
                resp = requests.get(base, params=qs, timeout=5)
                short = resp.text.strip()
                if resp.ok and short.startswith("http"):
                    self._send_json({"short_url": short})
                    return
            except Exception:
                continue
        self._send_json({"error": "Shortening failed"}, 502)

    def _api_wishlist_list(self, params: dict):
        """List wishlist entries."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)

        repo = WishlistRepository(conn)
        fulfilled_param = params.get("fulfilled", [""])[0]
        fulfilled = None
        if fulfilled_param == "true":
            fulfilled = True
        elif fulfilled_param == "false":
            fulfilled = False

        name = params.get("name", [""])[0] or None
        limit_str = params.get("limit", [""])[0]
        limit = int(limit_str) if limit_str else None

        entries = repo.list_all(fulfilled=fulfilled, name=name, limit=limit)
        conn.close()
        self._send_json(entries)

    def _api_wishlist_get(self, wid: int):
        """One wishlist entry."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = WishlistRepository(conn).view(wid)
        finally:
            conn.close()

        if entry is None:
            self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json(entry)

    def _api_wishlist_add(self, data: dict):
        """Add a wishlist entry."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import WishlistRefused, add_entry

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = add_entry(conn, data, "server")
            conn.commit()
        except WishlistRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()

        self._send_json(entry)

    def _api_wishlist_bulk_add(self, data: dict):
        """Bulk-add cards to the wishlist."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import add_entry

        cards = data.get("cards", [])
        if not cards:
            self._send_json({"added": [], "errors": []})
            return

        conn = self._get_conn()
        try:
            init_db(conn)

            added = []
            errors = []

            for item in cards:
                name = (item.get("name") or "").strip()
                try:
                    added.append(add_entry(conn, item, "server"))
                except Exception as exc:
                    errors.append({"name": name, "error": str(exc)})

            conn.commit()
        finally:
            conn.close()
        self._send_json({"added": added, "errors": errors})

    def _api_wishlist_update(self, wid: int, data: dict):
        """Change a wishlist entry (partial update)."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.db.wishlist_writes import WishlistRefused, update_entry

        conn = self._get_conn()
        try:
            init_db(conn)
            entry = update_entry(conn, wid, data)
            conn.commit()
        except WishlistRefused as e:
            self._send_json({"error": str(e)}, e.status)
            return
        finally:
            conn.close()

        if entry is None:
            self._send_json({"error": "Not found"}, 404)
        else:
            self._send_json(entry)

    def _api_wishlist_delete(self, wid: int):
        """Delete a wishlist entry."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = WishlistRepository(conn)
            deleted = repo.delete(wid)
            conn.commit()
        finally:
            conn.close()

        if deleted:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_wishlist_fulfill(self, wid: int):
        """Mark a wishlist entry as fulfilled."""
        from mtg_collector.db.models import WishlistRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)

            repo = WishlistRepository(conn)
            fulfilled = repo.fulfill(wid)
            conn.commit()
        finally:
            conn.close()

        if fulfilled:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_set_browse(self, set_code: str, params: dict):
        """One set as a binder page: every printing, owned counts, prices."""
        from mtg_collector.db.schema import init_db

        try:
            request = parse_set_browse_request(set_code, params)
        except PageParamError as e:
            self._send_json({"error": str(e)}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            payload = set_browse_page(conn, *request)
        except SetNotCached as e:
            self._send_json({"error": str(e)}, 404)
            return
        finally:
            conn.close()

        self._send_json(payload)

    def _api_collection_add(self, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_add(self._get_conn, data))

    def _api_collection_copies(self, params: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_copies(self._get_conn, params))

    def _api_collection_dispose(self, entry_id: int, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_dispose(self._get_conn, entry_id, data))

    def _api_collection_delete(self, entry_id: int):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_delete(self._get_conn, entry_id))

    def _api_collection_bulk_delete(self, data: dict):
        from mtg_collector.routes import collection as route
        self._send_result(route.collection_bulk_delete(self._get_conn, data))

    # ── Sealed product API handlers ─────────────────────────────────

    def _api_sealed_products(self, params: dict):
        """Search/list sealed products (reference data)."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.services import sealed

        limit = int(params.get("limit", ["50"])[0])
        conn = self._get_conn()
        init_db(conn)
        result = sealed.search_products(
            conn,
            q=params.get("q", [""])[0],
            set_code=params.get("set_code", [""])[0],
            category=params.get("category", [""])[0],
            limit=limit,
        )
        conn.close()
        self._send_json(result)

    def _api_sealed_products_sets(self):
        """List sets that have sealed products."""
        from mtg_collector.db.models import SealedProductRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = SealedProductRepository(conn)
        sets = repo.list_sets_with_products()
        conn.close()
        self._send_json(sets)

    def _api_sealed_product_detail(self, uuid: str):
        """Get a single sealed product by UUID."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.product_detail(conn, uuid))

    def _api_sealed_product_contents(self, uuid: str):
        """Preview the card contents of a sealed product."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.product_contents(conn, uuid))

    def _api_sealed_open(self, data: dict):
        """Open a sealed product: add its cards to the collection."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.open_product(conn, data))

    def _send_sealed(self, action):
        """Answer with ``action(conn)``, committed, or with its refusal."""
        from mtg_collector.db.schema import init_db
        from mtg_collector.services.sealed import SealedRefused

        conn = self._get_conn()
        try:
            init_db(conn)
            result = action(conn)
            conn.commit()
        except SealedRefused as e:
            self._send_json({"error": str(e), **e.extra}, e.status)
            return
        finally:
            conn.close()
        self._send_json(result)

    def _api_sealed_jumpstart_crack(self, data: dict):
        """Crack a Jumpstart booster: name the theme, add its cards, mark the entry opened.

        Body: {sealed_collection_id, deck_name, set_code, condition?}
        """
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.crack_jumpstart(conn, data))

    def _api_sealed_price_history(self, tcgplayer_product_id: str):
        """Return price time series for a sealed product."""
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT low_price, mid_price, high_price, market_price, direct_low_price, observed_at "
            "FROM sealed_prices WHERE tcgplayer_product_id = ? ORDER BY observed_at",
            (tcgplayer_product_id,),
        ).fetchall()
        conn.close()
        self._send_json([dict(r) for r in rows])

    def _api_sealed_prices_status(self):
        """Return info about cached sealed prices."""
        conn = self._get_conn()
        row = conn.execute(
            "SELECT MAX(observed_at) as last_date, COUNT(DISTINCT tcgplayer_product_id) as product_count "
            "FROM sealed_prices"
        ).fetchone()
        conn.close()
        self._send_json({
            "available": row["last_date"] is not None,
            "last_date": row["last_date"],
            "product_count": row["product_count"],
        })

    def _api_sealed_collection_list(self, params: dict):
        """List user's sealed collection with filters."""
        from mtg_collector.services import sealed

        filters = {
            name: params.get(name, [""])[0] or None
            for name in ("set_code", "category", "subtype", "status")
        }
        self._send_sealed(lambda conn: sealed.list_entries(conn, **filters))

    def _api_sealed_collection_stats(self):
        """Get sealed collection statistics."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        init_db(conn)
        repo = SealedCollectionRepository(conn)
        stats = repo.stats()
        conn.close()
        self._send_json(stats)

    def _api_sealed_collection_add(self, data: dict):
        """Add a sealed product to the collection."""
        from mtg_collector.services import sealed

        self._send_sealed(lambda conn: sealed.add_entry(conn, data))

    def _api_sealed_collection_update(self, entry_id: int, data: dict):
        """Update a sealed collection entry."""
        from mtg_collector.services import sealed

        def update(conn):
            sealed.update_entry(conn, entry_id, data)
            return {"ok": True}

        self._send_sealed(update)

    def _api_sealed_collection_dispose(self, entry_id: int, data: dict):
        """Transition a sealed collection entry's status."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        new_status = data.get("new_status")
        if not new_status:
            self._send_json({"error": "new_status required"}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)

            qty = data.get("quantity")
            if qty is not None:
                qty = int(qty)
            repo.dispose(
                entry_id, new_status,
                sale_price=data.get("sale_price"),
                quantity=qty,
            )
            conn.commit()
        except ValueError as e:
            self._send_json({"error": str(e)}, 400)
            return
        finally:
            conn.close()
        self._send_json({"ok": True})

    def _api_sealed_collection_bulk_dispose(self, data: dict):
        """Bulk-transition sealed collection entries' status."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        ids = data.get("ids", [])
        if not ids:
            self._send_json({"error": "ids array required"}, 400)
            return
        new_status = data.get("new_status")
        if not new_status:
            self._send_json({"error": "new_status required"}, 400)
            return

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)
            result = repo.bulk_dispose(ids, new_status, sale_price=data.get("sale_price"))
            conn.commit()
        finally:
            conn.close()
        self._send_json({
            "disposed": len(result["disposed"]),
            "skipped": len(result["skipped"]),
            "disposed_ids": result["disposed"],
            "skipped_ids": result["skipped"],
        })

    def _api_sealed_collection_delete(self, entry_id: int):
        """Delete a sealed collection entry."""
        from mtg_collector.db.models import SealedCollectionRepository
        from mtg_collector.db.schema import init_db

        conn = self._get_conn()
        try:
            init_db(conn)
            repo = SealedCollectionRepository(conn)
            deleted = repo.delete(entry_id)
            conn.commit()
        finally:
            conn.close()
        if deleted:
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "Not found"}, 404)

    def _api_sealed_from_tcgplayer(self, data: dict):
        """Look up a sealed product by TCGPlayer product ID or URL."""
        from mtg_collector.db.models import SealedProductRepository
        from mtg_collector.db.schema import init_db
        from mtg_collector.services.sealed import image_url

        raw = data.get("product_id") or data.get("url") or ""
        # Extract numeric product ID from URL or raw input
        # URL format: https://www.tcgplayer.com/product/529964/...
        import re
        match = re.search(r"(?:product/)?(\d+)", str(raw))
        if not match:
            self._send_json({"error": "Could not extract product ID"}, 400)
            return

        tcg_id = match.group(1)

        conn = self._get_conn()
        init_db(conn)
        repo = SealedProductRepository(conn)
        product = repo.get_by_tcgplayer_id(tcg_id)

        if not product:
            conn.close()
            self._send_json({"error": f"No sealed product with TCGPlayer ID {tcg_id}"}, 404)
            return

        set_name = None
        row = conn.execute("SELECT set_name FROM sets WHERE set_code = ?", (product.set_code,)).fetchone()
        if row:
            set_name = row["set_name"]
        conn.close()

        self._send_json({
            "uuid": product.uuid,
            "name": product.name,
            "set_code": product.set_code,
            "set_name": set_name,
            "category": product.category,
            "subtype": product.subtype,
            "tcgplayer_product_id": product.tcgplayer_product_id,
            "card_count": product.card_count,
            "release_date": product.release_date,
            "image_url": image_url(product.tcgplayer_product_id),
            "purchase_url_tcgplayer": product.purchase_url_tcgplayer,
            "purchase_url_cardkingdom": product.purchase_url_cardkingdom,
        })

    def _send_result(self, result):
        self._send_json(result.obj, result.status)

    def _send_json(self, obj, status=200):
        self._respond(json.dumps(obj).encode(), "application/json", CACHE_API,
                      status=status)

    def log_message(self, format, *args):
        # Quieter logging — just method and path
        sys.stderr.write(f"{args[0]}\n")


def register(subparsers):
    """Register the crack-pack-server subcommand."""
    parser = subparsers.add_parser(
        "crack-pack-server",
        help="Start the crack-a-pack web UI",
        description="Start a local web server for the crack-a-pack visual UI.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8080,
        help="Port to serve on (default: 8080)",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Path to collection SQLite database (default: ~/.mtgc/collection.sqlite)",
    )
    parser.add_argument(
        "--https",
        action="store_true",
        help="Serve over HTTPS with a self-signed certificate (enables camera on mobile)",
    )
    parser.set_defaults(func=run)


def _resolve_http_port():
    """Resolve the optional second, plain-HTTP listener's port from the environment.

    Presence of ``MTGC_HTTP_PORT`` is the switch for the listener, and a blank
    value is absence: ``MTGC_HTTP_PORT=`` means unset, the same rule
    ``MTGC_TLS_CERT`` / ``MTGC_TLS_KEY`` already read themselves by, and the same
    rule ``setup.sh``'s ``record`` writes by — it deletes a key rather than
    writing an empty one. Blanking a line is how operators disable a setting, so
    two switches introduced in the same epic must not disagree about what one
    means; here it used to raise out of ``int('')`` and crash-loop the instance.

    A non-empty value that is not an integer is still a hard failure. There is no
    fallback to one listener for a typo'd port.
    """
    raw = os.environ.get("MTGC_HTTP_PORT", "").strip()
    if not raw:
        return None
    return int(raw)


def _resolve_external_tls_paths():
    """Resolve an operator-supplied certificate pair from the environment.

    Returns ``(cert_path, key_path)`` when both ``MTGC_TLS_CERT`` and
    ``MTGC_TLS_KEY`` are set, or ``None`` when neither is (the zero-config
    self-signed default). Raises when exactly one is set, or when either points
    at something that is not a readable file — a deployer who believes they are
    serving a trusted certificate must never be silently downgraded to the
    self-signed one.
    """
    cert = os.environ.get("MTGC_TLS_CERT", "").strip()
    key = os.environ.get("MTGC_TLS_KEY", "").strip()

    if not cert and not key:
        return None

    if not cert or not key:
        set_var, unset_var = ("MTGC_TLS_KEY", "MTGC_TLS_CERT") if not cert else ("MTGC_TLS_CERT", "MTGC_TLS_KEY")
        raise ValueError(
            f"{set_var} is set but {unset_var} is not. "
            "Set both to serve an externally-provided certificate, or neither to auto-generate a self-signed one."
        )

    paths = {"MTGC_TLS_CERT": Path(cert), "MTGC_TLS_KEY": Path(key)}
    for var, path in paths.items():
        if not path.is_file():
            raise ValueError(f"{var}={path} is not a readable file.")
        with open(path, "rb"):
            pass

    return paths["MTGC_TLS_CERT"], paths["MTGC_TLS_KEY"]


def _generate_self_signed(cert_file, key_file):
    """Write a self-signed certificate/key pair to the given paths."""
    import socket
    import subprocess

    print("Generating self-signed certificate...")
    san = "DNS:localhost,IP:127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        san += f",IP:{local_ip}"
    except Exception:
        pass
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048",
            "-keyout", str(key_file), "-out", str(cert_file),
            "-days", "3650", "-nodes",
            "-subj", "/CN=mtgc-local",
            "-addext", f"subjectAltName={san}",
        ],
        check=True,
    )


def _tls_cert_paths(cert_dir):
    """The certificate pair to serve: the operator's, else a generated one."""
    external = _resolve_external_tls_paths()
    if external is not None:
        cert_file, key_file = external
        print(f"[startup] Using externally-provided certificate: {cert_file}", flush=True)
    else:
        cert_file = cert_dir / "server.pem"
        key_file = cert_dir / "server-key.pem"
        if not cert_file.exists() or not key_file.exists():
            _generate_self_signed(cert_file, key_file)
    return cert_file, key_file


def _build_tls_context(cert_dir):
    """Build an SSL context for the certificate pair ``_tls_cert_paths`` picks."""
    import ssl

    cert_file, key_file = _tls_cert_paths(cert_dir)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx


def _new_listener(app, port, tls_paths=None, host="0.0.0.0"):
    """One uvicorn listener for the ASGI app; TLS when ``tls_paths`` is given."""
    import uvicorn

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        ssl_certfile=str(tls_paths[0]) if tls_paths else None,
        ssl_keyfile=str(tls_paths[1]) if tls_paths else None,
        # The MCP session manager runs under it, once per listener's event loop.
        lifespan="on",
        access_log=False,
        log_level="warning",
        timeout_keep_alive=30,
    )
    return uvicorn.Server(config)


def _build_oidc():
    """The native sign-in when MTGC_OIDC_* is set, None when it is not; partial is fatal."""
    from mtg_collector import oidc

    cfg = oidc.load_config()
    if cfg is None:
        return None
    return oidc.Oidc(cfg)


def run(args):
    """Run the crack-pack-server command."""
    from mtg_collector import access

    # Fatal before anything else starts: multi mode without Access, or any
    # partial Access configuration, must not serve.
    if multitenant_enabled():
        access.require_config()
    else:
        access.load_config()

    db_path = get_db_path(getattr(args, "db", None))

    global _ingest_executor, _background_db_path, _shared_db_path
    if multitenant_enabled():
        # A tenant file holds no catalogue: every connection to one, startup
        # recovery included, must ATTACH $MTGC_HOME/shared.sqlite. Pinned in the
        # environment so open_catalog_connection and every other reader agree.
        shared = tenant_paths.shared_file()
        if not shared.exists():
            raise SystemExit(f"multi-tenant mode needs the shared catalogue at {shared}")
        os.environ["MTGC_SHARED_DB"] = str(shared)
    _shared_db_path = os.environ.get("MTGC_SHARED_DB")
    if _shared_db_path:
        print(f"[startup] Shared reference DB: {_shared_db_path}", flush=True)
        from mtg_collector.db.connection import require_catalogue_current

        require_catalogue_current(_shared_db_path)
    # Presence of MTGC_HTTP_PORT is the switch for the second, plain-HTTP
    # listener; blank is absence. A non-empty non-integer raises and the process
    # exits non-zero.
    http_port = _resolve_http_port()
    _background_db_path = db_path
    _ingest_executor = FairPool(max_workers=4)
    _recover_pending_images(db_path)

    # The web process never writes the catalogue (N8): an empty MTGJSON table is
    # filled by `mtg data refresh-catalog` (daily timer), not here.
    _conn = open_catalog_connection(db_path) if multitenant_enabled() else sqlite3.connect(db_path)
    _has_data = _conn.execute("SELECT COUNT(*) FROM mtgjson_booster_configs").fetchone()[0]
    _conn.close()
    if not _has_data:
        print("[startup] WARNING: MTGJSON tables empty. Crack-a-Pack set search will not work. "
              "Run: mtg data refresh-catalog", flush=True)

    gen = PackGenerator(db_path)

    static_dir = Path(__file__).resolve().parent.parent / "static"

    from mtg_collector.asgi_app import create_app

    multi = multitenant_enabled()
    if multi:
        # Fatal before anything binds: multi mode without Access, or with it
        # half-configured, must not serve.
        from mtg_collector.tenancy import MultiTenantResolver

        oidc = _build_oidc()
        verifier = access.AccessVerifier(access.require_config())
        app = create_app(gen, static_dir, db_path,
                         resolver=MultiTenantResolver(verifier, oidc=oidc),
                         multi=True, oidc=oidc)
        if http_port is None:
            raise SystemExit(
                "MTGC_MULTITENANT needs MTGC_HTTP_PORT: the loopback listener is "
                "the only one multi-tenant mode serves (N5)"
            )
        # N5: 8081 bypasses Access, so it is not bound at all. The one listener
        # binds the container's interface: in the container, loopback is the
        # container's own and a published port could never reach it (sp-7mib1t).
        # Exposure is the Quadlet's decision (PublishPort=127.0.0.1:...), and
        # every request still needs an Access token.
        print(f"[startup] multi-tenant: listener http://0.0.0.0:{http_port}; "
              f"port {args.port} is not served", flush=True)
        plain = _new_listener(app, http_port)
        try:
            plain.run()
        finally:
            print("\nShutting down.")
            _ingest_executor.shutdown(wait=False)
        return

    oidc = _build_oidc()
    app = create_app(gen, static_dir, db_path, oidc=oidc)

    tls_paths = None
    if args.https:
        cert_dir = Path(os.environ.get("MTGC_HOME", Path.home() / ".mtgc"))
        tls_paths = _tls_cert_paths(cert_dir)
        scheme = "https"
    else:
        scheme = "http"

    server = _new_listener(app, args.port, tls_paths)
    plain_server = _new_listener(app, http_port) if http_port is not None else None

    print(f"Server running at {scheme}://localhost:{args.port}")
    print(f"Crack-a-Pack: {scheme}://localhost:{args.port}/crack")
    print(f"Explore Sheets: {scheme}://localhost:{args.port}/sheets")
    print(f"Collection: {scheme}://localhost:{args.port}/collection")
    print(f"Upload: {scheme}://localhost:{args.port}/upload")
    print(f"Review: {scheme}://localhost:{args.port}/recent")
    print(f"Ingestor (Manual ID): {scheme}://localhost:{args.port}/import?k=ids")
    print(f"Ingestor (Orders): {scheme}://localhost:{args.port}/import?k=order")
    if plain_server is not None:
        print(f"Plain HTTP listener: http://localhost:{http_port}")
    print("Press Ctrl+C to stop.")

    if plain_server is not None:
        # Not the main thread, so uvicorn installs no signal handlers on it;
        # the primary's Ctrl+C handling stops both below.
        threading.Thread(target=plain_server.run, daemon=True).start()

    try:
        server.run()
    finally:
        print("\nShutting down.")
        _ingest_executor.shutdown(wait=False)
        if plain_server is not None:
            plain_server.should_exit = True
