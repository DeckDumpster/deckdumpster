"""Wishlist writes shared by the ``/api/wishlist`` routes and the ``/mcp`` tools.

Reading, fulfilling and deleting an entry are ``WishlistRepository`` calls; adding
and updating one have rules of their own, which live here. Neither commits.
"""

from mtg_collector.db.models import (
    CardRepository,
    PrintingRepository,
    WishlistEntry,
    WishlistRepository,
)

UPDATABLE_FIELDS = ("printing_id", "max_price", "priority", "notes")


class WishlistRefused(ValueError):
    """An entry or change the caller has to describe differently."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _check_values(values: dict) -> None:
    priority = values.get("priority", 0)
    if type(priority) is not int:
        raise WishlistRefused("priority must be an integer")
    max_price = values.get("max_price")
    if max_price is not None and type(max_price) not in (int, float):
        raise WishlistRefused("max_price must be a number or null")
    notes = values.get("notes")
    if notes is not None and not isinstance(notes, str):
        raise WishlistRefused("notes must be a string or null")


def _resolve_card(conn, name: str, set_code: str | None, number: str | None):
    """(oracle_id, printing_id or None for any printing) of the card an entry names."""
    cards = CardRepository(conn).candidates_by_name(name)
    if not cards:
        raise WishlistRefused(
            f"No card found matching '{name}' (run `mtg cache all` to populate)", 404)
    if not set_code:
        if number:
            raise WishlistRefused("collector_number needs set_code")
        return cards[0].oracle_id, None
    printings = PrintingRepository(conn)
    for card in cards:
        for p in printings.get_by_oracle_id(card.oracle_id):
            if p.set_code == set_code.lower() and (not number or p.collector_number == number):
                return card.oracle_id, p.printing_id
    wanted = f"set {set_code}" + (f" number {number}" if number else "")
    raise WishlistRefused(f"No printing of '{name}' in {wanted}", 404)


def add_entry(conn, data: dict, source: str) -> dict:
    """Add the entry ``data`` describes; returns it as the list shows it."""
    name = (data.get("name") or "").strip()
    if not name:
        raise WishlistRefused("name is required")
    _check_values(data)
    oracle_id, printing_id = _resolve_card(
        conn, name, data.get("set_code"), data.get("collector_number"))
    repo = WishlistRepository(conn)
    new_id = repo.add(WishlistEntry(
        id=None,
        oracle_id=oracle_id,
        printing_id=printing_id,
        max_price=data.get("max_price"),
        priority=data.get("priority", 0),
        notes=data.get("notes"),
        source=source,
    ))
    return repo.view(new_id)


def update_entry(conn, entry_id: int, changes: dict) -> dict | None:
    """Write the fields present in ``changes``; None for an unknown entry.

    ``printing_id`` null means any printing of the entry's card, and empty notes
    are cleared.
    """
    repo = WishlistRepository(conn)
    entry = repo.get(entry_id)
    if entry is None:
        return None
    if not isinstance(changes, dict):
        raise WishlistRefused("the change must be an object")
    for key in changes:
        if key not in UPDATABLE_FIELDS:
            raise WishlistRefused(
                f"unknown key '{key}'; an update takes {', '.join(UPDATABLE_FIELDS)}")
    if changes.get("notes") == "":
        changes = {**changes, "notes": None}
    _check_values(changes)
    printing_id = changes.get("printing_id")
    if printing_id is not None:
        printing = PrintingRepository(conn).get(printing_id)
        if printing is None:
            raise WishlistRefused(f"unknown printing_id {printing_id!r}")
        if printing.oracle_id != entry.oracle_id:
            raise WishlistRefused(f"printing_id {printing_id!r} is a printing of another card")
    for key, value in changes.items():
        setattr(entry, key, value)
    repo.update(entry)
    return repo.view(entry_id)
