"""The sealed product tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

from collections import Counter

import pytest

from tests import mcp_world
from tests.mcp_world import INVALID_PARAMS, provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "search_sealed_products", "get_sealed_product", "list_sealed", "get_sealed", "add_sealed",
    "update_sealed", "dispose_sealed", "delete_sealed", "open_sealed",
}


BUNDLE = "ec99d990-704c-5ad3-ae7f-f1dbc5fd5ceb"  # Bloomburrow Bundle: cards and sub-products


def _add_sealed(world, **extra):
    return world.ok("add_sealed", sealed_product_uuid=BUNDLE, **extra)["entry"]


def _entry_status(world, entry_id):
    return world.ok("get_sealed", id=entry_id)["entry"]["status"]


def test_search_sealed_products_finds_a_product_and_get_sealed_product_has_its_contents(world):
    found = world.ok("search_sealed_products", q="bloomburrow bundle")["products"]
    assert BUNDLE in [p["uuid"] for p in found]
    assert found == world.api("GET", "/api/sealed/products?q=bloomburrow+bundle")
    by_set = world.ok("search_sealed_products", set_code="blb")["products"]
    assert by_set == world.api("GET", "/api/sealed/products?set_code=blb")
    got = world.ok("get_sealed_product", uuid=BUNDLE)
    assert got["product"] == world.api("GET", f"/api/sealed/products/{BUNDLE}")
    assert got["contents"] == world.api("GET", f"/api/sealed/products/{BUNDLE}/contents")
    assert got["contents"]["openable"]
    assert "give q or set_code" in world.refused("search_sealed_products")
    assert "not found" in world.refused("get_sealed_product", uuid="nothing")


def test_add_sealed_is_listed_with_the_totals_the_stats_route_reports(world):
    entry = _add_sealed(world, quantity=2, purchase_price=20.0, notes="shelf")
    listed = world.ok("list_sealed")
    assert listed["entries"] == world.api("GET", "/api/sealed/collection")
    assert [e["id"] for e in listed["entries"]] == [entry["id"]]
    assert listed["totals"] == world.api("GET", "/api/sealed/collection/stats")
    assert listed["totals"]["total_quantity"] == 2
    assert listed["totals"]["total_cost"] == 40.0
    assert world.ok("list_sealed", status="sold")["entries"] == []
    assert world.ok("list_sealed", who="bobby")["entries"] == []
    assert "not found" in world.refused("add_sealed", sealed_product_uuid="nothing")


def test_update_sealed_changes_only_what_is_given(world):
    entry = _add_sealed(world, purchase_price=20.0, seller_name="LGS", notes="shelf")
    world.ok("update_sealed", id=entry["id"], quantity=3, condition="Damaged", notes=None)
    got = world.ok("get_sealed", id=entry["id"])["entry"]
    assert (got["quantity"], got["condition"], got["notes"]) == (3, "Damaged", None)
    assert (got["purchase_price"], got["seller_name"]) == (20.0, "LGS")
    assert "unknown key 'status'" in world.refused("update_sealed", id=entry["id"], status="sold")
    assert "not found" in world.refused("update_sealed", id=999999, quantity=1)


def test_dispose_sealed_leaves_what_the_pages_dispose_leaves(world):
    mine, pages = _add_sealed(world, quantity=3), _add_sealed(world, quantity=3)
    world.ok("dispose_sealed", ids=[mine["id"]], status="sold", sale_price=25.0, quantity=1)
    world.api("POST", f"/api/sealed/collection/{pages['id']}/dispose",
              json={"new_status": "sold", "sale_price": 25.0, "quantity": 1})
    entries = world.ok("list_sealed")["entries"]
    split = sorted((e["status"], e["quantity"], e["sale_price"]) for e in entries)
    assert split == [("owned", 2, None)] * 2 + [("sold", 1, 25.0)] * 2
    refusal = world.refused("dispose_sealed", ids=[mine["id"]], status="owned")
    assert "Cannot transition from 'owned' to 'owned'" in refusal
    assert "not found" in world.refused("dispose_sealed", ids=[999999], status="sold")


def test_dispose_sealed_of_several_skips_the_ones_that_cannot_move(world):
    first, second = _add_sealed(world), _add_sealed(world)
    world.ok("dispose_sealed", ids=[second["id"]], status="gifted")
    done = world.ok("dispose_sealed", ids=[first["id"], second["id"], 999999], status="listed")
    assert done == {"disposed": [first["id"]], "skipped": [second["id"], 999999]}
    assert _entry_status(world, first["id"]) == "listed"
    assert _entry_status(world, second["id"]) == "gifted"
    assert "one entry" in world.refused(
        "dispose_sealed", ids=[first["id"], second["id"]], status="sold", quantity=1)
    assert _entry_status(world, first["id"]) == "listed"


def test_delete_sealed_removes_the_entry(world):
    entry = _add_sealed(world)
    assert world.ok("delete_sealed", id=entry["id"]) == {"deleted": entry["id"]}
    assert world.ok("list_sealed")["entries"] == []
    assert "not found" in world.refused("get_sealed", id=entry["id"])
    assert "not found" in world.refused("delete_sealed", id=entry["id"])


def _copies_of_batch(world, batch_id):
    return Counter(mcp_world.query(
        world.db, "SELECT printing_id, finish, condition, status, source FROM collection "
                  "WHERE batch_id = ?", (batch_id,)))


def _sealed_rows(world, after):
    return Counter(mcp_world.query(
        world.db, "SELECT sealed_product_uuid, quantity, status, source, notes "
                  "FROM sealed_collection WHERE id > ?", (after,)))


def test_open_sealed_adds_what_the_pages_open_adds(world):
    first = _add_sealed(world)
    mine = world.ok("open_sealed", sealed_product_uuid=BUNDLE, condition="Lightly Played")
    assert mine["cards_added"] > 1 and mine["sealed_added"] > 0 and mine["errors"] == []
    assert _entry_status(world, first["id"]) == "opened"
    mine_sealed = _sealed_rows(world, first["id"])

    second = _add_sealed(world)
    pages = world.api("POST", "/api/sealed/open", json={
        "sealed_product_uuid": BUNDLE, "condition": "Lightly Played"})
    assert _copies_of_batch(world, mine["batch_id"]) == _copies_of_batch(world, pages["batch_id"])
    assert sum(_copies_of_batch(world, mine["batch_id"]).values()) == mine["cards_added"]
    assert mine_sealed == _sealed_rows(world, second["id"])


def test_opening_some_of_an_entry_splits_it_and_adds_that_many_times_the_cards(world):
    def standings():
        return sorted((e["status"], e["quantity"]) for e in world.ok("list_sealed")["entries"]
                      if e["sealed_product_uuid"] == BUNDLE)

    one = world.ok("open_sealed", sealed_product_uuid=BUNDLE)
    entry = _add_sealed(world, quantity=3)
    body = {"sealed_product_uuid": BUNDLE, "sealed_collection_id": entry["id"]}
    two = world.api("POST", "/api/sealed/open", json={**body, "quantity": 2})
    assert two["cards_added"] == 2 * one["cards_added"]
    assert two["sealed_added"] == 2 * one["sealed_added"]
    assert standings() == [("opened", 2), ("owned", 1)]
    for quantity in (0, 2):
        r = world.client.post("/api/sealed/open", json={**body, "quantity": quantity},
                              headers={"Authorization": f"Bearer {world.tokens['alice']}"})
        assert r.status_code == 400
    assert standings() == [("opened", 2), ("owned", 1)]


def test_open_sealed_records_an_untracked_product_only_when_asked(world):
    world.ok("open_sealed", sealed_product_uuid=BUNDLE)
    assert [e for e in world.ok("list_sealed")["entries"]
            if e["sealed_product_uuid"] == BUNDLE] == []
    world.ok("open_sealed", sealed_product_uuid=BUNDLE, track_in_sealed=True,
             purchase_price=30.0)
    [tracked] = [e for e in world.ok("list_sealed")["entries"]
                 if e["sealed_product_uuid"] == BUNDLE]
    assert (tracked["status"], tracked["purchase_price"]) == ("opened", 30.0)


@pytest.mark.parametrize("wrong", ["absent", "another_product", "not_owned"])
def test_open_sealed_of_an_entry_that_is_not_that_owned_product_adds_nothing(world, wrong):
    entry = _add_sealed(world)
    uuid, entry_id = BUNDLE, entry["id"]
    if wrong == "absent":
        entry_id = 999999
    elif wrong == "another_product":
        uuid = "3c98d1d5-738b-5b9a-8f09-0d78e9085786"
    else:
        world.ok("dispose_sealed", ids=[entry_id], status="sold")
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    world.refused("open_sealed", sealed_product_uuid=uuid, sealed_collection_id=entry_id)
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_the_sealed_routes_keep_their_status_codes_and_bodies(world):
    def answer(method, url, **kwargs):
        r = world.client.request(
            method, url, headers={"Authorization": f"Bearer {world.tokens['alice']}"}, **kwargs)
        return r.status_code, r.json()

    assert answer("POST", "/api/sealed/collection", json={}) == (
        400, {"error": "sealed_product_uuid required"})
    assert answer("GET", "/api/sealed/products/nothing") == (
        404, {"error": "Sealed product 'nothing' not found"})
    status, added = answer("POST", "/api/sealed/collection",
                           json={"sealed_product_uuid": BUNDLE, "quantity": 2})
    assert (status, added["quantity"], added["status"]) == (200, 2, "owned")
    url = f"/api/sealed/collection/{added['id']}"
    assert answer("PUT", url, json={"notes": "shelf"}) == (200, {"ok": True})
    assert _entry_status(world, added["id"]) == "owned"
    assert world.ok("get_sealed", id=added["id"])["entry"]["notes"] == "shelf"
    assert answer("PUT", "/api/sealed/collection/999999", json={}) == (
        404, {"error": "Not found"})
    assert answer("DELETE", url + "?confirm=true") == (200, {"ok": True})


JUMPSTART_PACK = "4498a9bc-294c-5036-91e5-031880296db8"  # Foundations Jumpstart Booster Pack


def test_get_sealed_product_names_a_jumpstart_boosters_themes(world):
    got = world.ok("get_sealed_product", uuid=JUMPSTART_PACK)
    assert got["jumpstart_themes"] == world.api(
        "GET", "/api/precons/decks?set_code=j25&kind=jumpstart")
    assert "jumpstart_themes" not in world.ok("get_sealed_product", uuid=BUNDLE)


def test_open_sealed_cracks_a_jumpstart_booster_as_the_page_does(world):
    mine, pages = (world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK)["entry"]
                   for _ in range(2))
    cracked = world.ok(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=mine["id"],
        deck_name="Angels (1)", condition="Lightly Played")
    theirs = world.api("POST", "/api/sealed/jumpstart-crack", json={
        "sealed_collection_id": pages["id"], "deck_name": "Angels (1)", "set_code": "j25",
        "condition": "Lightly Played"})
    assert (cracked["theme"], cracked["cards_added"]) == ("Angels", theirs["cards_added"])
    assert _copies_of_batch(world, cracked["batch_id"]) == _copies_of_batch(
        world, theirs["batch_id"])
    assert _entry_status(world, mine["id"]) == _entry_status(world, pages["id"]) == "opened"
    assert "not an owned entry" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=mine["id"],
        deck_name="Angels (1)")


def test_cracking_an_entry_of_several_boosters_opens_one(world):
    entry = world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK, quantity=3)["entry"]
    world.ok("open_sealed", sealed_product_uuid=JUMPSTART_PACK,
             sealed_collection_id=entry["id"], deck_name="Angels (1)")
    assert sorted((e["status"], e["quantity"]) for e in world.ok("list_sealed")["entries"]) == [
        ("opened", 1), ("owned", 2)]


def test_cracking_without_keeping_takes_the_booster_off_the_list(world):
    entry = world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK, quantity=2)["entry"]
    for left in ([("owned", 1)], []):
        cracked = world.api("POST", "/api/sealed/jumpstart-crack", json={
            "sealed_collection_id": entry["id"], "deck_name": "Angels (1)", "set_code": "j25",
            "keep_opened": False})
        assert cracked["cards_added"]
        assert [(e["status"], e["quantity"]) for e in world.ok("list_sealed")["entries"]] == left
    # Undoing the batch lists the booster again.
    world.api("DELETE", f"/api/batches/{cracked['batch_id']}")
    assert [(e["status"], e["quantity"]) for e in world.ok("list_sealed")["entries"]] == [("owned", 1)]


def test_open_sealed_of_a_theme_needs_the_entry_and_a_known_theme(world):
    entry = world.ok("add_sealed", sealed_product_uuid=JUMPSTART_PACK)["entry"]
    assert "sealed_collection_id" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, deck_name="Angels (1)")
    assert "No Jumpstart deck" in world.refused(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, sealed_collection_id=entry["id"],
        deck_name="Nothing")
    assert _entry_status(world, entry["id"]) == "owned"


def test_search_sealed_products_narrows_by_category_before_the_limit(world):
    found = world.ok("search_sealed_products", q="jumpstart", category="booster_pack", limit=1)
    assert [p["uuid"] for p in found["products"]] == [JUMPSTART_PACK]


def test_update_sealed_clears_the_optional_fields_only(world):
    entry = _add_sealed(world, purchase_price=20.0, notes="shelf")
    world.ok("update_sealed", id=entry["id"], purchase_price=None, notes="")
    got = world.ok("get_sealed", id=entry["id"])["entry"]
    assert (got["purchase_price"], got["notes"]) == (None, None)
    for field in ("quantity", "condition"):
        body = world.rpc("tools/call", {"name": "update_sealed",
                                        "arguments": {"id": entry["id"], field: None}})
        assert body["error"]["code"] == INVALID_PARAMS, field
