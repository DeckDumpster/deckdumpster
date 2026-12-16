"""The set and booster tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
import shutil

import pytest

from mtg_collector.tenancy import paths
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "list_sets", "get_set_cards", "generate_booster", "get_booster_sheets",
}


def _set_of(world, card):
    return world.ok("get_card", printing_id=card["printing_id"])["set_code"]


def test_list_sets_reports_the_sets_pages_counts(world):
    sets = world.ok("list_sets")["sets"]
    assert sets == world.api("GET", "/api/sets/index")
    code = _set_of(world, world.two)
    row = next(s for s in sets if s["set_code"] == code)
    assert row["owned_all"] >= 1 and row["total_all"] > row["owned_all"]


def test_list_sets_names_every_set_and_product_a_booster_can_be_opened_from(world):
    booster_sets = world.ok("list_sets")["booster_sets"]
    assert [{"code": s["code"], "name": s["name"]} for s in booster_sets] \
        == world.api("GET", "/api/sets")
    fdn = next(s for s in booster_sets if s["code"] == "fdn")
    assert fdn["products"] == sorted(world.api("GET", "/api/products?set=fdn"))


def test_set_completion_and_owned_counts_are_the_callers_own(world, migrated_fixture_db):
    code = _set_of(world, world.two)
    # bobby gets the same catalogue and no copies.
    for sibling in paths.tenant_sqlite_siblings(world.ids["bobby"]):
        sibling.unlink(missing_ok=True)
    shutil.copyfile(migrated_fixture_db, paths.tenant_db_file(world.ids["bobby"]))

    row = next(s for s in world.ok("list_sets", who="bobby")["sets"] if s["set_code"] == code)
    assert row["owned_all"] == 0 and row["total_all"] > 0
    found = world.ok("get_set_cards", who="bobby", set_code=code, limit=1000)
    assert found["owned_all"] == 0
    assert found["rows"] and all(card["qty"] == 0 for card in found["rows"])


def test_get_set_cards_serves_set_browse_with_owned_counts_per_finish(world):
    code = _set_of(world, world.two)
    found = world.ok("get_set_cards", set_code=code.upper(), limit=1000)
    assert found == world.api("GET", f"/api/set-browse/{code}?limit=1000")
    card = next(c for c in found["rows"] if c["printing_id"] == world.two["printing_id"])
    assert card["qty"] == 2 and {"finish": "nonfoil", "qty": 2} in card["owned"]
    row = next(s for s in world.ok("list_sets")["sets"] if s["set_code"] == code)
    assert (row["owned_all"], row["total_all"]) == (found["owned_all"], found["total_all"])


def test_get_set_cards_takes_the_pages_view_and_paging(world):
    code = _set_of(world, world.two)
    found = world.ok("get_set_cards", set_code=code, filter="have", sort="name",
                     order="desc", sections=["base", "extended"], limit=1, offset=1)
    assert found == world.api(
        "GET", f"/api/set-browse/{code}?filter=have&sort=name&order=desc"
               "&sections=base,extended&limit=1&offset=1")
    # 1.0 is a JSON Schema integer, so the schema lets it through to the page's parser.
    assert found == world.ok("get_set_cards", set_code=code, filter="have", sort="name",
                             order="desc", sections=["base", "extended"], limit=1.0, offset=1.0)
    assert "not cached" in world.refused("get_set_cards", set_code="zzz")
    assert "alphanumeric" in world.refused("get_set_cards", set_code="a/b")


def test_generate_booster_returns_a_whole_pack_with_the_callers_owned_counts(world):
    pack = world.ok("generate_booster", set_code="FDN", product="play", seed=7)
    variants = world.ok("get_booster_sheets", set_code="fdn", product="play")["variants"]
    variant = next(v for v in variants if v["index"] == pack["variant_index"])
    assert len(pack["cards"]) == sum(variant["contents"].values())
    assert all(card["owned_qty"] == 0 for card in pack["cards"])

    drawn = pack["cards"][0]["printing_id"]
    finish = world.ok("get_card", printing_id=drawn)["finishes"]
    world.ok("add_copy", printing_id=drawn, finish=json.loads(finish)[0], qty=2)
    again = world.ok("generate_booster", set_code="fdn", product="play", seed=7)
    assert [c["owned_qty"] for c in again["cards"] if c["printing_id"] == drawn][0] == 2
    http = world.api("POST", "/api/generate",
                     json={"set_code": "fdn", "product": "play", "seed": 7})
    assert again["cards"] == http["cards"]
    theirs = world.ok("generate_booster", who="bobby", set_code="fdn", product="play", seed=7)
    assert all(card["owned_qty"] == 0 for card in theirs["cards"])


def test_get_booster_sheets_returns_what_the_sheets_page_reads(world):
    sheets = world.ok("get_booster_sheets", set_code="fdn", product="play")
    served = world.api("GET", "/api/sheets?set=fdn&product=play")
    # The sheets are gathered from a set, so their key order is not part of either answer.
    assert sheets == served and sheets["sheets"] and sheets["variants"]


def test_a_named_sheet_is_returned_alone_as_it_is_in_the_whole_answer(world):
    whole = world.ok("get_booster_sheets", set_code="fdn", product="play")
    name = sorted(whole["sheets"])[0]
    one = world.ok("get_booster_sheets", set_code="fdn", product="play", sheet=name)
    assert one == {**whole, "sheets": {name: whole["sheets"][name]}}
    assert one == world.api("GET", f"/api/sheets?set=fdn&product=play&sheet={name}")


def test_sheets_asked_for_without_cards_are_their_headers_alone(world):
    whole = world.ok("get_booster_sheets", set_code="fdn", product="play")
    bare = world.ok("get_booster_sheets", set_code="fdn", product="play", cards=False)
    headers = {name: {k: v for k, v in entry.items() if k != "cards"}
               for name, entry in whole["sheets"].items()}
    assert bare == {**whole, "sheets": headers}
    assert bare == world.api("GET", "/api/sheets?set=fdn&product=play&cards=0")

    name = sorted(headers)[0]
    one = world.ok("get_booster_sheets", set_code="fdn", product="play", sheet=name, cards=False)
    assert one == {**whole, "sheets": {name: headers[name]}}
    assert one == world.api("GET", f"/api/sheets?set=fdn&product=play&sheet={name}&cards=0")


def test_an_unknown_sheet_is_refused_naming_the_products_sheets(world):
    name = sorted(world.ok("get_booster_sheets", set_code="fdn", product="play")["sheets"])[0]
    assert name in world.refused(
        "get_booster_sheets", set_code="fdn", product="play", sheet="nonesuch")
    for unknown in ("nonesuch", ""):
        r = world.client.get(
            f"/api/sheets?set=fdn&product=play&sheet={unknown}",
            headers={"Authorization": f"Bearer {world.tokens['alice']}"})
        assert r.status_code == 400 and name in r.json()["error"]


@pytest.mark.parametrize("tool", ["generate_booster", "get_booster_sheets"])
def test_a_booster_that_does_not_exist_is_refused_naming_what_does(world, tool):
    assert "play" in world.refused(tool, set_code="fdn", product="jumbo")
    unknown = world.refused(tool, set_code="zzz", product="play")
    assert "no booster data" in unknown and "booster_sets" in unknown
