"""Saving a finished draft as decks: `/api/drafts`, and what a draft's deck is afterwards.

Saving assigns, moves and releases no copy: every save and delete here goes through
``save`` or ``delete``, which hold the collection, the decks' copies, the cube's holdings
and the movement log identical.

To run: uv run pytest tests/test_drafts.py -v
"""

import base64
import json

import pytest

from tests.test_deck_status_filter import World, _request

HELD_SQL = ("SELECT * FROM collection ORDER BY id", "SELECT * FROM deck_cards ORDER BY id",
            "SELECT * FROM cube_copies ORDER BY collection_id",
            "SELECT * FROM cube_packs ORDER BY deck_id",
            "SELECT * FROM movement_log ORDER BY id")


def stock(world):
    """A cube of loose cards and two packs, and the basic lands the owner has none of."""
    world.card("bear", "Bear", finishes=("nonfoil", "foil"))
    world.card("elf", "Elf")
    world.card("ogre", "Ogre")
    world.card("plains", "Plains", "Basic Land — Plains")
    world.card("island", "Island", "Basic Land — Island")
    world.run("INSERT INTO cubes (id, name, created_at, updated_at) "
              "VALUES (1, 'Innistrad', 'now', 'now')")
    for copy_id in (world.own("bear", n=2) + world.own("bear", finish="foil")
                    + world.own("elf", n=2)):
        world.run("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, 1)", copy_id)
    for deck_id, pid in ((50, "ogre"), (51, "elf")):
        world.run("INSERT INTO decks (id, name, state_id, created_at, updated_at) "
                  "VALUES (?, ?, 2, 'now', 'now')", deck_id, f"Pack {deck_id}")
        world.repo(lambda repo: repo.add_cards(deck_id, world.own(pid, n=2)))
        world.run("INSERT INTO cube_packs (cube_id, deck_id) VALUES (1, ?)", deck_id)


def player(seat=0, name="Ana", main=(("bear", "nonfoil", 2), ("bear", "foil", 1)),
           side=(("elf", "nonfoil", 1),), basics=None, packs=()):
    return {"seat": seat, "name": name, "packs": list(packs),
            "main": [list(c) for c in main], "side": [list(c) for c in side],
            "basics": {"W": 3} if basics is None else basics}


def packs_player(seat, name, pack):
    return player(seat, name, main=(), side=(), basics={}, packs=[pack])


def draft(*players, table_id="d1", kind="quick", cube=1, made="2027-01-01"):
    return {"v": 1, "draft": table_id, "cube": cube, "kind": kind, "made": made,
            "players": list(players) or [player(), player(1, "Bo")]}


def link(data) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")


def call(world, method, path, body=None, status=200):
    got, answer = _request(world.path, method, path,
                           b"" if body is None else json.dumps(body).encode())
    answer = json.loads(answer)
    assert got == status, (path, got, answer)
    return answer


def _unmoved(world, act):
    before = [world.run(sql) for sql in HELD_SQL]
    result = act()
    assert [world.run(sql) for sql in HELD_SQL] == before
    return result


def save(world, data, **body):
    return _unmoved(world, lambda: call(world, "POST", "/api/drafts",
                                        {"draft": data, **body}))


def delete(world, draft_id):
    return _unmoved(world, lambda: call(world, "DELETE", f"/api/drafts/{draft_id}"))


def preview(world, data):
    return call(world, "POST", "/api/drafts/preview", {"draft": data})


def statuses(world, data):
    return [p["status"] for p in preview(world, data)["players"]]


def decks(world):
    """{name: (group, state, sorted (printing, zone, quantity, finish))} of the draft decks."""
    out = {}
    for deck in call(world, "GET", "/api/decks"):
        if deck["draft_id"] is not None:
            lines = call(world, "GET", f"/api/decks/{deck['id']}/expected")
            out[deck["name"]] = (deck["deck_group"], deck["state"], sorted(
                (e["printing_id"], e["zone"], e["quantity"], e["finish"]) for e in lines))
    return out


def deck_id(world, name):
    return next(d["id"] for d in call(world, "GET", "/api/decks") if d["name"] == name)


def saved_counts(world):
    return [world.run(f"SELECT COUNT(*) FROM {t}")[0][0]
            for t in ("drafts", "draft_players", "decks", "deck_groups", "deck_expected_cards")]


@pytest.fixture
def world(tmp_path):
    w = World(str(tmp_path / "drafts.sqlite"))
    stock(w)
    return w


GROUP = "Innistrad quick draft, 1 Jan 2027"


def test_saving_makes_a_ready_deck_a_player_in_one_group(world):
    done = save(world, draft())

    assert done["saved"] == [0, 1]
    lines = [("bear", "mainboard", 1, "foil"), ("bear", "mainboard", 2, "nonfoil"),
             ("elf", "sideboard", 1, "nonfoil"), ("plains", "mainboard", 3, "nonfoil")]
    assert decks(world) == {"Ana's deck": (GROUP, "ready", lines),
                            "Bo's deck": (GROUP, "ready", lines)}
    assert call(world, "GET", f"/api/deck-groups/{done['group_id']}")["draft_id"] == done["draft_id"]


def test_a_preview_writes_nothing(world):
    before = saved_counts(world)

    seen = preview(world, draft())

    assert (seen["name"], seen["group_id"], seen["gone"][0]["name"]) == (GROUP, None, "Bear")
    assert [(p["status"], p["drafted"], p["left_out"], p["size"]) for p in seen["players"]] == [
        ("new", 3, 1, 6)] * 2
    assert saved_counts(world) == before


def test_a_pack_drafts_deck_is_its_packs_as_they_are_now(world):
    data = draft(packs_player(0, "Ana", 50), packs_player(1, "Bo", 51), kind="packs")

    assert [p["packs"] for p in preview(world, data)["players"]] == [["Pack 50"], ["Pack 51"]]
    save(world, data)

    assert decks(world)["Ana's deck"][2] == [("ogre", "mainboard", 2, "nonfoil")]
    assert decks(world)["Bo's deck"][2] == [("elf", "mainboard", 2, "nonfoil")]


def test_saving_twice_adds_nothing_more(world):
    save(world, draft())
    before = saved_counts(world)

    assert statuses(world, draft()) == ["same", "same"]
    assert save(world, draft())["saved"] == []
    assert saved_counts(world) == before


def test_one_player_first_and_then_both_after_renames(world):
    first = save(world, draft(player()))
    call(world, "PUT", f"/api/decks/{deck_id(world, "Ana's deck")}",
         {"name": "Mine"})
    call(world, "PUT", f"/api/deck-groups/{first['group_id']}", {"name": "Friday"})

    assert statuses(world, draft()) == ["same", "new"]
    assert save(world, draft())["saved"] == [1]

    assert {name: d[0] for name, d in decks(world).items()} == {
        "Mine": "Friday", "Bo's deck": "Friday"}
    assert preview(world, draft())["name"] == "Friday"


def test_a_rebuilt_deck_is_replaced_only_when_asked(world):
    save(world, draft())
    rebuilt = draft(player(), player(1, "Bo", main=(("elf", "nonfoil", 2),), side=()))
    kept = decks(world)["Bo's deck"]

    assert statuses(world, rebuilt) == ["same", "differs"]
    assert save(world, rebuilt)["saved"] == []
    assert decks(world)["Bo's deck"] == kept

    assert save(world, rebuilt, replace=[1])["saved"] == [1]
    assert decks(world)["Bo's deck"][2] == [("elf", "mainboard", 2, "nonfoil"),
                                            ("plains", "mainboard", 3, "nonfoil")]
    assert len(decks(world)) == 2


def test_a_basic_land_in_another_printing_is_the_same_deck(world):
    save(world, draft())
    world.card("plains2", "Plains", "Basic Land — Plains", oracle="o-plains")
    world.own("plains2")

    assert statuses(world, draft()) == ["same", "same"]


def test_a_deleted_deck_stays_deleted_unless_asked_for(world):
    save(world, draft())
    call(world, "DELETE", f"/api/decks/{deck_id(world, "Bo's deck")}")

    assert statuses(world, draft()) == ["same", "deleted"]
    assert save(world, draft())["saved"] == []
    assert list(decks(world)) == ["Ana's deck"]

    assert save(world, draft(), restore=[1])["saved"] == [1]
    assert sorted(decks(world)) == ["Ana's deck", "Bo's deck"]


def test_two_drafts_of_one_cube_on_one_day_have_their_own_groups(world):
    save(world, draft())
    save(world, draft(table_id="d2"))

    assert sorted(g["name"] for g in call(world, "GET", "/api/deck-groups")) == [
        GROUP, f"{GROUP} (2)"]


def test_a_card_the_cube_no_longer_holds_is_saved_and_named(world):
    data = draft(player(main=(("ogre", "nonfoil", 1), ("bear", "foil", 2)), side=()))

    assert preview(world, data)["gone"] == [{"name": "Bear", "count": 1}]
    save(world, data)

    assert ("bear", "mainboard", 2, "foil") in decks(world)["Ana's deck"][2]


def _with(**changes):
    return lambda: draft() | changes


def _player(**changes):
    return lambda: draft(player() | changes)


WRONG = {
    "another version": _with(v=2), "no version": _with(v="1"),
    "an extra key": _with(extra=1), "no id": _with(draft=""), "a long id": _with(draft="x" * 101),
    "not their cube": _with(cube=2), "a cube that is no number": _with(cube="1"),
    "a huge cube": _with(cube=2**70), "a kind that is no word": _with(kind="sealed draft"),
    "a kind that is a list": _with(kind=["quick"]), "no date": _with(made="2027-13-01"),
    "a date with no dashes": _with(made="20270101"), "no players": _with(players=[]),
    "five players": _with(players=[player(s % 4) for s in range(5)]),
    "players that are no list": _with(players={}), "one seat twice": _with(
        players=[player(), player()]),
    "no such seat": _player(seat=4), "no name": _player(name=" "), "a long name": _player(
        name="x" * 61), "a pack in a card draft": _player(packs=[50]),
    "not this cube's pack": _player(packs=[99]), "no cards": _player(main=[]),
    "an unknown printing": _player(main=[["nope", "nonfoil", 1]]),
    "an unknown finish": _player(main=[["elf", "foil", 1]]),
    "a card of two parts": _player(main=[["elf", "nonfoil"]]),
    "no count": _player(main=[["elf", "nonfoil", 0]]),
    "half a card": _player(main=[["elf", "nonfoil", 1.5]]),
    "too many": _player(side=[["elf", "nonfoil", 101]]),
    "a side that is no list": _player(side="elf"), "no such basic": _player(basics={"X": 1}),
    "too many basics": _player(basics={"W": 101}), "basics as a list": _player(basics=[]),
    "cards in a packs draft": _with(kind="packs"),
    "one pack for two": _with(kind="packs", players=[packs_player(0, "Ana", 50),
                                                     packs_player(1, "Bo", 50)]),
    "a player short a key": _with(players=[{"seat": 0, "name": "Ana"}]),
    # The first player is sound: all of it is refused, not the second alone.
    "the second player": _with(players=[player(), player(1, "Bo", main=(("nope", "x", 1),))]),
    "not a draft": lambda: "draft",
}


@pytest.mark.parametrize("wrong", WRONG.values(), ids=WRONG)
def test_anything_wrong_refuses_the_whole_draft(world, wrong):
    before = saved_counts(world)

    for path in ("/api/drafts/preview", "/api/drafts"):
        assert call(world, "POST", path, {"draft": wrong()}, status=400)["error"]

    assert saved_counts(world) == before
    assert "decks" in call(world, "GET", "/api/play/decks")


@pytest.mark.parametrize("body", [
    b"{", b"[]", b"{}", b"[" * 60000, json.dumps({"draft": draft(), "pad": "x" * 100_000}).encode(),
], ids=["cut short", "a list", "no draft", "too deep", "too long"])
def test_a_damaged_or_oversized_body_saves_nothing(world, body):
    before = saved_counts(world)

    status, _ = _request(world.path, "POST", "/api/drafts", body)

    assert status == 400 and saved_counts(world) == before


def test_a_link_that_is_not_the_saved_draft_is_refused(world):
    save(world, draft())

    call(world, "POST", "/api/drafts", {"draft": draft(kind="booster")}, status=400)
    call(world, "POST", "/api/drafts", {"draft": draft(), "replace": "all"}, status=400)


def test_a_drafts_deck_takes_no_copies_and_records_none_an_ordinary_deck_does(world):
    save(world, draft())
    mine = deck_id(world, "Ana's deck")
    ordinary = call(world, "POST", "/api/decks", {"name": "Ordinary", "state": "ready"}, 201)["id"]
    for at in (mine, ordinary):
        call(world, "POST", f"/api/decks/{at}/expected",
             {"cards": [{"printing_id": "ogre", "quantity": 1}]})

    copy_id = world.own("ogre")[0]
    refused = _unmoved(world, lambda: call(world, "POST", f"/api/decks/{mine}/reassemble",
                                           {"collection_ids": [copy_id]}, 409))
    assert "from a draft" in refused["error"]
    for path in ("acquire", "materialize"):
        refused = _unmoved(world, lambda: call(world, "POST", f"/api/decks/{mine}/{path}",
                                               status=409))
        assert "from a draft" in refused["error"]
        call(world, "POST", f"/api/decks/{ordinary}/{path}")

    assert [d["name"] for d in call(world, "GET", "/api/play/decks")["decks"]
            if d["id"] in (mine, ordinary)] == ["Ordinary"]
    assert call(world, "GET", f"/api/decks/{mine}")["draft_name"] == GROUP


def test_deleting_a_draft_deletes_its_decks_group_and_record_and_nothing_else(world):
    done = save(world, draft())
    other = call(world, "POST", "/api/decks",
                 {"name": "Other", "deck_group": GROUP}, 201)["id"]
    packs = world.run("SELECT id FROM decks WHERE id IN (50, 51)")

    assert delete(world, done["draft_id"]) == {"decks_deleted": 2}

    assert [(d["id"], d["deck_group"]) for d in call(world, "GET", "/api/decks")] == [
        (other, None), (50, None), (51, None)]
    assert world.run("SELECT id FROM decks WHERE id IN (50, 51)") == packs
    assert saved_counts(world)[:2] == [0, 0]
    assert call(world, "GET", "/api/deck-groups") == []
    call(world, "DELETE", f"/api/drafts/{done['draft_id']}", status=404)


def test_off_refuses_the_saving_and_keeps_what_is_saved(world, monkeypatch):
    save(world, draft())
    kept = decks(world)
    monkeypatch.setenv("MTGC_DRAFTS", "off")

    for path in ("/api/drafts/preview", "/api/drafts"):
        call(world, "POST", path, {"draft": draft(table_id="d2")}, status=403)
    assert _request(world.path, "GET", "/draft")[0] == 404
    assert decks(world) == kept

    monkeypatch.delenv("MTGC_DRAFTS")
    assert _request(world.path, "GET", "/draft")[0] == 200


def test_a_line_in_two_finishes_moves_whole(world):
    save(world, draft())
    mine = deck_id(world, "Ana's deck")

    call(world, "POST", f"/api/decks/{mine}/lines/move",
         {"printing_id": "bear", "from_zone": "mainboard", "zone": "sideboard"})

    assert [line[1:] for line in decks(world)["Ana's deck"][2] if line[0] == "bear"] == [
        ("sideboard", 1, "foil"), ("sideboard", 2, "nonfoil")]
