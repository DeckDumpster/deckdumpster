"""The order tools on /mcp."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from tests import mcp_world
from tests.mcp_world import (  # noqa: F401 (fixtures)
    INVALID_PARAMS,
    _line,
    _oracle,
    _order_line,
    _status,
    provider,
    template,
    world,
)

EXPECTED_TOOLS = {
    "list_orders", "get_order", "create_order", "update_order", "add_order_copies",
    "receive_order", "delete_order",
}


def _order(world, **fields):
    """One order with two lines: one copy of one card, two of another."""
    return world.ok("create_order", lines=[
        _order_line(world.one, price=1.5),
        _order_line(world.two, qty=2, condition="Lightly Played")], **fields)


def _statuses(world, order_id):
    return {c["copy_id"]: c["status"]
            for c in world.ok("get_order", id=order_id)["copies"]}


def test_create_order_adds_ordered_copies_that_the_orders_page_lists(world):
    created = _order(world, order_number="A-1", seller_name="Shop", total=4.0)
    order_id = created["order"]["id"]
    assert (created["order"]["order_number"], created["order"]["total"]) == ("A-1", 4.0)
    assert sorted((c["printing_id"], c["finish"], c["condition"], c["status"],
                   c["purchase_price"]) for c in created["copies"]) == sorted([
        (world.one["printing_id"], "nonfoil", "Near Mint", "ordered", 1.5),
        (world.two["printing_id"], "nonfoil", "Lightly Played", "ordered", None),
        (world.two["printing_id"], "nonfoil", "Lightly Played", "ordered", None)])
    ids = [c["copy_id"] for c in created["copies"]]
    assert mcp_world.query(
        world.db, f"SELECT DISTINCT order_id FROM collection WHERE id IN ({ids[0]},"
                  f"{ids[1]},{ids[2]})") == [(order_id,)]
    assert world.ok("get_order", id=order_id) == created
    (listed,) = world.api("GET", "/api/orders")
    assert (listed["id"], listed["card_count"], listed["ordered_count"]) == (order_id, 3, 3)
    assert world.ok("list_orders") == {"orders": [listed]}
    # The order page's card list says which cards have a back.
    assert all("layout" in c for c in world.api("GET", f"/api/orders/{order_id}/cards"))


@pytest.mark.parametrize("line,message", [
    ({"printing_id": "nope"}, "unknown printing_id"),
    ({"finish": "etched"}, "is not offered"),
])
def test_a_refused_order_line_creates_nothing(world, line, message):
    good = _order_line(world.one)
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    assert message in world.refused("create_order", lines=[good, {**good, **line}])
    assert world.ok("list_orders") == {"orders": []}
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_create_order_refuses_an_order_already_recorded(world):
    order_id = _order(world, order_number="A-1", seller_name="Shop")["order"]["id"]
    message = world.refused(
        "create_order", order_number="A-1", seller_name="Shop",
        lines=[_order_line(world.one)])
    assert f"order {order_id}" in message and "add_order_copies" in message
    assert len(world.ok("list_orders")["orders"]) == 1
    _order(world, order_number="A-1", seller_name="Another shop")  # control


def test_receive_order_with_one_copy_id_receives_only_that_copy(world):
    created = _order(world)
    order_id = created["order"]["id"]
    first, *rest = sorted(c["copy_id"] for c in created["copies"])
    result = world.ok("receive_order", id=order_id, copy_ids=[first])
    assert result["received"] == 1
    assert _statuses(world, order_id) == {first: "owned", **dict.fromkeys(rest, "ordered")}
    assert {c["copy_id"]: c["status"] for c in result["copies"]} == _statuses(world, order_id)


def test_receive_order_without_copy_ids_receives_them_all(world):
    order_id = _order(world)["order"]["id"]
    assert world.ok("receive_order", id=order_id)["received"] == 3
    assert set(_statuses(world, order_id).values()) == {"owned"}
    assert world.ok("receive_order", id=order_id)["received"] == 0


def test_update_order_is_partial_and_get_order_returns_the_new_values(world):
    order_id = _order(world, seller_name="Shop", notes="n")["order"]["id"]
    updated = world.ok("update_order", id=order_id, estimated_delivery="2026-12-20",
                       notes="")
    assert world.ok("get_order", id=order_id) == updated
    order = updated["order"]
    assert (order["estimated_delivery"], order["notes"], order["seller_name"]) == (
        "2026-12-20", None, "Shop")
    assert "unknown key 'status'" in world.refused("update_order", id=order_id, status="x")


def test_add_order_copies_adds_ordered_copies_to_the_order(world):
    order_id = _order(world)["order"]["id"]
    result = world.ok("add_order_copies", id=order_id,
                      lines=[_order_line(world.other, price=2)])
    assert len(result["copies"]) == 4
    assert set(_statuses(world, order_id).values()) == {"ordered"}


def _cube_wanting(world, card, qty=3):
    cube_id = world.ok("create_cube", name="Buying")["cube"]["id"]
    oracle = _oracle(world, card)
    world.ok("set_cube_line", id=cube_id, oracle_id=oracle, qty=qty)
    return cube_id, oracle


def _order_rows(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY 1")
            for t in ("orders", "batches", "collection", "cube_copies")]


def _assert_cube_holds_on_order(world, cube_id, oracle, ids):
    cube = world.ok("get_cube", id=cube_id)["cube"]
    assert sorted(c["copy_id"] for c in cube["copies"]) == sorted(ids)
    line = _line(cube, oracle)
    assert line["counts"]["held_on_order"] == len(ids)
    assert sorted(c["copy_id"] for c in line["held_on_order"]) == sorted(ids)
    assert {_status(world, i) for i in ids} == {"ordered"}


def test_create_order_with_a_cube_has_the_cube_hold_every_copy_it_creates(world):
    cube_id, oracle = _cube_wanting(world, world.two)
    created = world.ok("create_order", cube_id=cube_id,
                       lines=[_order_line(world.two, qty=2)])
    ids = [c["copy_id"] for c in created["copies"]]
    assert len(ids) == 2
    _assert_cube_holds_on_order(world, cube_id, oracle, ids)


def test_add_order_copies_with_a_cube_has_the_cube_hold_only_the_new_copies(world):
    cube_id, oracle = _cube_wanting(world, world.two)
    order = _order(world)
    order_id = order["order"]["id"]
    before = {c["copy_id"] for c in order["copies"]}
    result = world.ok("add_order_copies", id=order_id, cube_id=cube_id,
                      lines=[_order_line(world.two, qty=2)])
    added = [c["copy_id"] for c in result["copies"] if c["copy_id"] not in before]
    assert len(added) == 2
    _assert_cube_holds_on_order(world, cube_id, oracle, added)


@pytest.mark.parametrize("name", ["create_order", "add_order_copies"])
def test_an_order_for_an_unknown_cube_is_refused_and_writes_nothing(world, name):
    extra = {"id": _order(world)["order"]["id"]} if name == "add_order_copies" else {}
    before = _order_rows(world)
    message = world.refused(name, cube_id=999, lines=[_order_line(world.one)], **extra)
    assert "cube 999" in message
    assert _order_rows(world) == before


def test_the_orders_page_add_card_and_add_order_copies_make_the_same_copy(world):
    order_id = _order(world)["order"]["id"]
    printing = world.other["printing_id"]
    web = world.api("POST", f"/api/orders/{order_id}/add-card",
                    json={"printing_id": printing, "purchase_price": 2.0})["id"]
    result = world.ok("add_order_copies", id=order_id,
                      lines=[_order_line(world.other, price=2.0)])
    copies = {c["copy_id"]: c for c in result["copies"] if c["printing_id"] == printing}
    (tool,) = set(copies) - {web}
    assert {**copies[tool], "copy_id": web, "acquired_at": None} == {
        **copies[web], "acquired_at": None}


@pytest.mark.parametrize("url,body,status", [
    ("/api/orders/999/add-card", {"printing_id": "x"}, 404),
    ("/api/orders/{order}/add-card", {"printing_id": "nope"}, 400),
])
def test_add_card_to_an_unknown_order_or_printing_adds_no_copy(world, url, body, status):
    order_id = _order(world)["order"]["id"]
    before = mcp_world.query(world.db, "SELECT COUNT(*) FROM collection")
    r = world.client.post(url.format(order=order_id), json=body,
                          headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == status, r.text
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM collection") == before


def test_delete_order_refuses_while_copies_are_ordered_and_names_how_many(world):
    created = _order(world)
    order_id = created["order"]["id"]
    world.ok("receive_order", id=order_id, copy_ids=[created["copies"][0]["copy_id"]])
    message = world.refused("delete_order", id=order_id)
    assert "2 copies still ordered" in message
    assert len(world.ok("get_order", id=order_id)["copies"]) == 3


def test_delete_order_keeps_the_copies_that_arrived(world):
    created = _order(world)
    order_id = created["order"]["id"]
    ids = sorted(c["copy_id"] for c in created["copies"])
    world.ok("receive_order", id=order_id, copy_ids=ids[:1])
    for copy_id in ids[1:]:
        world.ok("delete_copy", copy_id=copy_id)
    assert world.ok("delete_order", id=order_id) == {"deleted": order_id}
    assert world.ok("list_orders") == {"orders": []}
    assert mcp_world.query(
        world.db, "SELECT status, order_id FROM collection WHERE id = ?",
        (ids[0],)) == [("owned", None)]
    # The order's batch survives it, holding the copy that arrived.
    assert mcp_world.query(world.db, "SELECT order_id, card_count FROM batches") == [(None, 1)]


ORDER_BY_ID = [
    ("get_order", {}), ("update_order", {"notes": "x"}), ("receive_order", {}),
    ("add_order_copies", {"lines": [{"printing_id": "x"}]}), ("delete_order", {}),
]


@pytest.mark.parametrize("name,extra", ORDER_BY_ID)
def test_an_unknown_order_is_refused(world, name, extra):
    assert "order not found" in world.refused(name, id=999, **extra)


@pytest.mark.parametrize("name,extra", ORDER_BY_ID)
def test_another_tenants_order_is_unknown(world, name, extra):
    order_id = _order(world)["order"]["id"]
    before = world.ok("get_order", id=order_id)
    assert world.ok("list_orders", who="bobby") == {"orders": []}
    assert "order not found" in world.refused(name, who="bobby", id=order_id, **extra)
    assert world.ok("get_order", id=order_id) == before  # control


@pytest.mark.parametrize("name,arguments", [
    ("create_order", {}),
    ("create_order", {"lines": []}),
    ("create_order", {"lines": [{"qty": 1}]}),
    ("add_order_copies", {"id": 1, "lines": [{"printing_id": "x", "qty": 0}]}),
    ("receive_order", {"id": 1, "copy_ids": []}),
    ("update_order", {"id": 1, "shipping_status": "Shipped With Tracking: AC092646"}),
])
def test_bad_order_arguments_are_a_json_rpc_error(world, name, arguments):
    body = world.rpc("tools/call", {"name": name, "arguments": arguments})
    assert body["error"]["code"] == INVALID_PARAMS, body


def _order_batches(world, order_id):
    """Each batch of an order: its stored count, and the copies actually filed under it."""
    return mcp_world.query(
        world.db, "SELECT b.card_count, (SELECT COUNT(*) FROM collection c WHERE "
                  "c.batch_id = b.id) FROM batches b WHERE b.order_id = ? "
                  "AND b.batch_type = 'order'", (order_id,))


def test_a_tool_made_order_files_its_copies_in_the_orders_batch(world):
    order_id = _order(world, order_number="A-1", seller_name="Shop")["order"]["id"]
    assert _order_batches(world, order_id) == [(3, 3)]
    world.ok("add_order_copies", id=order_id, lines=[_order_line(world.other)])
    assert _order_batches(world, order_id) == [(4, 4)]
    assert "Order A-1 (Shop)" in [b["name"] for b in world.api("GET", "/api/batches?type=order")]


def test_the_orders_page_edit_is_partial_and_an_unknown_order_is_404(world):
    order_id = _order(world, seller_name="Shop")["order"]["id"]
    before = world.ok("get_order", id=order_id)["order"]
    world.api("PUT", f"/api/orders/{order_id}", json={"notes": "late"})
    assert world.ok("get_order", id=order_id)["order"] == {**before, "notes": "late"}
    r = world.client.put("/api/orders/999", json={"notes": "x"},
                         headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert r.status_code == 404, r.text


def _web(world, method, url, who="alice", **kwargs):
    return world.client.request(
        method, url, headers={"Authorization": f"Bearer {world.tokens[who]}"}, **kwargs)


def test_the_orders_page_delete_is_refused_while_copies_are_on_their_way(world):
    created = _order(world)
    order_id = created["order"]["id"]
    world.ok("receive_order", id=order_id, copy_ids=[created["copies"][0]["copy_id"]])
    before = world.ok("get_order", id=order_id)
    r = _web(world, "DELETE", f"/api/orders/{order_id}")
    assert r.status_code == 409, r.text
    assert "2 copies still ordered" in r.json()["error"]
    assert world.ok("get_order", id=order_id) == before


def test_the_orders_page_delete_keeps_the_copies_that_arrived(world):
    created = _order(world)
    order_id = created["order"]["id"]
    world.ok("receive_order", id=order_id)
    assert world.api("DELETE", f"/api/orders/{order_id}") == {"deleted": order_id}
    assert world.ok("list_orders") == {"orders": []}
    ids = ",".join(str(c["copy_id"]) for c in created["copies"])
    assert mcp_world.query(
        world.db, f"SELECT status, order_id FROM collection WHERE id IN ({ids})"
    ) == [("owned", None)] * 3


def test_the_orders_page_delete_of_an_unknown_or_anothers_order_is_404(world):
    order_id = _order(world)["order"]["id"]
    world.ok("receive_order", id=order_id)
    assert _web(world, "DELETE", "/api/orders/999").status_code == 404
    assert _web(world, "DELETE", f"/api/orders/{order_id}", who="bobby").status_code == 404
    assert world.ok("get_order", id=order_id)["order"]["id"] == order_id


def test_the_orders_page_add_card_makes_a_foil_only_printing_foil(world):
    order_id = _order(world)["order"]["id"]
    ((printing,),) = mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE finishes = '[\"foil\"]' LIMIT 1")
    copy_id = world.api("POST", f"/api/orders/{order_id}/add-card",
                        json={"printing_id": printing})["id"]
    assert mcp_world.query(
        world.db, "SELECT finish FROM collection WHERE id = ?", (copy_id,)) == [("foil",)]


def test_the_orders_page_cards_carry_what_a_card_list_shows(world):
    order_id = _order(world)["order"]["id"]
    cards = world.api("GET", f"/api/orders/{order_id}/cards")
    detail = world.ok("get_card", printing_id=cards[0]["printing_id"])
    for key in ("type_line", "mana_cost", "cmc", "tcg_price", "ck_price", "ck_url"):
        assert key in cards[0], key
    assert cards[0]["type_line"] == detail["type_line"]
    assert cards[0]["tcg_price"] == (
        None if detail["tcg_price"] is None else float(detail["tcg_price"]))


def test_list_orders_filters_all_apply_and_match_the_api(world):
    old = _order(world, order_number="A", source="tcgplayer", order_date="2026-12-01")
    new = _order(world, order_number="B", source="tcgplayer", order_date="2026-12-10")
    other = _order(world, order_number="C", source="cardkingdom", order_date="2026-12-12")
    world.ok("receive_order", id=new["order"]["id"])

    def numbers(**filters):
        return sorted(o["order_number"] for o in world.ok("list_orders", **filters)["orders"])

    assert numbers() == ["A", "B", "C"]
    assert numbers(source="tcgplayer") == ["A", "B"]
    assert numbers(order_numbers=["A", "C"]) == ["A", "C"]
    assert numbers(pending=True) == ["A", "C"]
    assert numbers(since="2026-12-10") == ["B", "C"]
    assert numbers(source="tcgplayer", since="2026-12-10", pending=True) == []
    assert numbers(source="cardkingdom", since="2026-12-10", pending=True) == ["C"]
    api = world.api("GET", "/api/orders?source=tcgplayer&order_numbers=A,B&since=2026-12-02")
    assert [o["order_number"] for o in api] == ["B"]
    assert old and other


def test_update_order_records_shipping_with_tracking_in_their_own_fields(world):
    order_id = _order(world, source="tcgplayer")["order"]["id"]
    order = world.ok("update_order", id=order_id, shipping_status="shipped",
                     tracking_number="AC092646",
                     tracking_url="https://tcgp.shipment.co/track/AC092646")["order"]
    assert (order["shipping_status"], order["tracking_number"], order["tracking_url"]) == (
        "shipped", "AC092646", "https://tcgp.shipment.co/track/AC092646")
    assert world.ok("get_order", id=order_id)["order"] == order


def test_update_order_refuses_a_delivery_that_is_not_an_iso_date(world):
    order_id = _order(world)["order"]["id"]
    assert "ISO date" in world.refused(
        "update_order", id=order_id, estimated_delivery="December 24, 2026")
