"""The import and batch tools on /mcp (sp-1scwns), through the same door as the rest."""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import pytest

from tests import mcp_world
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)

EXPECTED_TOOLS = {
    "import_list", "import_order", "import_ids", "list_batches", "get_batch", "update_batch",
    "assign_batch_to_deck", "delete_batch",
}

#: A Moxfield export: two cards of the catalogue and one that is not in it.
CSV = """Count,Name,Edition,Collector Number,Foil,Condition,Purchase Price
1,Counterspell,TMP,57,,Lightly Played,$1.25
2,Llanowar Elves,FDN,227,foil,Near Mint,
1,No Such Card,FDN,9999,,Near Mint,
"""
#: tests/test_order_parser.py::TestCkTextParsing::test_with_set's text.
ORDER_TEXT = "2x Counterspell [Foundations] - Lightly Played"


def _printing(world, set_code, number):
    return mcp_world.query(
        world.db, "SELECT printing_id FROM printings WHERE set_code = ? AND "
                  "collector_number = ?", (set_code, number))[0][0]


def _last_copy(world):
    return mcp_world.query(world.db, "SELECT COALESCE(MAX(id), 0) FROM collection")[0][0]


def _added_since(world, copy_id):
    return sorted(mcp_world.query(
        world.db, "SELECT printing_id, finish, condition, purchase_price, source, status "
                  "FROM collection WHERE id > ?", (copy_id,)), key=repr)


def _imported(world, **arguments):
    """The batch a committed CSV import made."""
    return world.ok("import_list", text=CSV, commit=True, **arguments)["committed"]["batch_id"]


def _batch_copy_ids(batch):
    return sorted(c["copy_id"] for c in batch["cards"])


def test_import_list_previews_each_line_and_adds_nothing(world):
    before = world.snapshot(), _last_copy(world)
    preview = world.ok("import_list", text=CSV)
    assert preview["format"] == "moxfield"
    assert [(line["index"], line["resolved"], line["printing_id"], line["quantity"])
            for line in preview["lines"]] == [
        (0, True, _printing(world, "tmp", "57"), 1),
        (1, True, _printing(world, "fdn", "227"), 2),
        (2, False, None, 1)]
    assert "No Such Card" in preview["lines"][2]["error"]
    assert "committed" not in preview
    assert (world.snapshot(), _last_copy(world)) == before
    assert world.ok("list_batches") == {"batches": []}


def test_import_list_commit_adds_what_the_csv_page_adds_as_one_batch(world):
    start = _last_copy(world)
    parsed = world.api("POST", "/api/import/parse", json={"text": CSV, "format": "auto"})
    resolved = world.api("POST", "/api/import/resolve",
                         json={"format": parsed["format"], "rows": parsed["rows"]})
    world.api("POST", "/api/import/commit", json={
        "format": parsed["format"],
        "cards": [c for c in resolved["resolved"] if c["resolved"]]})
    by_the_page = _added_since(world, start)

    start = _last_copy(world)
    done = world.ok("import_list", text=CSV, commit=True, batch_name="Box one")
    assert done["committed"]["cards_added"] == 3
    assert _added_since(world, start) == by_the_page and len(by_the_page) == 3
    [batch] = world.ok("list_batches")["batches"]
    assert (batch["id"], batch["name"], batch["batch_type"], batch["card_count"]) == (
        done["committed"]["batch_id"], "Box one", "csv_import", 3)
    assert world.ok("list_batches", type="manual_id") == {"batches": []}
    shown = world.ok("get_batch", id=batch["id"])
    assert len(shown["cards"]) == 3
    assert {(c["name"], c["status"], c["deck_id"], c["binder_id"]) for c in shown["cards"]} == {
        ("Counterspell", "owned", None, None), ("Llanowar Elves", "owned", None, None)}


def test_get_batch_and_the_batch_page_give_each_card_as_the_card_lists_do(world):
    batch = _imported(world)
    shown = world.ok("get_batch", id=batch)
    paged = world.api("GET", f"/api/batches/{batch}/cards")
    assert shown["photos"] == paged["photos"] == []
    by_copy = {c["id"]: c for c in paged["cards"]}
    for card in shown["cards"]:
        other = by_copy[card["copy_id"]]
        for key in ("type_line", "mana_cost", "image_uri", "ck_url"):
            assert card[key] == other[key]
        for key in ("ck_price", "tcg_price"):
            assert other[key] == (None if card[key] is None else str(card[key]))
    ((price,),) = mcp_world.query(
        world.db, "SELECT price FROM latest_prices WHERE set_code = 'tmp' AND "
                  "collector_number = '57' AND source = 'tcgplayer' AND price_type = 'normal'")
    spell = next(c for c in shown["cards"] if c["name"] == "Counterspell")
    assert (spell["type_line"], spell["mana_cost"], spell["tcg_price"]) == (
        "Instant", "{U}{U}", price)
    assert spell["image_uri"]


def test_import_list_takes_corrections_before_committing(world):
    other = world.other["printing_id"]
    corrections = [{"index": 0, "printing_id": None}, {"index": 2, "printing_id": other}]
    preview = world.ok("import_list", text=CSV, corrections=corrections)
    assert [(line["resolved"], line["printing_id"]) for line in preview["lines"]] == [
        (False, None), (True, _printing(world, "fdn", "227")), (True, other)]
    assert preview["lines"][2]["name"] == world.other["name"]
    start = _last_copy(world)
    done = world.ok("import_list", text=CSV, commit=True, corrections=corrections)
    assert done["committed"]["cards_added"] == 3
    assert sorted(row[0] for row in _added_since(world, start)) == sorted(
        [_printing(world, "fdn", "227")] * 2 + [other])


@pytest.mark.parametrize("arguments,message", [
    ({"text": "   "}, "No CSV text provided"),
    ({"text": "just some words"}, "auto-detect"),
    ({"text": CSV, "corrections": [{"index": 7, "printing_id": None}]}, "no line 7"),
    ({"text": CSV, "corrections": [{"index": 0, "printing_id": "nope"}]},
     "unknown printing_id"),
    ({"text": CSV, "commit": True, "deck_id": 999}, "deck not found"),
    ({"text": CSV, "commit": True, "binder_id": 999}, "binder not found"),
    ({"text": CSV, "commit": True, "deck_id": 1, "binder_id": 1}, "not both"),
    ({"text": "Count,Name,Edition,Collector Number\n1,No Such Card,FDN,9999\n",
      "commit": True}, "no line resolved"),
])
def test_a_refused_import_adds_nothing(world, arguments, message):
    before = _last_copy(world)
    assert message in world.refused("import_list", **arguments)
    assert _last_copy(world) == before
    assert world.ok("list_batches") == {"batches": []}


def test_import_list_commits_onto_a_deck(world):
    deck = world.built_deck()
    batch = _imported(world, deck_id=deck)
    assert {c["deck_id"] for c in world.ok("get_batch", id=batch)["cards"]} == {deck}


def test_import_order_previews_then_commits_one_order_of_ordered_copies(world):
    preview = world.ok("import_order", text=ORDER_TEXT)
    [order] = preview["orders"]
    [line] = order["items"]
    assert (order["order"], order["import_state"], line["index"], line["quantity"]) == (
        0, "new", 0, 2)
    assert line["printing_id"] == _printing(world, "tmp", "57")
    assert "No printing of Counterspell" in line["error"]
    assert world.ok("list_orders") == {"orders": []}

    done = world.ok("import_order", text=ORDER_TEXT, commit=True)
    assert (done["committed"]["orders_created"], done["committed"]["cards_added"]) == (1, 2)
    [stored] = world.ok("list_orders")["orders"]
    assert done["committed"]["order_ids"] == [stored["id"]]
    copies = world.ok("get_order", id=stored["id"])["copies"]
    assert [(c["printing_id"], c["status"], c["condition"]) for c in copies] == [
        (line["printing_id"], "ordered", "Lightly Played")] * 2
    [batch] = world.ok("list_batches", type="order")["batches"]
    assert (batch["order_id"], batch["card_count"]) == (stored["id"], 2)


def test_import_order_corrects_a_line_and_leaves_an_order_out(world):
    other = world.other["printing_id"]
    preview = world.ok("import_order", text=ORDER_TEXT,
                       corrections=[{"order": 0, "index": 0, "printing_id": other}])
    [line] = preview["orders"][0]["items"]
    assert (line["printing_id"], line["card_name"], line["error"]) == (
        other, world.other["name"], None)
    assert "nothing to commit" in world.refused(
        "import_order", text=ORDER_TEXT, commit=True,
        corrections=[{"order": 0, "index": 0, "printing_id": None}])
    assert world.ok("list_orders") == {"orders": []}
    done = world.ok("import_order", text=ORDER_TEXT, commit=True, status="owned",
                    corrections=[{"order": 0, "index": 0, "printing_id": other}])
    [order_id] = done["committed"]["order_ids"]
    assert [(c["printing_id"], c["status"])
            for c in world.ok("get_order", id=order_id)["copies"]] == [(other, "owned")] * 2
    assert "nothing to commit" in world.refused(
        "import_order", text=ORDER_TEXT, commit=True, skip_orders=[0])
    assert "no order 3" in world.refused("import_order", text=ORDER_TEXT, skip_orders=[3])


def test_import_order_refuses_text_with_no_order_in_it(world):
    assert "no order" in world.refused("import_order", text="hello there")


def test_import_ids_adds_the_two_printings_typed(world):
    lines = [{"set_code": "tmp", "collector_number": "57"},
             {"set_code": "FDN", "collector_number": "0227", "foil": True}]
    preview = world.ok("import_ids", lines=lines)
    expected = [_printing(world, "tmp", "57"), _printing(world, "fdn", "227")]
    assert [(line["index"], line["printing_id"], line["resolved"])
            for line in preview["lines"]] == [(0, expected[0], True), (1, expected[1], True)]
    assert world.ok("list_batches") == {"batches": []}

    start = _last_copy(world)
    done = world.ok("import_ids", lines=lines, commit=True, condition="Damaged")
    assert (done["committed"]["added"], done["committed"]["failed"]) == (2, 0)
    assert _added_since(world, start) == sorted([
        (expected[0], "nonfoil", "Damaged", None, "manual_id", "owned"),
        (expected[1], "foil", "Damaged", None, "manual_id", "owned")], key=repr)
    batch = world.ok("get_batch", id=done["committed"]["batch_id"])["batch"]
    assert (batch["batch_type"], batch["card_count"]) == ("manual_id", 2)


def test_import_ids_shows_a_line_that_names_no_card_and_takes_its_correction(world):
    lines = [{"set_code": "zzz", "collector_number": "1"},
             {"set_code": "tmp", "collector_number": "57", "rarity": "c"}]
    preview = world.ok("import_ids", lines=lines)
    assert [line["resolved"] for line in preview["lines"]] == [False, True]
    assert "Unknown set code" in preview["lines"][0]["error"]
    done = world.ok("import_ids", lines=lines, commit=True,
                    corrections=[{"index": 0, "printing_id": world.other["printing_id"]}])
    assert done["committed"]["added"] == 2


def test_update_batch_changes_only_the_keys_given(world):
    batch = _imported(world, batch_name="Box one", product_type="bundle")
    shown = world.ok("update_batch", id=batch, name="Box two", notes="from a friend")["batch"]
    assert (shown["name"], shown["product_type"], shown["notes"]) == (
        "Box two", "bundle", "from a friend")
    assert world.ok("update_batch", id=batch, notes=None)["batch"]["name"] == "Box two"
    by_the_page = world.api("POST", f"/api/batches/{batch}/update", json={"set_code": "fdn"})
    assert by_the_page == {"ok": True, "updated": True}
    shown = world.ok("get_batch", id=batch)["batch"]
    assert (shown["name"], shown["product_type"], shown["set_code"], shown["notes"]) == (
        "Box two", "bundle", "fdn", None)
    assert "name is required" in world.refused("update_batch", id=batch, name=None)
    assert "unknown key" in world.refused("update_batch", id=batch, batch_type="corner")


def test_assign_and_delete_batch_behave_as_the_batch_endpoints_do(world):
    batch = _imported(world)
    copies = _batch_copy_ids(world.ok("get_batch", id=batch))
    deck = world.built_deck()
    done = world.ok("assign_batch_to_deck", id=batch, deck_id=deck, zone="sideboard")
    assert (done["assigned"], done["batch"]["deck_id"], done["batch"]["deck_zone"]) == (
        3, deck, "sideboard")
    assert {c["deck_id"] for c in done["cards"]} == {deck}
    assert "already assigned" in world.refused("assign_batch_to_deck", id=batch, deck_id=deck)
    assert "deck not found" in world.refused("assign_batch_to_deck", id=batch, deck_id=999)

    refusal = world.refused("delete_batch", id=batch)
    r = world.client.delete(f"/api/batches/{batch}",
                            headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert (r.status_code, r.json()["error"]) == (409, refusal)

    world.ok("release_deck", id=deck)
    assert world.ok("delete_batch", id=batch) == {"deleted": batch, "deleted_cards": 3}
    assert world.ok("list_batches") == {"batches": []}
    assert mcp_world.query(
        world.db, f"SELECT COUNT(*) FROM collection WHERE id IN ({','.join('?' * 3)})",
        copies) == [(0,)]


def test_the_batch_page_reverses_an_import_batch_too(world):
    batch = _imported(world)
    assert world.api("DELETE", f"/api/batches/{batch}") == {
        "deleted_cards": 3, "batch_id": batch}


@pytest.mark.parametrize("name,extra", [
    ("get_batch", {}), ("update_batch", {"name": "x"}), ("delete_batch", {}),
    ("assign_batch_to_deck", {"deck_id": 1}),
])
def test_another_tenants_batch_is_unknown(world, name, extra):
    batch = _imported(world)
    assert world.ok("list_batches", who="bobby") == {"batches": []}
    assert "Batch not found" in world.refused(name, who="bobby", id=batch, **extra)
    assert len(world.ok("get_batch", id=batch)["cards"]) == 3  # control


BUNDLE = "ec99d990-704c-5ad3-ae7f-f1dbc5fd5ceb"  # Bloomburrow Bundle: cards and sub-products
JUMPSTART_PACK = "4498a9bc-294c-5036-91e5-031880296db8"  # Foundations Jumpstart Booster Pack


def _added_by_hand(world, batch_type):
    """A batch made the way an add that names one makes it."""
    return world.api("POST", "/api/collection", json={
        "printing_id": world.one["printing_id"], "finish": "nonfoil", "qty": 2,
        "batch": {"batch_uuid": f"uuid-{batch_type}", "batch_type": batch_type}})["batch_id"]


def _deck_acquired(world):
    deck = world.deck()
    world.plan(deck, world.one, 2)
    return world.api("POST", f"/api/decks/{deck}/acquire", json={})["batch_id"]


def _sealed_entry(world, product):
    return world.ok("add_sealed", sealed_product_uuid=product)["entry"]["id"]


def _order_batch(world):
    world.ok("import_order", text=ORDER_TEXT, commit=True)
    [batch] = world.ok("list_batches", type="order")["batches"]
    return batch["id"]


KINDS = {
    "csv_import": _imported,
    "manual_id": lambda world: world.ok(
        "import_ids", commit=True,
        lines=[{"set_code": "tmp", "collector_number": "57"}])["committed"]["batch_id"],
    "deck_acquire": _deck_acquired,
    "jumpstart_crack": lambda world: world.ok(
        "open_sealed", sealed_product_uuid=JUMPSTART_PACK, deck_name="Angels (1)",
        sealed_collection_id=_sealed_entry(world, JUMPSTART_PACK))["batch_id"],
    "corner": lambda world: _added_by_hand(world, "corner"),
    "ocr": lambda world: _added_by_hand(world, "ocr"),
    "binder_click": lambda world: _added_by_hand(world, "binder_click"),
    "sealed_open": lambda world: world.ok("open_sealed", sealed_product_uuid=BUNDLE)["batch_id"],
    "order": _order_batch,
}


def _undo(world, door, batch_id):
    """(refusal or None) from delete_batch or from DELETE /api/batches/:id."""
    if door == "tool":
        reply = world.call("delete_batch", id=batch_id)
        return reply["content"][0]["text"] if reply.get("isError") else None
    r = world.client.delete(f"/api/batches/{batch_id}",
                            headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    return None if r.status_code == 200 else r.json()["error"]


def _everything_undo_touches(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {t} ORDER BY id")
            for t in ("collection", "batches", "orders", "sealed_collection")]


@pytest.mark.parametrize("door", ["tool", "route"])
@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_of_batch_is_undone(world, kind, door):
    before = _last_copy(world)
    batch_id = KINDS[kind](world)
    assert world.ok("get_batch", id=batch_id)["batch"]["batch_type"] == kind
    assert _added_since(world, before)

    assert _undo(world, door, batch_id) is None

    assert _added_since(world, before) == []
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM batches") == [(0,)]
    assert mcp_world.query(world.db, "SELECT COUNT(*) FROM orders") == [(0,)]
    # What was opened is owned again, and the packs it gave are gone.
    assert [(e["status"], e["sealed_product_uuid"]) for e in
            world.ok("list_sealed")["entries"]] == {
        "jumpstart_crack": [("owned", JUMPSTART_PACK)]}.get(kind, [])


def test_undoing_an_opened_product_leaves_it_owned_and_takes_back_its_packs(world):
    entry = _sealed_entry(world, BUNDLE)
    opened = world.ok("open_sealed", sealed_product_uuid=BUNDLE, sealed_collection_id=entry)
    assert opened["sealed_added"] > 0
    world.ok("delete_batch", id=opened["batch_id"])
    assert [(e["id"], e["status"]) for e in world.ok("list_sealed")["entries"]] == [
        (entry, "owned")]


@pytest.mark.parametrize("product, args", [
    (BUNDLE, {"quantity": 2}),
    (JUMPSTART_PACK, {"deck_name": "Angels (1)"}),
])
def test_undoing_units_opened_from_a_stack_leaves_the_whole_stack_owned(world, product, args):
    entry = world.ok("add_sealed", sealed_product_uuid=product, quantity=3)["entry"]["id"]
    opened = world.api("POST", "/api/sealed/open", json={
        "sealed_product_uuid": product, "sealed_collection_id": entry, **args}) \
        if "quantity" in args else world.ok(
            "open_sealed", sealed_product_uuid=product, sealed_collection_id=entry, **args)
    world.ok("delete_batch", id=opened["batch_id"])
    entries = world.ok("list_sealed")["entries"]
    assert {(e["status"], e["sealed_product_uuid"]) for e in entries} == {("owned", product)}
    assert sum(e["quantity"] for e in entries) == 3


def test_an_opened_product_is_not_undone_once_one_of_its_packs_has_been_disposed_of(world):
    batch_id = world.ok("open_sealed", sealed_product_uuid=BUNDLE)["batch_id"]
    pack = world.ok("list_sealed")["entries"][0]["id"]
    world.ok("dispose_sealed", ids=[pack], status="opened")
    before = _everything_undo_touches(world)
    assert "opened or disposed of" in world.refused("delete_batch", id=batch_id)
    assert _everything_undo_touches(world) == before


def test_an_order_is_undone_with_copies_received_but_not_with_one_moved(world):
    batch_id = _order_batch(world)
    copies = _batch_copy_ids(world.ok("get_batch", id=batch_id))
    world.api("POST", f"/api/collection/{copies[0]}/receive")
    binder = world.api("POST", "/api/binders", json={"name": "Kept"})["id"]
    world.api("POST", f"/api/binders/{binder}/cards", json={"collection_ids": copies[:1]})
    before = _everything_undo_touches(world)
    assert "have moved" in world.refused("delete_batch", id=batch_id)
    assert _everything_undo_touches(world) == before

    world.api("DELETE", f"/api/binders/{binder}/cards", json={"collection_ids": copies[:1]})
    assert world.ok("delete_batch", id=batch_id)["deleted_cards"] == 2
    assert world.ok("list_orders") == {"orders": []}


def test_an_order_batch_left_with_no_cards_is_deleted_with_its_order(world):
    batch_id = _order_batch(world)
    for copy_id in _batch_copy_ids(world.ok("get_batch", id=batch_id)):
        world.ok("delete_copy", copy_id=copy_id)
    assert world.ok("delete_batch", id=batch_id) == {"deleted": batch_id, "deleted_cards": 0}
    assert world.ok("list_orders") == {"orders": []}


IMPORTS = [
    ("import_list", {"text": CSV}),
    ("import_order", {"text": ORDER_TEXT}),
    ("import_ids", {"lines": [{"set_code": "tmp", "collector_number": "57"}]}),
]
ROUTES = ["/api/import/commit", "/api/order/commit", "/api/ingest-ids/commit"]


def _new_box(world, name="Shoebox"):
    return world.api("POST", "/api/boxes", json={"name": name})["id"]


def _route_body(world, route):
    """What the route's page posts to commit one import."""
    if route == "/api/import/commit":
        parsed = world.api("POST", "/api/import/parse", json={"text": CSV, "format": "auto"})
        resolved = world.api("POST", "/api/import/resolve",
                             json={"format": parsed["format"], "rows": parsed["rows"]})
        return {"format": parsed["format"], "batch_name": "By route",
                "cards": [c for c in resolved["resolved"] if c["resolved"]]}
    if route == "/api/order/commit":
        parsed = world.api("POST", "/api/order/parse",
                           json={"text": ORDER_TEXT, "format": "auto"})
        return {"orders": world.api("POST", "/api/order/resolve", json={"orders": parsed})}
    found = world.api("POST", "/api/ingest-ids/resolve",
                      json={"entries": [{"set_code": "tmp", "collector_number": "57"}]})
    return {"cards": found["resolved"], "batch_name": "By route"}


def _deck_places_since(world, copy_id):
    return mcp_world.query(
        world.db, "SELECT dc.deck_id, dc.zone FROM collection c LEFT JOIN deck_cards dc "
                  "ON dc.collection_id = c.id WHERE c.id > ?", (copy_id,))


def _everything(world):
    return [mcp_world.query(world.db, f"SELECT * FROM {table} ORDER BY id")
            for table in ("collection", "batches", "orders", "movement_log")]


@pytest.mark.parametrize("tool,arguments", IMPORTS)
@pytest.mark.parametrize("target", ["deck_id", "binder_id", "box_id"])
def test_every_import_puts_its_new_copies_on_the_deck_or_binder_named(
        world, tool, arguments, target):
    holder = (world.built_deck() if target == "deck_id"
              else _new_box(world) if target == "box_id"
              else world.api("POST", "/api/binders", json={"name": "Box"})["id"])
    start = _last_copy(world)
    world.ok(tool, commit=True, **arguments, **{target: holder})
    sql = {"deck_id": "SELECT (SELECT deck_id FROM deck_cards WHERE collection_id = c.id) "
                      "FROM collection c WHERE c.id > ?",
           "binder_id": "SELECT binder_id FROM collection WHERE id > ?",
           "box_id": "SELECT box_id FROM collection WHERE id > ?"}[target]
    held = mcp_world.query(world.db, sql, (start,))
    assert held and set(held) == {(holder,)}


@pytest.mark.parametrize("route", ROUTES)
def test_every_commit_route_puts_its_new_copies_in_the_box_named(world, route):
    box = _new_box(world)
    body = _route_body(world, route)
    start = _last_copy(world)
    world.api("POST", route, json={**body, "assign_target": f"box:{box}"})
    copies = mcp_world.query(
        world.db, "SELECT id, box_id FROM collection WHERE id > ? ORDER BY id", (start,))
    assert copies and {box_id for _, box_id in copies} == {box}
    ids = [copy_id for copy_id, _ in copies]
    assert sorted(c["id"] for c in world.api("GET", f"/api/boxes/{box}/cards")) == ids
    # The history a copy put in a box from the box's own page has.
    assert mcp_world.query(
        world.db, "SELECT collection_id, to_box_id FROM movement_log WHERE collection_id > ? "
                  "ORDER BY collection_id", (start,)) == [(copy_id, box) for copy_id in ids]


@pytest.mark.parametrize("tool,arguments", IMPORTS)
def test_every_import_tool_puts_its_new_copies_in_the_deck_zone_named(world, tool, arguments):
    deck = world.built_deck()
    start = _last_copy(world)
    world.ok(tool, commit=True, deck_id=deck, deck_zone="sideboard", **arguments)
    held = _deck_places_since(world, start)
    assert held and set(held) == {(deck, "sideboard")}


@pytest.mark.parametrize("route", ROUTES)
def test_every_commit_route_puts_its_new_copies_in_the_deck_zone_named(world, route):
    deck = world.built_deck()
    body = _route_body(world, route)
    start = _last_copy(world)
    world.api("POST", route,
              json={**body, "assign_target": f"deck:{deck}", "assign_zone": "sideboard"})
    held = _deck_places_since(world, start)
    assert held and set(held) == {(deck, "sideboard")}


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("fields,status,message", [
    ({"assign_target": "box:999"}, 404, "box not found"),
    ({"assign_target": "binder:999"}, 404, "binder not found"),
    ({"assign_target": "deck:999"}, 404, "deck not found"),
    ({"assign_target": "shelf:1"}, 400, "unknown assign_target"),
    ({"assign_target": "box:"}, 400, "unknown assign_target"),
    ({"assign_target": "deck:DECK", "assign_zone": "maybeboard"}, 400, "zone must be"),
    ({"assign_target": "box:BOX", "assign_zone": "sideboard"}, 400, "zone needs a deck"),
    ({"assign_zone": "sideboard"}, 400, "zone needs a deck"),
])
def test_a_commit_route_refuses_a_destination_it_does_not_understand(
        world, route, fields, status, message):
    ids = {"DECK": world.built_deck(), "BOX": _new_box(world)}
    fields = {k: v.replace("DECK", str(ids["DECK"])).replace("BOX", str(ids["BOX"]))
              for k, v in fields.items()}
    body = _route_body(world, route)
    before = _everything(world)
    r = world.client.post(route, json={**body, **fields},
                          headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    assert (r.status_code, message in r.json().get("error", "")) == (status, True), r.text
    assert _everything(world) == before


@pytest.mark.parametrize("tool,arguments", IMPORTS)
@pytest.mark.parametrize("destination,message", [
    ({"box_id": 999}, "box not found"),
    ({"box_id": 1, "deck_id": 1}, "not both"),
    ({"box_id": 1, "binder_id": 1}, "not both"),
    ({"deck_zone": "sideboard"}, "zone needs a deck"),
])
def test_an_import_tool_refuses_a_destination_and_adds_nothing(
        world, tool, arguments, destination, message):
    before = _everything(world)
    assert message in world.refused(tool, commit=True, **arguments, **destination)
    assert _everything(world) == before


def test_delete_batch_takes_back_the_copies_typed_by_set_and_number(world):
    start = _last_copy(world)
    batch = world.ok("import_ids", commit=True,
                     lines=[{"set_code": "tmp", "collector_number": "57"}])
    batch_id = batch["committed"]["batch_id"]
    assert world.ok("delete_batch", id=batch_id) == {"deleted": batch_id, "deleted_cards": 1}
    assert _added_since(world, start) == []


def _ck_invoice(quantity):
    """A Card Kingdom invoice page, which carries an order number."""
    return ('<h1>My Account / Order #161969019</h1><table class="orderContents"><tr>'
            f"<td>Counterspell</td><td>NM</td><td>{quantity}</td><td>$1.00</td></tr></table>")


def test_import_order_names_a_stored_order_only_when_it_gains_copies(world):
    first = world.ok("import_order", text=_ck_invoice(1), commit=True)["committed"]
    [order_id] = first["order_ids"]

    more = world.ok("import_order", text=_ck_invoice(3), commit=True)["committed"]
    assert (more["orders_created"], more["orders_updated"], more["cards_added"],
            more["order_ids"]) == (0, 1, 2, [order_id])

    same = world.ok("import_order", text=_ck_invoice(3), commit=True)["committed"]
    assert (same["orders_skipped"], same["cards_added"], same["order_ids"]) == (1, 0, [])
    assert len(world.ok("get_order", id=order_id)["copies"]) == 3


def _structured(world, number="ST-1", **extra):
    return {"order_number": number, "source": "tcgplayer", "seller_name": "Shop",
            "order_date": "2026-12-20", "shipping_status": "shipped",
            "items": [{"name": "Counterspell", "set": "Foundations",
                       "condition": "Lightly Played", "finish": "Normal", "price": 1.5,
                       "qty": 2}], **extra}


def test_a_commit_naming_the_dry_run_stores_the_orders_without_sending_them_again(world):
    preview = world.ok("import_order", orders=[_structured(world)])
    [line] = preview["orders"][0]["items"]
    assert line["printing_id"] == _printing(world, "tmp", "57")
    assert world.ok("list_orders") == {"orders": []}
    done = world.ok("import_order", preview_id=preview["preview_id"], commit=True)
    [stored] = world.ok("list_orders")["orders"]
    assert done["committed"]["order_ids"] == [stored["id"]]
    assert (stored["shipping_status"], stored["order_date"]) == ("shipped", "2026-12-20")
    assert len(world.ok("get_order", id=stored["id"])["copies"]) == 2


def test_an_order_as_data_dry_runs_as_the_same_order_as_text(world):
    text = world.ok("import_order", text=ORDER_TEXT)["orders"][0]["items"]
    data = world.ok("import_order", orders=[_structured(world)])["orders"][0]["items"]
    keys = ("printing_id", "condition", "quantity", "resolved", "error")
    assert [{k: i[k] for k in keys} for i in data] == [{k: i[k] for k in keys} for i in text]


def test_a_commit_naming_an_unknown_dry_run_is_refused_and_stores_nothing(world):
    assert "unknown or expired" in world.refused(
        "import_order", preview_id="nope", commit=True)
    assert world.ok("list_orders") == {"orders": []}


def test_a_commit_from_a_dry_run_takes_corrections_and_skip_orders(world):
    other = world.other["printing_id"]
    preview_id = world.ok("import_order", orders=[_structured(world)])["preview_id"]
    assert "nothing to commit" in world.refused(
        "import_order", preview_id=preview_id, commit=True, skip_orders=[0])
    done = world.ok("import_order", preview_id=preview_id, commit=True,
                    corrections=[{"order": 0, "index": 0, "printing_id": other}])
    [order_id] = done["committed"]["order_ids"]
    assert {c["printing_id"] for c in world.ok("get_order", id=order_id)["copies"]} == {other}


def test_import_order_with_a_cube_holds_the_new_copies_and_an_unknown_cube_stores_nothing(world):
    assert "not found" in world.refused(
        "import_order", text=ORDER_TEXT, commit=True, cube_id=999)
    assert world.ok("list_orders") == {"orders": []}
    cube_id = world.ok("create_cube", name="Buying")["cube"]["id"]
    done = world.ok("import_order", text=ORDER_TEXT, commit=True, cube_id=cube_id)
    [order_id] = done["committed"]["order_ids"]
    ids = {c["copy_id"] for c in world.ok("get_order", id=order_id)["copies"]}
    assert {c["copy_id"] for c in world.ok("get_cube", id=cube_id)["cube"]["copies"]} == ids


def test_canceling_an_order_through_update_order_releases_its_on_order_copies(world):
    cube_id = world.ok("create_cube", name="Buying")["cube"]["id"]
    done = world.ok("import_order", text=ORDER_TEXT, commit=True, cube_id=cube_id)
    [order_id] = done["committed"]["order_ids"]
    first = world.ok("get_order", id=order_id)["copies"][0]["copy_id"]
    world.ok("receive_order", id=order_id, copy_ids=[first])
    world.ok("update_order", id=order_id, shipping_status="canceled")
    after = world.ok("get_order", id=order_id)
    assert [c["status"] for c in after["copies"]] == ["owned"]
    assert [c["copy_id"] for c in world.ok("get_cube", id=cube_id)["cube"]["copies"]] == [first]
