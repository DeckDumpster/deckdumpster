"""Friends' cards (db/friends_cards.py), read from files the real materializer made."""

# The fixtures are imported from their modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import contextlib
import json

import pytest
from playwright.sync_api import expect, sync_playwright

from mtg_collector import access
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import friends_cards, friends_copy, registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import (
    FREE_COPY_SQL,
    Card,
    CardRepository,
    Printing,
    PrintingRepository,
)
from mtg_collector.db.schema import init_db
from mtg_collector.services import friends
from mtg_collector.services import friends_cards as service
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.live_server import serving_app
from tests.mcp_world import execute, provider, query, template, world  # noqa: F401 (fixtures)
from tests.test_access_identity import _token, _verifier
from tests.test_friends_copy import (  # noqa: F401 (fixtures)
    add_copy,
    allow,
    home,
    materializer,
    reg,
    settle,
    tenant,
)
from tests.test_page_header import STATIC

pytestmark = pytest.mark.usefixtures("empty_image_store")

#: (name, type line, colors, price_tcg, price_ck); printing ids are p0, p1, ...
CARDS = [
    ("Goblin Guide", "Creature — Goblin Scout", '["R"]', 4.0, 1.0),
    ("Krenko", "Legendary Creature — Goblin", '["R"]', 6.0, 2.0),
    ("Swiftspear", "Creature — Human Monk", '["R"]', 1.0, 3.0),
    ("Opt", "Instant", '["U"]', None, None),
    ("Zap", "Instant", '["R"]', 2.0, 9.0),
]


@pytest.fixture
def shared(home):
    path = paths.shared_file()
    with contextlib.closing(open_connection(str(path), wal=False)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        for n, (name, type_line, colors, tcg, ck) in enumerate(CARDS):
            CardRepository(conn).upsert(Card(
                oracle_id=f"o{n}", name=name, type_line=type_line, colors=[colors[2]]))
            PrintingRepository(conn).upsert(Printing(
                printing_id=f"p{n}", oracle_id=f"o{n}", set_code="tst",
                collector_number=str(n + 1), rarity="rare"))
            conn.execute("UPDATE printings SET price_tcg = ?, price_ck = ? WHERE printing_id = ?",
                         (tcg, ck, f"p{n}"))
        conn.commit()
    return str(path)


@pytest.fixture
def people(reg, shared, monkeypatch):
    """(viewer, ann, ben): the viewer may see both."""
    monkeypatch.setenv("MTGC_SHARING", "1")
    viewer, ann, ben = (registry.create_tenant(reg, f"{n}@example.com")
                        for n in ("vi", "ann", "ben"))
    for database_id, name in ((ann, "Ann"), (ben, "Ben")):
        registry.set_name(reg, database_id, name)
        allow(database_id, viewer)
    return viewer, ann, ben


@contextlib.contextmanager
def reading(viewer, shared):
    with contextlib.closing(open_connection(str(paths.tenant_db_file(viewer)), shared)) as conn:
        yield conn


def read(viewer, shared, **query):
    with reading(viewer, shared) as conn:
        return service.cards(conn, viewer, **query)


def names(viewer, shared, **query):
    return [card["name"] for card in read(viewer, shared, **query)["cards"]]


def under(viewer, shared, name, **query):
    """(owner, finish, count, free, listed) of the lines under one card."""
    (card,) = [c for c in read(viewer, shared, **query)["cards"] if c["name"] == name]
    return [(o["name"], o["finish"], o["count"], o["free"], o["listed"]) for o in card["owners"]]


def place(conn, table, name="x"):
    return conn.execute(
        f"INSERT INTO {table} (name, created_at, updated_at) VALUES (?, 'now', 'now')",
        (name,)).lastrowid


def one_of_each(database_id):
    """The same copies, with the same numbers, for each owner it is called for."""
    with tenant(database_id) as c:
        add_copy(c, "p0")
        add_copy(c, "p0", status="listed")
        add_copy(c, "p0", binder_id=place(c, "binders"))
        add_copy(c, "p0", box_id=place(c, "boxes"))
        deck_held = add_copy(c, "p0")
        cube_held = add_copy(c, "p0")
    return deck_held, cube_held


def test_free_is_the_sites_own_rule_worked_out_for_each_owner(people, shared):
    viewer, ann, ben = people
    held = one_of_each(ann)
    one_of_each(ben)
    # Ann's deck and cube hold two numbers that Ben's copies also have, free.
    with tenant(ann) as c:
        c.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (?, 'p0', ?)",
                  (place(c, "decks"), held[0]))
        c.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
                  (held[1], place(c, "cubes")))
    theirs = {}
    for name, database_id in (("Ann", ann), ("Ben", ben)):
        with tenant(database_id) as c:
            theirs[name] = c.execute(
                f"SELECT count(*) FROM collection col WHERE {FREE_COPY_SQL}").fetchone()[0]
    assert theirs == {"Ann": 1, "Ben": 3}

    with materializer():
        settle()
        assert under(viewer, shared, "Goblin Guide") == [
            ("Ann", "nonfoil", 6, theirs["Ann"], 1), ("Ben", "nonfoil", 6, theirs["Ben"], 1)]
        # One owner's own free copies, never the two added together.
        assert [line[0] for line in under(viewer, shared, "Goblin Guide", min_free=2)] == ["Ben"]
        assert read(viewer, shared, min_free=4)["cards"] == []


def test_the_page_filters_sorts_and_searches(people, shared):
    viewer, ann, ben = people
    with tenant(ann) as c:
        for printing in ("p0", "p1", "p2", "p3"):
            add_copy(c, printing)
        add_copy(c, "p1", finish="foil", language="Japanese", condition="Damaged")
    with tenant(ben) as c:
        add_copy(c, "p4", status="listed")
    with materializer():
        settle()
        by_name = ["Goblin Guide", "Krenko", "Opt", "Swiftspear", "Zap"]
        assert names(viewer, shared) == by_name
        assert names(viewer, shared, q="direction:desc") == by_name[::-1]
        dear = ["Krenko", "Goblin Guide", "Zap", "Swiftspear", "Opt"]
        assert names(viewer, shared, sort="price") == dear
        assert names(viewer, shared, q="order:price direction:asc") == dear[::-1]
        assert names(viewer, shared, q="t:creature c:r price>=4") == ["Goblin Guide", "Krenko"]
        assert names(viewer, shared, q="goblin") == ["Goblin Guide"]

        assert names(viewer, shared, friend=ben) == ["Zap"]
        assert names(viewer, shared, finish="foil") == ["Krenko"]
        assert under(viewer, shared, "Krenko", language="Japanese") == [("Ann", "foil", 1, 1, 0)]
        assert names(viewer, shared, condition="Damaged") == ["Krenko"]
        assert names(viewer, shared, min_free=1) == by_name[:-1]
        with reading(viewer, shared) as conn:
            assert service.options(conn, viewer)["languages"] == ["English", "Japanese"]

        # The viewer's first price source is the price shown, sorted by and searched.
        with tenant(viewer) as c:
            c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', 'ck,tcg')")
        assert names(viewer, shared, sort="price") == [
            "Zap", "Swiftspear", "Krenko", "Goblin Guide", "Opt"]
        assert names(viewer, shared, q="price>=3") == ["Swiftspear", "Zap"]


@pytest.mark.parametrize("term", [
    "binder:*", "deck:x", "box:x", "cube:*", "added:today", "added:nonsense", "status:sold",
    "status:nonsense", "is:unassigned", "is:decked", "is:bindered", "is:cubed", "is:wanted",
    "is:owned", "is:unowned", "not:decked", "order:added",
])
def test_a_search_about_the_owners_own_details_is_refused(people, shared, term):
    viewer = people[0]
    with pytest.raises(friends.FriendsRefused, match="Friends' cards") as refused:
        read(viewer, shared, q=f"goblin {term}")
    assert refused.value.status == 400


def test_a_friend_whose_cards_are_not_all_here_is_said_to_be_copying(people, shared):
    viewer, ann, _ = people
    with tenant(ann) as c:
        add_copy(c, "p0")

    def states():
        return [(f["name"], f["state"]) for f in read(viewer, shared)["friends"]]

    # From the press: before anything is set up for them.
    assert states() == [("Ann", "copying"), ("Ben", "copying")]
    with materializer():
        settle()
        assert states() == [("Ann", "ready"), ("Ben", "ready")]
        assert names(viewer, shared) == ["Goblin Guide"]


@pytest.mark.parametrize("who", ["shares and sees nobody", "no friends", "shares and sees"])
def test_what_friends_see_is_your_own_cards_read_without_a_copy(reg, shared, monkeypatch, who):
    monkeypatch.setenv("MTGC_SHARING", "1")
    me, other = (registry.create_tenant(reg, f"{n}@example.com") for n in ("vi", "ann"))
    if who != "no friends":
        allow(me, other)
    if who == "shares and sees":
        allow(other, me)
    held = one_of_each(me)
    with tenant(me) as c:
        c.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (?, 'p0', ?)",
                  (place(c, "decks"), held[0]))
        c.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
                  (held[1], place(c, "cubes")))
        add_copy(c, "p1", finish="foil", language="Japanese", proxy=1)
        add_copy(c, "p2", status="ordered")
    with tenant(other) as c:
        add_copy(c, "p3")
    friends_copy.sync()

    page = read(me, shared, mine=True)
    assert [f["state"] for f in page["friends"]] == ["ready"]
    assert [c["name"] for c in page["cards"]] == ["Goblin Guide", "Krenko"]
    assert under(me, shared, "Goblin Guide", mine=True) == [(None, "nonfoil", 6, 1, 1)]
    assert under(me, shared, "Krenko", mine=True) == [(None, "proxy", 1, 1, 0)]
    assert names(me, shared, mine=True, q="t:goblin", finish="proxy") == ["Krenko"]
    assert names(me, shared, mine=True, min_free=2) == []
    assert names(me, shared, mine=True, sort="price") == ["Krenko", "Goblin Guide"]
    with reading(me, shared) as conn:
        assert service.options(conn, me, mine=True)["languages"] == ["English", "Japanese"]
    assert not (friends_copy.copies_dir() / f"{me}.sqlite").exists()


@pytest.mark.parametrize("walk_above", [0, friends_cards.WALK_ABOVE])
def test_your_own_cards_answer_as_a_friend_gets_them(several, shared, monkeypatch, walk_above):
    viewer, ann, _ = several
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", walk_above)

    def without_owner(page):
        return [(c["name"], [{k: v for k, v in line.items() if k not in ("owner", "name")}
                             for line in c["owners"]]) for c in page["cards"]]

    for query in ({}, {"min_free": 1}, {"min_free": 2}, {"min_free": 3}, {"finish": "foil"},
                  {"q": "t:goblin", "sort": "price"}):
        assert without_owner(read(ann, shared, mine=True, **query)) == without_owner(
            read(viewer, shared, friend=ann, **query)), query


def test_your_own_cards_are_found_by_their_index_by_printing(people, shared):
    viewer = people[0]
    with reading(viewer, shared) as conn:
        source = friends_cards.show_own(conn, viewer)
        for filters in ({}, {"min_free": 1}, {"min_free": 2}):
            for q in ("", "t:goblin"):
                sql, params = friends_cards.page_query(
                    conn, [viewer], friends_cards.compile_search(q),
                    friends_cards.Filters(**filters), sort="name", descending=False,
                    price="price_tcg", limit=101, offset=0, source=source)
                plan = "\n".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params))
                assert "idx_collection_status" not in plan, (filters, q, plan)


@pytest.mark.parametrize("closed", ["switch", "owner", "viewer", "sharing"])
def test_a_withdrawn_permission_is_checked_by_the_page_and_the_tool(
        world, monkeypatch, closed):
    monkeypatch.setenv("MTGC_SHARING", "1")
    monkeypatch.setattr(friends_copy, "GONE_TIMEOUT_S", 0)
    alice, bobby = world.ids["alice"], world.ids["bobby"]
    allow(bobby, alice)
    with tenant(bobby) as c:
        add_copy(c, world.one["printing_id"])
    with materializer():
        settle()
    # The program has stopped: the cards stay in alice's file whatever happens next.
    page = world.api("GET", "/api/friends/cards")
    assert [c["name"] for c in page["cards"]] == [world.one["name"]]
    assert world.ok("search_friends_cards")["cards"] == page["cards"]
    deck = commander_deck(world, world.two, world.one)

    def of_the_card():
        """The friends' line for the card on each page and tool that says it."""
        said = []
        for url in (card_address(world, world.one) + "&friends=1",
                    f"/api/deck-builder/{deck}/build"):
            reply = world.client.get(
                url, headers={"Authorization": f"Bearer {world.tokens['alice']}"})
            if reply.status_code == 403:  # the viewer is closed: nothing at all
                continue
            body = reply.json()
            said.append((body["lines"][0] if "lines" in body else body).get("friends", []))
        if said:  # a closed viewer's tools are refused too
            said.append(world.ok("get_card", printing_id=world.one["printing_id"]).get("friends", []))
            said.append(world.ok("get_commander_deck", id=deck)["cards"][0].get("friends", []))
        return said

    assert [len(friends_of) for friends_of in of_the_card()] == [1, 1, 1, 1]

    accounts = registry.open_registry()
    if closed == "switch":
        allow(bobby, alice, False)
    elif closed == "sharing":
        monkeypatch.delenv("MTGC_SHARING")
    else:
        with pytest.raises(registry.RegistryError, match="not done"):
            registry.detach_tenant(accounts, bobby if closed == "owner" else alice)
    accounts.close()

    assert [friends_of for friends_of in of_the_card() if friends_of] == []
    with contextlib.closing(friends_copy._read_only(
            friends_copy.copies_dir() / f"{alice}.sqlite")) as copy:
        assert copy.execute("SELECT count(*) FROM collection").fetchone()[0] == 1
    reply = world.client.get("/api/friends/cards",
                             headers={"Authorization": f"Bearer {world.tokens['alice']}"})
    if closed in ("switch", "owner"):
        assert reply.json()["cards"] == []
        assert world.ok("search_friends_cards")["cards"] == []
    else:
        assert reply.status_code == 403 and "cards" not in reply.json()
        if closed == "sharing":
            assert "turned off" in world.refused("search_friends_cards")


# --- on a card page and in the deck builder ------------------------------

def card_address(world, card):
    ((set_code, cn),) = query(
        world.db, "SELECT set_code, collector_number FROM printings WHERE printing_id = ?",
        (card["printing_id"],))
    return f"/api/card/page?set={set_code}&cn={cn}"


def commander_deck(world, commander, *cards):
    """A commander deck of the viewer's that plans these cards."""
    deck = world.deck("Friends", format="commander")
    ((oracle_id,),) = query(world.db, "SELECT oracle_id FROM printings WHERE printing_id = ?",
                            (commander["printing_id"],))
    execute(world.db, "UPDATE decks SET commander_oracle_id = ?, commander_printing_id = ? "
                      "WHERE id = ?", (oracle_id, commander["printing_id"], deck))
    for card in cards:
        world.plan(deck, card)
    return deck


def two_printings(world, mine: bool):
    """A card with two printings, one the viewer holds or one they have none of."""
    held = "IN" if mine else "NOT IN"
    rows = query(world.db, f"""
        SELECT oracle_id, min(printing_id), max(printing_id) FROM printings
        WHERE oracle_id {held} (SELECT p.oracle_id FROM collection c
                                JOIN printings p USING (printing_id))
          AND oracle_id IN (SELECT oracle_id FROM cards WHERE type_line LIKE 'Creature%')
        GROUP BY oracle_id HAVING count(*) > 1 ORDER BY oracle_id LIMIT 2""")
    return [{"oracle_id": o, "printing_id": first, "other": second} for o, first, second in rows]


def test_a_card_page_the_builder_and_the_tools_say_which_friends_have_a_card(
        world, monkeypatch):
    alice, bobby = world.ids["alice"], world.ids["bobby"]
    (have,) = two_printings(world, mine=True)[:1]
    lack, listed_only = two_printings(world, mine=False)
    deck = commander_deck(world, have, lack, listed_only)

    def build():
        return world.api("GET", f"/api/deck-builder/{deck}/build")

    def page(card):
        return world.api("GET", card_address(world, card) + "&friends=1").get("friends", [])

    # Sharing off, then no friends: nothing of a friend's is read at all.
    def never(*args):
        raise AssertionError("the friends' file was read")

    with monkeypatch.context() as patch:
        patch.setattr(friends_cards, "attach", never)
        alone = build()
        assert page(lack) == []
        patch.setenv("MTGC_SHARING", "1")
        assert page(lack) == []
        assert "friends" not in world.ok("get_card", printing_id=lack["printing_id"])
        assert build() == alone

    monkeypatch.setenv("MTGC_SHARING", "1")
    accounts = registry.open_registry()
    registry.set_name(accounts, bobby, "Thaen")
    accounts.close()
    allow(bobby, alice)
    assert page(lack) == []  # a friend, and no file of their cards yet
    with tenant(bobby) as c:
        for card in (have, lack):
            add_copy(c, card["printing_id"])
            add_copy(c, card["printing_id"], status="listed")
            add_copy(c, card["other"], finish="foil")
        add_copy(c, listed_only["other"], status="listed")
    with materializer():
        settle()

    def thaen(count, free):
        return [{"id": bobby, "name": "Thaen", "count": count, "free": free}]

    expected = [(have, thaen(3, 2)), (lack, thaen(3, 2)), (listed_only, thaen(1, 0))]
    for card, friends_of in expected:
        for printing in (card["printing_id"], card["other"]):
            assert page({"printing_id": printing}) == friends_of
            assert world.ok("get_card", printing_id=printing)["friends"] == friends_of

    built = build()
    assert built["commander"]["friends"] == thaen(3, 2)
    assert {line["oracle_id"]: line["friends"] for line in built["lines"]} == {
        lack["oracle_id"]: thaen(3, 2), listed_only["oracle_id"]: thaen(1, 0)}
    tool = world.ok("get_commander_deck", id=deck)
    assert tool["commander_friends"] == thaen(3, 2)
    assert {c["oracle_id"]: c["friends"] for c in tool["cards"]} == {
        lack["oracle_id"]: thaen(3, 2), listed_only["oracle_id"]: thaen(1, 0)}
    # The viewer's own numbers are what they were without any friend.
    for row in [built["commander"], *built["lines"]]:
        row.pop("friends")
    assert built == alone

    # A friend whose first copy is not all here is left out, not under-counted.
    monkeypatch.setattr(friends_cards, "complete", lambda conn: set())
    assert page(lack) == []


def _whole(locator):
    """Whether none of its text is cut off."""
    return locator.evaluate("e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight + 1")


def test_friends_free_cards_on_a_card_page_and_in_the_builder_on_a_phone(people, open_friends):
    viewer, ann, ben = people
    # A long name, so that a line has more to say than its column is wide.
    accounts = registry.open_registry()
    ann_name = "Annabel_Longfellows"
    registry.set_name(accounts, ann, ann_name)
    accounts.close()
    for database_id, copies in ((ann, 2), (ben, 1)):
        with tenant(database_id) as c:
            for _ in range(copies):
                add_copy(c, "p1")
    with tenant(ann) as c:
        add_copy(c, "p0")
        add_copy(c, "p4", status="listed")
    with tenant(viewer) as c:
        add_copy(c, "p0")
        deck = c.execute(
            "INSERT INTO decks (name, format, state_id, created_at, updated_at) "
            "VALUES ('Goblins', 'commander', 1, 'now', 'now')").lastrowid
        c.execute("UPDATE decks SET commander_oracle_id = 'o0', commander_printing_id = 'p0' "
                  "WHERE id = ?", (deck,))
        for printing in ("p1", "p4"):
            c.execute("INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, "
                      "finish) VALUES (?, ?, 'mainboard', 1, 'nonfoil')", (deck, printing))
    with materializer():
        settle()
        for theme in ("dark", "light"):
            page = open_friends("/card/tst/2")
            page.evaluate(f"localStorage.setItem('dd-theme', '{theme}')")
            page.reload()
            said = page.locator(".friendrow")
            expect(said).to_have_text([f"{ann_name} has 2, 2 free", "Ben has 1, 1 free"])
            assert _fits(page)

            page = open_friends(f"/deck-builder/{deck}")
            expect(page.locator("#facts")).to_contain_text(f"Commander: {ann_name} has 1, 1 free")
            page.locator("#commander a").click()
            expect(page.get_by_role("dialog").locator(".friendrow")).to_have_text(
                f"{ann_name} has 1, 1 free")
            page.keyboard.press("Escape")
            row = page.locator(".trow", has_text="Krenko")
            expect(row.get_by_text("2 friends, 3 free")).to_be_visible()
            zap = page.locator(".trow", has_text="Zap").locator(".note")
            expect(zap).to_have_text(f"{ann_name} has 1, none free")
            assert _whole(zap) and _fits(page)
            page.get_by_role("button", name="Compact").click()
            expect(zap).to_have_text(f"{ann_name} has 1, none free")
            assert _whole(zap) and _whole(row.locator(".note")) and _fits(page)
            page.get_by_role("button", name="List").click()
            row.click()
            expect(page.get_by_role("dialog").locator(".friendrow")).to_have_text(
                [f"{ann_name} has 2, 2 free", "Ben has 1, 1 free"])
            page.keyboard.press("Escape")

        # A card no friend has: no heading.
        page = open_friends("/card/tst/3")
        expect(page.locator("#name")).to_contain_text("Swiftspear")
        expect(page.get_by_role("heading", name="Friends")).to_have_count(0)


# --- the plans ------------------------------------------------------------

@pytest.fixture
def planned(people, shared, monkeypatch):
    """plan(q, sort, descending, price, **filters) over a copy of five cards."""
    viewer, ann, _ = people
    with tenant(ann) as c:
        for n in range(len(CARDS)):
            add_copy(c, f"p{n}")
            add_copy(c, f"p{n}")
    with materializer():
        settle()

    with reading(viewer, shared) as conn:
        assert friends_cards.attach(conn, viewer)

        def plan(q="", sort="name", descending=False, price="price_tcg", **filters):
            sql, params = friends_cards.page_query(
                conn, [ann], friends_cards.compile_search(q), friends_cards.Filters(**filters),
                sort=sort, descending=descending, price=price, limit=101, offset=0)
            return "\n".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params))

        yield plan


def test_the_friends_of_a_card_are_read_from_the_cards_asked_about(people, shared):
    viewer, ann, _ = people
    with tenant(ann) as c:
        add_copy(c, "p0")
    with materializer():
        settle()
    with reading(viewer, shared) as conn:
        assert friends_cards.attach(conn, viewer)
        sql, params = friends_cards.holders_query(["o0", "o1"], [ann])
        plan = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params)]
    assert plan[0].startswith("SCAN asked"), plan
    assert any("idx_printings_oracle" in step for step in plan), plan
    assert any(step.startswith("SEARCH h USING") and "(printing=?" in step for step in plan), plan


ORDERS = [("name", "price_tcg", "idx_printings_card_name"),
          ("price", "price_tcg", "idx_printings_price_tcg"),
          ("price", "price_ck", "idx_printings_price_ck")]


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("sort,price,index", ORDERS)
def test_a_broad_search_walks_the_index_of_its_order(
        planned, monkeypatch, sort, price, index, descending):
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    for query in ({}, {"q": "t:creature c:r"}, {"q": "price>0"}, {"q": "a"},
                  {"min_free": 1}, {"min_free": 2}):
        plan = planned(sort=sort, price=price, descending=descending, **query)
        assert f"INDEX {index}" in plan.splitlines()[0], (query, plan)
        assert "TEMP B-TREE FOR ORDER BY" not in plan, (query, plan)


@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("sort,price,index", ORDERS)
def test_a_narrow_search_starts_from_the_matching_cards_or_copies(
        planned, monkeypatch, sort, price, index, descending):
    order = {"sort": sort, "price": price, "descending": descending}
    # Few copies: start from them.
    assert planned(**order).splitlines()[0].startswith("SCAN own")
    # Many copies, few matching cards: start from the cards.
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 3)
    plan = planned(q="t:goblin", **order)
    assert plan.splitlines()[0].endswith(".cards"), plan
    assert index not in plan, plan


def test_several_free_and_the_menus_read_the_copy_file_in_order(planned, people, shared):
    viewer, ann, _ = people
    with reading(viewer, shared) as conn:
        assert friends_cards.attach(conn, viewer)

        def explain(sql, params):
            return "\n".join(r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + sql, params))

        for filters in ({}, {"finish": "foil", "condition": "Damaged", "language": "Japanese"}):
            queries = friends_cards._several_free_queries(
                json.dumps([ann]), friends_cards.Filters(min_free=4, **filters))
            assert len(queries) == friends_cards.PARTS
            plan = explain(*queries[0])
            # Each part is its own stretch of the index, counted as it is read.
            assert ("USING COVERING INDEX materializer_collection_0 "
                    "(printing>? AND printing<?)") in plan, plan
            assert "materializer_collection_0 (printing=? AND owner=?" in plan, plan
            assert "TEMP B-TREE" not in plan, plan

        plan = explain(friends_cards._MENU_SQL, [json.dumps([ann])])
        assert "USING PRIMARY KEY (owner=?)" in plan, plan


# --- several free, and the menus ------------------------------------------

#: Printing ids across the stretches the copy file is read in, one on an edge.
SPREAD = ["0a", "4", "8b", "fc"]


def plain_count(viewer, shared, owners, min_free, **filters):
    """The names of the cards one of `owners` has `min_free` free of, counted
    copy by copy with FREE_SQL."""
    clauses = "".join(f" AND h.{column} = ?" for column in filters)
    with reading(viewer, shared) as conn:
        assert friends_cards.attach(conn, viewer)
        return {r[0] for r in conn.execute(
            "SELECT card.name FROM friends.collection h"
            " JOIN printings p ON p.printing_id = h.printing"
            " JOIN cards card ON card.oracle_id = p.oracle_id"
            f" WHERE h.owner IN ({', '.join('?' * len(owners))})"
            f" AND {friends_cards.FREE_SQL}{clauses}"
            " GROUP BY h.printing, h.owner HAVING COUNT(*) >= ?",
            [*owners, *filters.values(), min_free])}


@pytest.fixture
def several(people, shared):
    """Ann's and Ben's copies, loose and held in every way, copied to the viewer."""
    viewer, ann, ben = people
    with contextlib.closing(open_connection(shared, wal=False)) as conn:
        for n, printing_id in enumerate(SPREAD):
            CardRepository(conn).upsert(Card(
                oracle_id=f"s{n}", name=f"Spread {n}", type_line="Creature — Goblin",
                colors=["R"]))
            PrintingRepository(conn).upsert(Printing(
                printing_id=printing_id, oracle_id=f"s{n}", set_code="tst",
                collector_number=str(100 + n), rarity="rare"))
            conn.execute("UPDATE printings SET price_tcg = ? WHERE printing_id = ?",
                         (10.0 - n, printing_id))
        conn.commit()
    one_of_each(ben)
    with tenant(ann) as c:
        # p0 reaches two only with the copies a deck and a cube hold.
        add_copy(c, "p0")
        c.execute("INSERT INTO deck_cards (deck_id, printing_id, collection_id) VALUES (?, 'p0', ?)",
                  (place(c, "decks"), add_copy(c, "p0")))
        c.execute("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
                  (add_copy(c, "p0"), place(c, "cubes")))
        # p1: two only together with Ben's one.
        add_copy(c, "p1")
        for _ in range(4):
            add_copy(c, "p2", finish="foil", language="Japanese", condition="Damaged")
        add_copy(c, "p4")
        add_copy(c, "p4")
        add_copy(c, "p4", status="listed")
        for n, printing_id in enumerate(SPREAD):
            for _ in range(n + 1):
                add_copy(c, printing_id)
    with tenant(ben) as c:
        add_copy(c, "p1")
        for _ in range(2):
            add_copy(c, "p3")
    with materializer():
        settle()
        yield viewer, ann, ben


@pytest.mark.parametrize("walk_above", [0, 3, friends_cards.WALK_ABOVE])
def test_several_free_is_the_same_cards_as_a_plain_count(
        several, shared, monkeypatch, walk_above):
    viewer, ann, ben = several
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", walk_above)
    narrowed = [({}, {}), ({"q": "t:goblin"}, {}), ({"q": "c:r"}, {}),
                ({"finish": "foil"}, {"finish": "foil"}),
                ({"condition": "Damaged"}, {"condition": "Damaged"}),
                ({"language": "English"}, {"language": "English"}),
                ({"friend": ann}, {}), ({"friend": ben}, {})]
    for order in ({"sort": "name"}, {"sort": "name", "q": "direction:desc"},
                  {"sort": "price"}, {"sort": "price", "q": "direction:asc"}):
        for query, counted in narrowed:
            query = {**order, **query, "q": f"{query.get('q', '')} {order.get('q', '')}".strip()}
            every = names(viewer, shared, **query)
            owners = [query["friend"]] if "friend" in query else [ann, ben]
            for min_free in (2, 3, 4, 5):
                found = plain_count(viewer, shared, owners, min_free, **counted)
                assert names(viewer, shared, min_free=min_free, **query) == [
                    name for name in every if name in found], (query, min_free)
    assert plain_count(viewer, shared, [ann, ben], 2) == {
        "Goblin Guide", "Swiftspear", "Opt", "Zap", "Spread 1", "Spread 2", "Spread 3"}


def test_the_menus_offer_what_the_asked_owners_have_and_no_one_elses(several, shared):
    viewer, ann, ben = several
    with reading(viewer, shared) as conn:
        assert friends_cards.attach(conn, viewer)
        both = friends_cards.options(conn, [ann, ben])
        bens = friends_cards.options(conn, [ben])
    assert (both["finishes"], both["languages"]) == (
        ["foil", "nonfoil"], ["English", "Japanese"])
    assert (bens["finishes"], bens["languages"]) == (["nonfoil"], ["English"])


# --- the page -------------------------------------------------------------

def _fits(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.fixture
def open_friends(people, shared, tmp_path, monkeypatch):
    """open(path): `path` on a phone, as the viewer."""
    viewer = people[0]
    monkeypatch.delenv("MTGC_MCP_RESOURCE", raising=False)
    monkeypatch.setattr(cps, "_shared_db_path", shared)
    with tenant(viewer) as c:
        c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('first_login_shown', '1')")
    app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                     resolver=MultiTenantResolver(_verifier()), multi=True)
    with serving_app(app) as server, sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(
            base_url="http://%s:%d" % server.server_address,
            viewport={"width": 390, "height": 844},
            extra_http_headers={access.HEADER: _token("vi@example.com")})
        page = context.new_page()
        page.route("https://**", lambda route: route.abort())

        def open_at(path):
            page.goto(path)
            return page

        yield open_at
        browser.close()


def test_browsing_friends_cards_on_a_phone(people, open_friends):
    _, ann, ben = people
    with tenant(ann) as c:
        add_copy(c, "p0")
        add_copy(c, "p1", finish="foil", language="Japanese")
    with tenant(ben) as c:
        add_copy(c, "p1", status="listed")
        add_copy(c, "p1")
    with materializer():
        settle()

        page = open_friends("/friends")
        expect(page.get_by_role("tab", name="Cards")).to_have_attribute("aria-selected", "true")
        cards = page.locator(".fcard")
        expect(cards).to_have_count(2)
        expect(cards.nth(1)).to_contain_text("Japanese")
        expect(cards.nth(1)).to_contain_text("2 · 1 free")
        assert _fits(page)

        page.get_by_role("button", name="Price").click()
        expect(cards.first).to_contain_text("Krenko")
        page.get_by_role("button", name="Free", exact=True).click()
        expect(page.locator(".fcard .own b")).to_have_count(3)
        page.get_by_role("button", name="Everyone").click()
        page.get_by_role("menuitemradio", name="Ben").click()
        expect(cards).to_have_count(1)
        page.get_by_role("button", name="Finish").click()
        page.get_by_role("menuitemradio", name="Nonfoil").click()
        expect(cards).to_have_count(1)
        page.reload()
        expect(page.get_by_role("button", name="Ben")).to_have_attribute("aria-pressed", "true")
        expect(cards).to_have_count(1)

        page.get_by_label("Search friends' cards").fill("binder:x")
        expect(page.locator("#said")).to_contain_text("owner's own business")
        expect(cards).to_have_count(0)
        page.get_by_label("Search friends' cards").fill("krenko")
        cards.first.get_by_role("button", name="Krenko").click()
        expect(page.get_by_role("dialog")).to_contain_text("Krenko")
        page.keyboard.press("Escape")

        page.get_by_role("tab", name="People").click()
        page.get_by_role("button", name="See what friends see").click()
        expect(page.locator("#mine")).to_be_visible()
        expect(page.locator("#said")).to_have_text("No cards match.")
        assert _fits(page)


def test_with_nobody_to_see_friends_opens_on_people(people, open_friends):
    viewer, ann, ben = people
    allow(ann, viewer, False)
    allow(ben, viewer, False)
    with tenant(viewer) as c:
        add_copy(c, "p4")
    page = open_friends("/friends")
    expect(page.get_by_role("tab", name="People")).to_have_attribute("aria-selected", "true")
    page.get_by_role("button", name="See what friends see").click()
    expect(page.locator("#mine")).to_be_visible()
    expect(page.locator(".fcard")).to_contain_text("Zap")


def test_a_page_kept_to_a_friend_who_switches_off_goes_back_to_everyone(people, open_friends):
    viewer, ann, ben = people
    for database_id, printing in ((ann, "p0"), (ben, "p1")):
        with tenant(database_id) as c:
            add_copy(c, printing)
    with materializer():
        settle()
        page = open_friends(f"/friends?tab=cards&friend={ben}")
        expect(page.locator(".fcard")).to_contain_text("Krenko")
        allow(ben, viewer, False)
        page.get_by_role("button", name="Price").click()
        expect(page.locator(".fcard")).to_contain_text("Goblin Guide")
        expect(page.locator(".fcard")).to_have_count(1)
