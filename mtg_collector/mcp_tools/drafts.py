"""Saved draft tools."""

from __future__ import annotations

from mtg_collector.db.models import DraftRepository
from mtg_collector.mcp_server import _ID, _STRING, Refusal, ToolSpec, _object, _Tenant
from mtg_collector.services.pull_list import pull_list, tick

_DRAFT_ID = _object({"id": _ID}, ("id",))
_BOOL = {"type": "boolean"}
_VIEW = {"id": _ID, "back": _BOOL, "seat": {"type": "integer", "minimum": 0, "maximum": 3},
         "left_out": _BOOL, "by_name": _BOOL}


def _list_drafts(tenant: _Tenant, args: dict) -> dict:
    cube_id = int(args["cube_id"]) if args.get("cube_id") is not None else None
    with tenant.transaction() as conn:
        return {"drafts": DraftRepository(conn).list_all(cube_id=cube_id)}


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


def _pulled(tenant: _Tenant, args: dict, read) -> dict:
    view = {key: args[key] for key in _VIEW if key != "id" and args.get(key) is not None}
    with tenant.transaction() as conn:
        try:
            result = read(conn, int(args["id"]), view)
        except ValueError as e:
            raise Refusal(str(e)) from None
    if result is None:
        raise Refusal("draft not found")
    return result


def _get_pull_list(tenant: _Tenant, args: dict) -> dict:
    return _pulled(tenant, args, lambda conn, i, view: pull_list(conn, i, **view))


def _tick_pull_list(tenant: _Tenant, args: dict) -> dict:
    return _pulled(tenant, args, lambda conn, i, view: tick(
        conn, i, args["line"], args["ticked"], **view))


TOOLS = (
    ToolSpec(
        "list_drafts",
        "Drafts of the user's cubes, newest first (optionally filtered by cube_id): each "
        "with its name, cube, kind, date (made), state (under_way, over, abandoned), "
        "players (each with seat, name, bot, packs, deck_id and deck_name), pack summaries "
        "(number, round, seat, state, card_count — never cards), and half_decks laid out "
        "for a pack draft (deck_id, name, taken_by).",
        _object({"cube_id": _ID}), _list_drafts),
    ToolSpec(
        "get_draft",
        "One draft with its packs (or half_decks for a pack draft). While under_way, "
        "packs are sealed and carry no cards (cards is null); once over or abandoned, "
        "each pack carries its cards with printing, finish, taken_by seat and pick.",
        _DRAFT_ID, _get_draft),
    ToolSpec(
        "get_pull_list",
        "What to take out of the cube for a saved draft's decks. A card draft has a line a "
        "card (key, name, type, the set and number the cube holds, a chip per player with "
        "how many; need and have count copies, both_copies a double-faced card held twice "
        "that asks for both; have below need, or 0, says what the cube lacks; claimed_by "
        "names other drafts that have the copies out), in the order the cube is kept "
        "(heading by rarity), and lands: the basic lands not from the cube, a line a player. "
        "A pack draft has a line a pack. ticked of total count copies (or packs). The view: "
        "back true is Put back, the list after the game, with ticks of its own (put_back "
        "true once all are ticked); seat is one player's deck; left_out adds the "
        "sideboards; by_name sorts by name.",
        _object(_VIEW, ("id",)), _get_pull_list),
    ToolSpec(
        "tick_pull_list",
        "Tick (or untick) one line of a pull list, named by its key, in the view given as "
        "for get_pull_list, and answer that view. A tick covers the copies the line shows "
        "there. Ticking a line in Pull unticks it in Put back. It moves, assigns and releases "
        "no copy.",
        _object({**_VIEW, "line": _STRING, "ticked": _BOOL}, ("id", "line", "ticked")),
        _tick_pull_list),
    ToolSpec(
        "delete_draft",
        "Delete a saved draft: its players' decks, its deck group and its record, and "
        "nothing else. Another deck filed in that group stays, in no group. The cube and "
        "the collection are untouched. Ask the user first.",
        _DRAFT_ID, _delete_draft),
)
