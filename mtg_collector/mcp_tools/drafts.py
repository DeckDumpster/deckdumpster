"""Saved draft tools."""

from __future__ import annotations

from mtg_collector.db.models import DraftRepository
from mtg_collector.mcp_server import _ID, Refusal, ToolSpec, _object, _Tenant

_DRAFT_ID = _object({"id": _ID}, ("id",))


def _list_drafts(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        return {"drafts": DraftRepository(conn).list_all()}


def _get_draft(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        draft = DraftRepository(conn).get(int(args["id"]))
    if draft is None:
        raise Refusal("draft not found")
    return draft


def _delete_draft(tenant: _Tenant, args: dict) -> dict:
    with tenant.transaction() as conn:
        done = DraftRepository(conn).delete(int(args["id"]))
    if done is None:
        raise Refusal("draft not found")
    return {"deleted": int(args["id"]), **done}


TOOLS = (
    ToolSpec(
        "list_drafts",
        "The finished drafts of the user's cubes saved as decks, newest first: each with its "
        "name (its deck group's), cube, kind, date (made) and players, each player with "
        "their packs (pack deck ids) and deck (deck_id and deck_name, null once deleted). "
        "A draft is saved from the virtual table's link, on the /draft page.",
        _object(), _list_drafts),
    ToolSpec("get_draft", "One saved draft, as list_drafts gives it.", _DRAFT_ID, _get_draft),
    ToolSpec(
        "delete_draft",
        "Delete a saved draft: its players' decks, its deck group and its record, and "
        "nothing else. Another deck filed in that group stays, in no group. The cube and "
        "the collection are untouched. Ask the user first.",
        _DRAFT_ID, _delete_draft),
)
