"""A saved draft's pull list (`/api/drafts/<id>/pull`) and the order of a cube.

Every call goes through ``unmoved``: reading and ticking leave the collection, the decks'
copies and plans, the cube's holdings and the movement log identical.

To run: uv run pytest tests/test_pull_list.py -v
"""

import json

import pytest

from tests.test_deck_status_filter import World
from tests.test_drafts import HELD_SQL, call, draft, packs_player, player, stock

UNMOVED = (*HELD_SQL, "SELECT * FROM deck_expected_cards ORDER BY id")
BACK_FACE = json.dumps({"card_faces": [{}, {"image_uris": {"normal": "https://img.test/back.jpg"}}]})


def unmoved(world, act):
    before = [world.run(sql) for sql in UNMOVED]
    result = act()
    assert [world.run(sql) for sql in UNMOVED] == before
    return result


def save(world, data):
    return call(world, "POST", "/api/drafts", {"draft": data})["draft_id"]


def pull(world, draft_id, query="", status=200):
    return unmoved(world, lambda: call(
        world, "GET", f"/api/drafts/{draft_id}/pull{query}", status=status))


def tick(world, draft_id, line, ticked=True, query="", status=200):
    return unmoved(world, lambda: call(
        world, "POST", f"/api/drafts/{draft_id}/pull{query}",
        {"line": line, "ticked": ticked}, status=status))


def tick_all(world, draft_id, query=""):
    for line in pull(world, draft_id, query)["lines"]:
        if line["have"]:
            tick(world, draft_id, line["key"], query=query)
    return pull(world, draft_id, query)


def line(view, key):
    (found,) = [row for row in view["lines"] if row["key"] == key]
    return found


def copies(view):
    return {row["key"]: {p["seat"]: p["count"] for p in row["players"]} for row in view["lines"]}


def count(view):
    return view["ticked"], view["total"]


def hold(world, pid, n=1, finish="nonfoil"):
    for copy_id in world.own(pid, n=n, finish=finish):
        world.run("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, 1)", copy_id)


def number(world, pid, value, rarity="common", set_code="tst"):
    world.run("UPDATE printings SET collector_number = ?, number_sortable = ?, rarity = ?, "
              "set_code = ? WHERE printing_id = ?", value, int(value), rarity, set_code, pid)


@pytest.fixture
def world(tmp_path):
    w = World(str(tmp_path / "pull.sqlite"))
    stock(w)
    return w


def seated(seat, name):
    return player(seat, name, main=(("bear", "nonfoil", 1),), side=(), basics={"W": seat + 1})


@pytest.mark.parametrize("names", [("Ana", "Bo"), ("Ana", "Bo", "Cy"), ("Ana", "Bo", "Cy", "Di")],
                         ids=["two", "three", "four"])
def test_the_list_and_the_lands_apart_add_up_to_exactly_the_decks(world, names):
    hold(world, "bear", n=2)
    draft_id = save(world, draft(*[seated(i, n) for i, n in enumerate(names)]))

    view = pull(world, draft_id)

    assert copies(view) == {"o-bear": {i: 1 for i in range(len(names))}}
    assert [(row["seat"], row["lands"]) for row in view["lands"]] == [
        (i, [{"name": "Plains", "count": i + 1}]) for i in range(len(names))]
    for i, name in enumerate(names):
        (deck,) = [d for d in call(world, "GET", "/api/decks") if d["name"] == f"{name}'s deck"]
        expected = call(world, "GET", f"/api/decks/{deck['id']}/expected")
        one = pull(world, draft_id, f"?seat={i}")
        assert (sum(p["count"] for row in one["lines"] for p in row["players"])
                + sum(n["count"] for row in one["lands"] for n in row["lands"])
                ) == sum(e["quantity"] for e in expected)


def test_a_basic_drafted_from_the_cube_is_a_card_and_the_rest_are_lands(world):
    hold(world, "island", n=2)
    draft_id = save(world, draft(player(main=(("island", "nonfoil", 2),), side=(),
                                        basics={"U": 5})))

    view = pull(world, draft_id)

    assert copies(view) == {"o-island": {0: 2}}
    assert view["lands"][0]["lands"] == [{"name": "Island", "count": 5}]
    assert count(view) == (0, 2)
    assert tick(world, draft_id, "lands:0")["lands"][0]["ticked"] is True
    assert count(pull(world, draft_id)) == (0, 2)


def test_packs_are_a_line_each_with_whose_it_is(world):
    draft_id = save(world, draft(packs_player(0, "Ana", 50), packs_player(1, "Bo", 51),
                                 kind="packs"))

    view = pull(world, draft_id)

    assert [(row["name"], row["cards"], row["players"]) for row in view["lines"]] == [
        ("Pack 50", 2, [{"seat": 0, "count": 1}]), ("Pack 51", 2, [{"seat": 1, "count": 1}])]
    assert view["order"] is None and view["lands"] == []
    assert count(tick(world, draft_id, "pack:50")) == (1, 2)

    # A pack no longer in the cube says so and can't be ticked.
    world.run("DELETE FROM cube_packs WHERE deck_id = 51")
    gone = line(pull(world, draft_id), "pack:51")
    assert (gone["name"], gone["have"]) == ("Pack 51", 0)
    tick(world, draft_id, "pack:51", status=400)
    assert count(pull(world, draft_id)) == (1, 1)


def test_cards_left_out_join_the_list_and_untick_a_line_that_asks_for_more(world):
    draft_id = save(world, draft(player(main=(("bear", "nonfoil", 1),),
                                        side=(("bear", "nonfoil", 1), ("elf", "nonfoil", 1)))))

    assert list(copies(pull(world, draft_id))) == ["o-bear"]
    assert line(tick(world, draft_id, "o-bear"), "o-bear")["ticked"] is True

    more = pull(world, draft_id, "?left_out=1")
    assert copies(more) == {"o-bear": {0: 2}, "o-elf": {0: 1}}
    assert line(more, "o-bear")["ticked"] is False and count(more) == (1, 3)


def test_a_card_the_cube_no_longer_holds_and_one_it_holds_too_few_of(world):
    draft_id = save(world, draft(player(main=(("bear", "nonfoil", 2), ("elf", "nonfoil", 2)),
                                        side=())))
    world.run("DELETE FROM cube_copies WHERE collection_id IN "
              "(SELECT id FROM collection WHERE printing_id = 'bear')")
    world.run("DELETE FROM cube_copies WHERE collection_id = "
              "(SELECT MIN(id) FROM collection WHERE printing_id = 'elf')")
    # The packs' elves are the cube's too: take them out of it.
    world.run("DELETE FROM cube_packs")

    view = pull(world, draft_id)

    gone, few = line(view, "o-bear"), line(view, "o-elf")
    assert (gone["need"], gone["have"], gone["set"]) == (2, 0, "TST")
    assert (few["need"], few["have"]) == (2, 1)
    assert count(view) == (0, 1)
    tick(world, draft_id, "o-bear", status=400)
    assert count(tick(world, draft_id, "o-elf")) == (1, 1)


def test_another_printing_in_its_place_is_named(world):
    draft_id = save(world, draft(player(main=(("elf", "nonfoil", 1),), side=())))
    world.run("INSERT INTO sets (set_code, set_name) VALUES ('oth', 'Other Set')")
    world.card("elf-two", "Elf", oracle="o-elf")
    number(world, "elf-two", "77", set_code="oth")
    world.run("DELETE FROM cube_copies")
    world.run("DELETE FROM cube_packs")
    hold(world, "elf-two")

    elf = line(pull(world, draft_id), "o-elf")

    assert (elf["set"], elf["number"], elf["have"]) == ("OTH", "77", 1)
    assert [(p["set"], p["number"], p["count"]) for p in elf["printings"]] == [("OTH", "77", 1)]


def test_a_double_faced_card_held_twice_asks_for_both_copies(world):
    world.card("wolf", "Man // Wolf")
    world.run("UPDATE printings SET layout = 'transform', raw_json = ? WHERE printing_id = 'wolf'",
              BACK_FACE)
    hold(world, "wolf", n=2)
    world.run("UPDATE cubes SET rule_set_code = 'tst', rule_no_basics = 1, rule_common = 1, "
              "rule_uncommon = 1, rule_rare = 1, rule_mythic = 1")
    draft_id = save(world, draft(player(main=(("wolf", "nonfoil", 1),), side=(), basics={})))

    view = pull(world, draft_id)

    wolf = line(view, "o-wolf")
    assert (wolf["need"], wolf["have"], wolf["both_copies"]) == (2, 2, True)
    assert wolf["players"] == [{"seat": 0, "count": 1}]
    assert count(view) == (0, 2)


def test_a_card_in_two_decks_ticked_for_one_player_is_still_to_pull_for_the_other(world):
    draft_id = save(world, draft(player(main=(("bear", "nonfoil", 2),), side=()),
                                 player(1, "Bo", main=(("bear", "nonfoil", 1),), side=())))

    assert count(tick(world, draft_id, "o-bear", query="?seat=0")) == (2, 2)

    assert count(pull(world, draft_id, "?seat=1")) == (0, 1)
    whole = pull(world, draft_id)
    assert line(whole, "o-bear")["ticked"] is False and count(whole) == (2, 3)
    assert line(tick(world, draft_id, "o-bear"), "o-bear")["ticked"] is True
    assert count(tick(world, draft_id, "o-bear", False, "?seat=1")) == (0, 1)
    assert count(pull(world, draft_id)) == (2, 3)
    pull(world, draft_id, "?seat=3", status=400)


def test_put_back_after_pull_has_ticks_of_its_own_and_the_left_out_cards_pulled(world):
    draft_id = save(world, draft(player(main=(("bear", "nonfoil", 1),),
                                        side=(("elf", "nonfoil", 1),))))
    assert copies(pull(world, draft_id, "?back=1")) == {"o-bear": {0: 1}}
    tick_all(world, draft_id, "?left_out=1")

    back = pull(world, draft_id, "?back=1")
    assert copies(back) == {"o-bear": {0: 1}, "o-elf": {0: 1}}
    assert count(back) == (0, 2) and back["lands"] == []
    assert (back["cards_out"], back["put_back"]) == (True, False)

    done = tick_all(world, draft_id, "?back=1")
    assert count(done) == (2, 2)
    assert (done["cards_out"], done["put_back"]) == (False, True)
    assert count(pull(world, draft_id, "?left_out=1")) == (2, 2)

    # Pulled again, it is out again.
    again = tick(world, draft_id, "o-bear")
    assert (again["cards_out"], again["put_back"]) == (True, False)


def test_a_line_another_draft_has_out_says_which_until_it_is_put_back(world):
    one = player(main=(("bear", "nonfoil", 2), ("elf", "nonfoil", 1)), side=(), basics={})
    first = save(world, draft(one))
    second = save(world, draft(one, table_id="d2", made="2027-01-02"))
    name = pull(world, first)["name"]
    assert line(pull(world, second), "o-bear")["claimed_by"] == []

    tick(world, first, "o-bear")
    tick(world, first, "o-elf")

    # Three bears are too few for two and two; the cube's elves are enough for both.
    view = pull(world, second)
    assert line(view, "o-bear")["claimed_by"] == [name]
    assert line(view, "o-elf")["claimed_by"] == []

    tick_all(world, first, "?back=1")
    assert line(pull(world, second), "o-bear")["claimed_by"] == []


def test_a_pack_another_draft_has_out_says_which(world):
    first = save(world, draft(packs_player(0, "Ana", 50), kind="packs"))
    second = save(world, draft(packs_player(0, "Bo", 50), kind="packs", table_id="d2"))
    tick(world, first, "pack:50")

    assert line(pull(world, second), "pack:50")["claimed_by"] == [pull(world, first)["name"]]


def test_deleting_a_draft_forgets_its_ticks(world):
    draft_id = save(world, draft())
    tick(world, draft_id, "o-bear")

    call(world, "DELETE", f"/api/drafts/{draft_id}")

    assert world.run("SELECT * FROM draft_ticks") == []
    pull(world, draft_id, status=404)


def test_a_cube_starts_by_name_and_its_order_is_the_lists_and_the_tables(world):
    world.run("INSERT INTO sets (set_code, set_name) VALUES ('oth', 'Other Set')")
    for pid, value, rarity in (("nine", "9", "common"), ("ten", "10", "common"),
                               ("gold", "2", "mythic"), ("odd", "1", "special")):
        world.card(pid, {"nine": "Zed", "ten": "Abe", "gold": "Mid", "odd": "Odd"}[pid])
        # In a set of their own, where no other card has these numbers.
        number(world, pid, value, rarity, set_code="oth")
        hold(world, pid)
    cards = tuple((pid, "nonfoil", 1) for pid in ("nine", "ten", "gold", "odd"))
    draft_id = save(world, draft(player(main=cards, side=(), basics={})))

    def read():
        view = pull(world, draft_id)
        return (call(world, "GET", "/api/play/cubes/1")["order"],
                [row["name"] for row in view["lines"]])

    assert read() == ("name", ["Abe", "Mid", "Odd", "Zed"])

    call(world, "PUT", "/api/cubes/1", {"order": "rarity"})

    assert read() == ("rarity", ["Zed", "Abe", "Mid", "Odd"])
    assert [row["heading"] for row in pull(world, draft_id)["lines"]] == [
        "Commons", "Commons", "Mythics", "Special"]
    assert [row["name"] for row in pull(world, draft_id, "?sort=name")["lines"]] == [
        "Abe", "Mid", "Odd", "Zed"]
    call(world, "PUT", "/api/cubes/1", {"order": "colour"}, status=400)
