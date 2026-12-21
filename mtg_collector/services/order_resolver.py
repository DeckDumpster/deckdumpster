"""Order resolution: match parsed order items to local DB cards."""

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from mtg_collector.db.models import CollectionEntry, Order
from mtg_collector.services.order_parser import ParsedOrder, ParsedOrderItem
from mtg_collector.utils import normalize_condition, normalize_finish, now_iso

# Vendor set name → DB set code
# Covers common TCGPlayer set names that don't directly match DB codes
SET_NAME_MAP = {
    "FINAL FANTASY": "fin",
    "FINAL FANTASY VARIANTS": "fin",
    "FINAL FANTASY: THROUGH THE AGES": "fca",
}

# Set hints that indicate non-MTG products — skip resolution entirely
NON_MTG_PREFIXES = ("SV", "ME:", "INTO THE INKLANDS")


@dataclass
class ResolvedItem:
    """A parsed order item matched to a local DB card."""
    parsed: ParsedOrderItem
    printing_id: Optional[str] = None
    card_name: Optional[str] = None  # resolved name from DB
    set_code: Optional[str] = None
    collector_number: Optional[str] = None
    image_uri: Optional[str] = None
    layout: Optional[str] = None
    error: Optional[str] = None
    linked_collection_id: Optional[int] = None  # if matched to existing entry


@dataclass
class ResolvedOrder:
    """A parsed order with all items resolved."""
    parsed: ParsedOrder
    items: List[ResolvedItem] = field(default_factory=list)


def resolve_orders(
    orders: List[ParsedOrder],
    card_repo,
    set_repo,
    printing_repo,
) -> List[ResolvedOrder]:
    """Resolve parsed orders by matching items to cards in the local DB."""
    resolved = []
    for order in orders:
        resolved_order = ResolvedOrder(parsed=order)
        for item in order.items:
            resolved_item = _resolve_item(
                item, card_repo, set_repo, printing_repo
            )
            resolved_order.items.append(resolved_item)
        resolved.append(resolved_order)
    return resolved


TOTAL_FIELDS = ("subtotal", "shipping", "tax", "total")
#: What a re-import refreshes. A paste that does not state one leaves it alone.
SHIPPING_FIELDS = ("shipping_status", "tracking_number", "estimated_delivery")


def _cents(value):
    return None if value is None else round(float(value), 2)


def compare_to_stored(resolved: ResolvedOrder, order_repo, conn) -> Dict:
    """Classify a pasted order against the stored order of the same key.

    Returns ``{"import_state", "differences", "order_id", "lacking"}``.
    ``lacking`` is a list of ``(item, count)`` the stored order has fewer
    copies of than the paste, by (printing_id, finish, condition, price).
    Items that resolved to no printing take no part. A shipping status, tracking
    number or expected delivery the paste states and the stored order lacks or
    has otherwise is a "shipping" difference. A canceled paste lacks no copies.
    """
    parsed = resolved.parsed
    stored = order_repo.find(parsed.order_number, parsed.seller_name)
    if stored is None:
        return {"import_state": "new", "differences": [], "order_id": None, "lacking": []}

    # (printing, finish, condition, price) -> count, plus display info
    stored_counts: Dict[tuple, int] = {}
    info: Dict[str, dict] = {}
    rows = conn.execute(
        """SELECT c.printing_id, c.finish, c.condition, c.purchase_price,
                  p.set_code, p.collector_number, cd.name
           FROM collection c
           JOIN printings p ON p.printing_id = c.printing_id
           JOIN cards cd ON cd.oracle_id = p.oracle_id
           WHERE c.order_id = ?""",
        (stored.id,),
    ).fetchall()
    for r in rows:
        key = (r[0], r[1], r[2], _cents(r[3]))
        stored_counts[key] = stored_counts.get(key, 0) + 1
        info[r[0]] = {"card_name": r[6], "set_code": r[4], "collector_number": r[5]}

    pasted_counts: Dict[tuple, int] = {}
    first_item: Dict[tuple, ResolvedItem] = {}
    for item in resolved.items:
        if not item.printing_id:
            continue
        key = (
            item.printing_id,
            normalize_finish("foil" if item.parsed.foil else "nonfoil"),
            normalize_condition(item.parsed.condition),
            _cents(item.parsed.price),
        )
        pasted_counts[key] = pasted_counts.get(key, 0) + item.parsed.quantity
        first_item.setdefault(key, item)
        info[item.printing_id] = {
            "card_name": item.card_name or item.parsed.card_name,
            "set_code": item.set_code,
            "collector_number": item.collector_number,
        }

    differences = []

    def _group(counts):
        g: Dict[tuple, Dict[Optional[float], int]] = {}
        for (pid, fin, cond, price), n in counts.items():
            g.setdefault((pid, fin, cond), {})[price] = n
        return g

    sg, pg = _group(stored_counts), _group(pasted_counts)
    for ident in sorted(set(sg) | set(pg), key=lambda k: tuple(str(x) for x in k)):
        pid, fin, cond = ident
        base = {"printing_id": pid, "finish": fin, "condition": cond, **info[pid]}
        s_prices, p_prices = sg.get(ident), pg.get(ident)
        s_qty = sum(s_prices.values()) if s_prices else 0
        p_qty = sum(p_prices.values()) if p_prices else 0
        if s_prices is None:
            differences.append({**base, "kind": "missing_in_stored", "stored": 0, "pasted": p_qty})
        elif p_prices is None:
            differences.append({**base, "kind": "missing_in_paste", "stored": s_qty, "pasted": 0})
        else:
            if s_qty != p_qty:
                differences.append({**base, "kind": "quantity", "stored": s_qty, "pasted": p_qty})
            # With equal counts compare the price multisets; with unequal
            # counts only which prices appear can be compared.
            price_differs = (s_prices != p_prices) if s_qty == p_qty else (set(s_prices) != set(p_prices))
            if price_differs:
                differences.append({
                    **base, "kind": "price",
                    "stored": sorted(s_prices, key=lambda x: (x is None, x)),
                    "pasted": sorted(p_prices, key=lambda x: (x is None, x)),
                })

    for f in TOTAL_FIELDS:
        sv, pv = _cents(getattr(stored, f)), _cents(getattr(parsed, f))
        if sv != pv:
            differences.append({"kind": "total", "field": f, "stored": sv, "pasted": pv})

    for f in SHIPPING_FIELDS:
        sv, pv = getattr(stored, f), getattr(parsed, f)
        if pv is not None and sv != pv:
            differences.append({"kind": "shipping", "field": f, "stored": sv, "pasted": pv})

    # A copy is lacking when the paste has more copies of a (printing, finish,
    # condition) than the stored order. A pure re-pricing (same count) adds
    # nothing: the stored copies are the same physical cards. The added copies
    # take the pasted prices the stored order has fewer of.
    lacking = []
    for ident, p_prices in ({} if parsed.shipping_status == "canceled" else pg).items():
        shortage = sum(p_prices.values()) - sum(sg.get(ident, {}).values())
        for price, n in sorted(p_prices.items(), key=lambda kv: (kv[0] is None, kv[0])):
            if shortage <= 0:
                break
            take = min(shortage, max(0, n - sg.get(ident, {}).get(price, 0)))
            if take:
                lacking.append((first_item[ident + (price,)], take))
                shortage -= take

    return {
        "import_state": "changed" if differences else "unchanged",
        "differences": differences,
        "order_id": stored.id,
        "lacking": lacking,
    }


def _resolve_set_code(set_hint: Optional[str], set_repo) -> Optional[str]:
    """Map a vendor set name to a set code using local DB."""
    if not set_hint:
        return None

    # Check hardcoded map first
    if set_hint.upper() in SET_NAME_MAP:
        return SET_NAME_MAP[set_hint.upper()]

    # Try local DB — check if it's already a valid set code
    s = set_repo.get(set_hint.lower())
    if s:
        return s.set_code

    # Try local DB — search by set name
    s = set_repo.get_by_name(set_hint)
    if s:
        return s.set_code

    return None


def _is_non_mtg(set_hint: Optional[str]) -> bool:
    """Check if a set hint indicates a non-MTG product (Pokemon, Lorcana, etc.)."""
    if not set_hint:
        return False
    upper = set_hint.upper()
    return any(upper.startswith(prefix) for prefix in NON_MTG_PREFIXES)


def _printing_matches_treatment(p, treatment: Optional[str]) -> bool:
    """Check if a printing matches the expected treatment (borderless, extended art, etc.)."""
    fe = p.frame_effects if isinstance(p.frame_effects, list) else []
    if isinstance(p.frame_effects, str):
        import json
        try:
            fe = json.loads(p.frame_effects)
        except (json.JSONDecodeError, TypeError):
            fe = []

    if treatment:
        t = treatment.lower()
        if "borderless" in t:
            return p.border_color == "borderless"
        if "extended" in t:
            return "extendedart" in fe
        if "showcase" in t:
            return "showcase" in fe
        # Unknown treatment — don't filter
        return True

    # No treatment = regular printing (black border, no borderless/extendedart)
    return p.border_color != "borderless" and "extendedart" not in fe


def _find_card_local(
    card_name: str, card_repo, printing_repo,
    set_code: Optional[str], treatment: Optional[str] = None,
    set_hint: Optional[str] = None,
) -> Optional[ResolvedItem]:
    """Try to find a card in the local DB. Returns ResolvedItem or None."""
    candidates = []  # (card, printing), candidate order then printing order
    for card in card_repo.candidates_by_name(card_name):
        for p in printing_repo.get_by_oracle_id(card.oracle_id):
            candidates.append((card, p))

    # An Art Series card is only what the line says it is when it says "Art Card".
    if "art card" not in card_name.lower():
        candidates = [(c, p) for c, p in candidates if p.layout != "art_series"]
    if not candidates:
        return None

    def _make_result(card, p, error=None):
        return ResolvedItem(
            parsed=None,  # caller sets this
            printing_id=p.printing_id,
            card_name=card.name,
            set_code=p.set_code,
            collector_number=p.collector_number,
            image_uri=p.image_uri,
            layout=p.layout,
            error=error,
        )

    if set_code:
        in_set = [(c, p) for c, p in candidates if p.set_code == set_code]
        for c, p in in_set:
            if _printing_matches_treatment(p, treatment):
                return _make_result(c, p)
        if in_set:
            return _make_result(*in_set[0])
        card, p = candidates[0]
        return _make_result(card, p, error=(
            f"No printing of {card_name} in set {set_hint or set_code}; "
            f"used {p.set_code} {p.collector_number}"
        ))

    return _make_result(*candidates[0])


def _resolve_item(
    item: ParsedOrderItem,
    card_repo,
    set_repo,
    printing_repo,
) -> ResolvedItem:
    """Resolve a single order item to a card using local DB only."""
    resolved = ResolvedItem(parsed=item)

    # Skip non-MTG products immediately
    if _is_non_mtg(item.set_hint):
        resolved.error = f"Non-MTG product: {item.card_name}"
        return resolved

    # Clean card name — remove collector number suffixes like "(0393)"
    card_name = item.card_name
    card_name = re.sub(r'\s*\(\d+\)\s*$', '', card_name)
    # Remove collector number suffixes like "- 065/182"
    card_name = re.sub(r'\s*-\s*\d+/\d+\s*$', '', card_name)
    # Remove collector number suffixes like "- 026"
    card_name = re.sub(r'\s*-\s*\d+\s*$', '', card_name)

    set_code = _resolve_set_code(item.set_hint, set_repo)

    treatment = item.treatment

    # Best path: exact set_code + collector_number lookup (e.g., from CK HTML)
    if set_code and item.collector_number:
        p = printing_repo.get_by_set_cn(set_code, item.collector_number)
        if p:
            card = card_repo.get(p.oracle_id)
            resolved.printing_id = p.printing_id
            resolved.card_name = card.name if card else card_name
            resolved.set_code = p.set_code
            resolved.collector_number = p.collector_number
            resolved.image_uri = p.image_uri
            resolved.layout = p.layout
            return resolved

    # Try local DB — full name
    result = _find_card_local(card_name, card_repo, printing_repo, set_code, treatment, item.set_hint)
    if result:
        result.parsed = item
        return result

    # For names with " - " (e.g. "FF Name - MTG Name"), try just the MTG part
    if " - " in card_name:
        mtg_name = card_name.split(" - ", 1)[1].strip()
        result = _find_card_local(mtg_name, card_repo, printing_repo, set_code, treatment, item.set_hint)
        if result:
            result.parsed = item
            return result

    resolved.error = f"Card not found: {card_name} (run `mtg cache all` to populate)"
    return resolved


def _add_missing_copies(comparison, order_repo, collection_repo, conn, status, source, ts, batch_repo, summary) -> int:
    """Add the copies a changed stored order lacks, on its order_id and batch."""
    if not comparison["lacking"]:
        return 0
    order_id = comparison["order_id"]
    batch_id = order_repo.batch_id_of(order_id)
    added = 0
    for item, count in comparison["lacking"]:
        for _ in range(count):
            new_id = collection_repo.add(CollectionEntry(
                id=None,
                printing_id=item.printing_id,
                finish=normalize_finish("foil" if item.parsed.foil else "nonfoil"),
                condition=normalize_condition(item.parsed.condition),
                purchase_price=item.parsed.price,
                source=source,
                status=status,
                order_id=order_id,
                acquired_at=ts,
                batch_id=batch_id,
            ))
            summary["cards_added"] += 1
            summary["collection_ids"].append(new_id)
            added += 1
    if batch_repo and batch_id and added:
        batch_repo.increment_card_count(batch_id, added)
    return added


def _refresh_shipping(comparison, parsed, order_repo) -> bool:
    """Write the shipping fields the paste states and the stored order differs in.
    A cancellation releases the order's copies still on order (OrderRepository.update)."""
    changed = {d["field"]: d["pasted"] for d in comparison["differences"] if d["kind"] == "shipping"}
    if not changed:
        return False
    order = order_repo.get(comparison["order_id"])
    for name, value in changed.items():
        setattr(order, name, value)
    if "tracking_number" in changed:
        order.tracking_url = parsed.tracking_url
    order_repo.update(order)
    return True


def commit_orders(
    resolved_orders: List[ResolvedOrder],
    order_repo,
    collection_repo,
    conn,
    status: str = "ordered",
    source: str = "order_import",
    batch_repo=None,
) -> Dict:
    """Commit resolved orders to the database.

    Creates order records, batch records, and collection entries (or links existing ones).

    Returns summary dict with counts.
    """
    summary = {
        "orders_created": 0,
        "orders_skipped": 0,
        "orders_updated": 0,
        "cards_added": 0,
        "cards_skipped": 0,
        "errors": [],
        "collection_ids": [],
        "order_ids": [],  # the orders that gained copies or were created
    }

    ts = now_iso()

    for resolved in resolved_orders:
        parsed = resolved.parsed

        # An existing order (same order_number + seller) is never recreated;
        # it receives only the copies it lacks. The state is worked out here,
        # never taken from the client.
        comparison = compare_to_stored(resolved, order_repo, conn)
        if comparison["import_state"] != "new":
            refreshed = _refresh_shipping(comparison, parsed, order_repo)
            added = _add_missing_copies(
                comparison, order_repo, collection_repo, conn, status, source, ts, batch_repo, summary,
            )
            changed = added or refreshed
            summary["orders_updated" if changed else "orders_skipped"] += 1
            if changed:
                summary["order_ids"].append(comparison["order_id"])
            continue

        # Create order record
        order = Order(
            id=None,
            order_number=parsed.order_number,
            source=parsed.source,
            seller_name=parsed.seller_name,
            order_date=parsed.order_date,
            subtotal=parsed.subtotal,
            shipping=parsed.shipping,
            tax=parsed.tax,
            total=parsed.total,
            shipping_status=parsed.shipping_status,
            estimated_delivery=parsed.estimated_delivery,
            tracking_number=parsed.tracking_number,
            tracking_url=parsed.tracking_url,
            created_at=ts,
        )
        order_id = order_repo.add(order)
        summary["orders_created"] += 1
        summary["order_ids"].append(order_id)

        batch_id = order_repo.add_batch(order_id, order) if batch_repo else None

        batch_card_count = 0
        # A canceled order's copies are never on their way: it adds none.
        for item in ([] if parsed.shipping_status == "canceled" else resolved.items):
            if not item.printing_id:
                summary["errors"].append(item.error or f"Unresolved: {item.parsed.card_name}")
                continue
            if item.error:
                summary["errors"].append(item.error)

            for _ in range(item.parsed.quantity):
                # One physical card per ordered quantity → one new collection row.
                # Never reuse a pre-existing entry: an order is a distinct
                # acquisition, and copies you already own (from Moxfield import,
                # corner ingest, other orders, …) are different physical cards.
                # Order-level idempotency above already blocks re-importing the
                # same order, so this never double-adds.
                finish = normalize_finish("foil" if item.parsed.foil else "nonfoil")
                condition = normalize_condition(item.parsed.condition)
                entry = CollectionEntry(
                    id=None,
                    printing_id=item.printing_id,
                    finish=finish,
                    condition=condition,
                    purchase_price=item.parsed.price,
                    source=source,
                    status=status,
                    order_id=order_id,
                    acquired_at=ts,
                    batch_id=batch_id,
                )
                new_id = collection_repo.add(entry)
                summary["cards_added"] += 1
                summary["collection_ids"].append(new_id)
                batch_card_count += 1

        # Update batch card count
        if batch_repo and batch_id and batch_card_count:
            batch_repo.increment_card_count(batch_id, batch_card_count)

    conn.commit()
    return summary
