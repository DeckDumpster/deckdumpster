"""Friends' cards in the person's own collection search (include:friends,
friend:), read from files the real materializer made."""

# The fixtures are imported from their modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import contextlib

import pytest
from playwright.sync_api import expect

from mtg_collector.db import friends_cards, friends_copy, registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import Card, CardRepository, Printing, PrintingRepository
from mtg_collector.db.schema import refresh_latest_prices
from mtg_collector.routes import catalog, collection
from mtg_collector.search.keywords import offered_keywords
from mtg_collector.tenancy import paths
from tests.mcp_world import provider, template, world  # noqa: F401 (fixtures)
from tests.test_collection_cursor import SORTS
from tests.test_collection_unowned_page import assert_prices_are_read_last
from tests.test_friends_cards import (  # noqa: F401 (fixtures)
    open_friends,
    people,
    shared,
)
from tests.test_friends_copy import (  # noqa: F401 (fixtures)
    add_copy,
    allow,
    home,
    materializer,
    reg,
    settle,
    tenant,
)

pytestmark = pytest.mark.usefixtures("empty_image_store")

# Printings: p0 Goblin Guide, p1 Krenko, p2 Swiftspear, p3 Opt, p4 Zap (test_friends_cards.CARDS).


class _Kept:
    """A connection that outlives collection_list's close, for reading plans."""

    def __init__(self, conn):
        self.conn = conn

    def __getattr__(self, name):
        return getattr(self.conn, name)

    def close(self):
        pass


def search(viewer, shared, q="", statements=None, **params):
    """(status, body) of /api/collection for `viewer`."""
    conn = open_connection(str(paths.tenant_db_file(viewer)), shared)
    if statements is not None:
        conn.set_trace_callback(statements.append)
    reply = collection.collection_list(
        lambda: _Kept(conn), {k: [str(v)] for k, v in {"q": q, **params}.items()}, viewer)
    conn.close()
    return reply.status, reply.obj


def found(viewer, shared, q="", **params):
    status, body = search(viewer, shared, q, **params)
    assert status == 200, body
    return body


def marked(body):
    """(name, owned, [(friend, count, free)]) of each row."""
    return [(row["name"], row["owned"],
             [(f["name"], f["count"], f["free"]) for f in row.get("friends", [])])
            for row in body["rows"]]


def names(viewer, shared, q, **params):
    return [row["name"] for row in found(viewer, shared, q, **params)["rows"]]


def include_unowned(viewer):
    with tenant(viewer) as c:
        c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('include_unowned', '1')")


def binder(conn):
    return conn.execute("INSERT INTO binders (name, created_at, updated_at) "
                        "VALUES ('Red', 'now', 'now')").lastrowid


@pytest.fixture
def held(people, shared):
    """The viewer has Goblin Guide and Krenko; Ann has Krenko and two Opts, one
    in a binder; Ben has one Opt and a listed Zap. Nobody has Swiftspear."""
    viewer, ann, ben = people
    with contextlib.closing(open_connection(shared, wal=False)) as conn:
        for number, price in (("1", 4.0), ("2", 6.0), ("4", 8.0)):
            conn.execute(
                "INSERT INTO latest_prices (set_code, collector_number, source, price_type, price,"
                " observed_at) VALUES ('tst', ?, 'tcgplayer', 'normal', ?, '2026-01-01')",
                (number, price))
        conn.commit()
    with tenant(viewer) as c:
        add_copy(c, "p0")
        add_copy(c, "p1", binder_id=binder(c))
    with tenant(ann) as c:
        add_copy(c, "p1")
        add_copy(c, "p3")
        add_copy(c, "p3", binder_id=binder(c))
    with tenant(ben) as c:
        add_copy(c, "p3")
        add_copy(c, "p4", status="listed")
    return viewer, ann, ben


@pytest.fixture
def copied(held):
    with materializer():
        settle()
    return held


MINE_AND_THEIRS = [
    ("Goblin Guide", True, []),
    ("Krenko", True, [("Ann", 1, 1)]),
    ("Opt", False, [("Ann", 2, 1), ("Ben", 1, 1)]),
    ("Zap", False, [("Ben", 1, 0)]),
]


@pytest.mark.parametrize("setting", [False, True])
def test_include_friends_searches_your_cards_and_theirs_whatever_the_setting(
        copied, shared, setting):
    viewer = copied[0]
    if setting:
        include_unowned(viewer)
    body = found(viewer, shared, "include:friends", include_unowned="setting")
    assert marked(body) == MINE_AND_THEIRS
    assert (body["total"], body["total_owned"], body["total_friends"]) == (4, 2, 2)
    # Value and quantity are the viewer's own: Goblin Guide at 4 and Krenko at 6.
    assert (body["total_qty"], body["total_value"]) == (2, 10.0)
    assert names(viewer, shared, "include:friends", sort="price", order="desc",
                 include_unowned="setting", owned_first=1) == ["Krenko", "Goblin Guide", "Zap", "Opt"]
    assert names(viewer, shared, "include:friends t:instant") == ["Opt", "Zap"]
    assert names(viewer, shared, "include:friends opt") == ["Opt"]
    assert names(viewer, shared, "include:friends is:unowned") == ["Opt", "Zap"]


def test_friend_keeps_to_what_that_friend_has(copied, shared):
    viewer = copied[0]
    body = found(viewer, shared, "friend:ANN")
    # The label counts the named friend alone.
    assert marked(body) == [("Krenko", True, [("Ann", 1, 1)]), ("Opt", False, [("Ann", 2, 1)])]
    assert (body["total"], body["total_owned"], body["total_friends"]) == (2, 1, 1)
    assert names(viewer, shared, "friend:any") == ["Krenko", "Opt", "Zap"]
    assert names(viewer, shared, "friend:ben t:instant c:r") == ["Zap"]
    assert names(viewer, shared, "friend:ann or friend:ben") == ["Krenko", "Opt", "Zap"]
    assert names(viewer, shared, "-friend:any") == ["Goblin Guide"]
    assert names(viewer, shared, "friend!=ben include:friends") == ["Goblin Guide", "Krenko"]
    # Without the words, nothing changes.
    plain = found(viewer, shared)
    assert marked(plain) == [("Goblin Guide", True, []), ("Krenko", True, [])]
    assert "total_friends" not in plain


@pytest.mark.parametrize("q,expected", [
    ("include:friends binder:red", ["Krenko"]),
    ("include:friends binder!=red", ["Goblin Guide"]),
    ("friend:any binder:*", ["Krenko"]),
    ("include:friends status:owned", ["Goblin Guide", "Krenko"]),
    ("include:friends added:2024", ["Goblin Guide", "Krenko"]),
    ("include:friends is:owned", ["Goblin Guide", "Krenko"]),
])
def test_a_word_about_a_copy_never_matches_a_friends(copied, shared, q, expected):
    assert names(copied[0], shared, q) == expected


def test_results_with_unowned_cards_for_another_reason_carry_the_mark(copied, shared):
    viewer = copied[0]
    include_unowned(viewer)
    body = found(viewer, shared, "t:instant or t:creature", include_unowned="setting")
    assert marked(body) == [*MINE_AND_THEIRS[:3], ("Swiftspear", False, []), MINE_AND_THEIRS[3]]
    assert "total_friends" not in body
    assert marked(found(viewer, shared, "opt is:unowned")) == [MINE_AND_THEIRS[2]]
    assert marked(found(viewer, shared, "", cards="tst:4")) == [MINE_AND_THEIRS[2]]


@pytest.mark.parametrize("q,said", [
    ("friend:cass", "No friend named cass shows you their cards."),
    ("include:everyone", "include: takes only friends"),
    ("-include:friends", "include:friends stands on its own"),
])
def test_a_friend_word_that_cannot_be_answered_says_why(copied, shared, q, said):
    status, body = search(copied[0], shared, q)
    assert status == 400 and said in body["error"]


def test_a_friend_not_yet_copied_is_left_out_and_said_so(held, shared):
    viewer = held[0]
    friends_copy.sync()  # the files are asked for; no program fills them
    assert names(viewer, shared, "include:friends") == ["Goblin Guide", "Krenko"]
    status, body = search(viewer, shared, "friend:ann")
    assert status == 400 and body["error"] == "Ann's cards are still copying."


@pytest.mark.parametrize("closed", ["switch", "owner", "viewer", "sharing"])
def test_a_withdrawn_permission_is_gone_at_the_next_search(world, monkeypatch, closed):
    monkeypatch.setenv("MTGC_SHARING", "1")
    monkeypatch.setattr(friends_copy, "GONE_TIMEOUT_S", 0)
    alice, bobby = world.ids["alice"], world.ids["bobby"]
    allow(bobby, alice)
    with contextlib.closing(registry.open_registry()) as accounts:
        registry.set_name(accounts, bobby, "Bobby")
    with tenant(bobby) as c:
        add_copy(c, world.one["printing_id"])
    with materializer():
        settle()

    def get(q):
        return world.client.get("/api/collection", params={"q": q},
                                headers={"Authorization": f"Bearer {world.tokens['alice']}"})

    def labelled(rows):
        return [r for r in rows if r.get("friends")]

    def offered():
        return {t["canonical"] for t in world.ok("query_help")["terms"]} & {"include", "friend"}

    name = f'!"{world.one["name"]}"'
    other_reason = f"{name} (is:unowned or {name})"
    assert labelled(get(f"include:friends {name}").json()["rows"])
    assert labelled(get(other_reason).json()["rows"])
    assert labelled(world.ok("search_cards", q="friend:bobby")["results"])
    assert offered() == {"include", "friend"}

    # The program has stopped: the cards stay in alice's file whatever happens next.
    accounts = registry.open_registry()
    if closed == "switch":
        allow(bobby, alice, False)
    elif closed == "sharing":
        monkeypatch.delenv("MTGC_SHARING")
    else:
        with pytest.raises(registry.RegistryError, match="not done"):
            registry.detach_tenant(accounts, bobby if closed == "owner" else alice)
    accounts.close()

    if closed == "viewer":
        assert get("include:friends").status_code == 403
        return
    assert not labelled(get(other_reason).json()["rows"])
    reply = get(f"include:friends {name}")
    if closed == "sharing":
        assert reply.status_code == 400 and "turned off" in reply.json()["error"]
        assert "turned off" in world.refused("search_cards", q="friend:any")
        assert not offered()
    else:
        assert not labelled(reply.json()["rows"])
        assert get("friend:bobby").status_code == 400


def test_autocomplete_and_help_offer_the_words_only_while_sharing(copied, shared, monkeypatch):
    viewer = copied[0]

    def suggest(prefix):
        reply = catalog.search_suggest(
            lambda: open_connection(str(paths.tenant_db_file(viewer)), shared),
            {"key": ["friend"], "prefix": [prefix]}, viewer)
        return [s["value"] for s in reply.obj]

    assert suggest("") == ["any", "Ann", "Ben"]
    assert suggest("a") == ["any", "Ann"]
    assert {"include", "friend"} <= {e["canonical"] for e in offered_keywords()}
    monkeypatch.delenv("MTGC_SHARING")
    assert suggest("") == []
    assert not {"include", "friend"} & {e["canonical"] for e in offered_keywords()}


# --- owned first ----------------------------------------------------------

#: By printing id: 0 the viewer's, 1 held by friends alone, 2 nobody's.
GROUPS = {"p0": 0, "p1": 0, "p3": 1, "p4": 1, "p5": 1, "p2": 2, "p6": 2, "p7": 2, "p8": 2}


@pytest.fixture
def grouped(held, shared):
    """`held` with Krenko, which Ann has too, only on order; one more printing
    that only Ben has and three more that nobody has. Names, prices and mana
    values of the new ones fall between the others'."""
    viewer, _, ben = held
    with contextlib.closing(open_connection(shared, wal=False)) as conn:
        for n, name, cmc in ((5, "Aether Vial", 1), (6, "Brainstorm", 1),
                             (7, "Mox Opal", 0), (8, "Wasteland", 0)):
            CardRepository(conn).upsert(Card(
                oracle_id=f"o{n}", name=name, type_line="Artifact", cmc=cmc))
            PrintingRepository(conn).upsert(Printing(
                printing_id=f"p{n}", oracle_id=f"o{n}", set_code="tst",
                collector_number=str(n + 1), rarity="rare"))
        # Loaded as the nightly loads them, so a printing's own price is the looked-up one.
        for number, tcg in enumerate((4.0, 6.0, 1.0, 8.0, 2.0, 5.0, 7.0, None, 3.0), 1):
            for source, price in (("tcgplayer", tcg), ("cardkingdom", tcg and 10 - tcg)):
                if price is not None:
                    conn.execute(
                        "INSERT INTO prices (set_code, collector_number, source, price_type,"
                        " price, observed_at) VALUES ('tst', ?, ?, 'normal', ?, '2026-01-01')",
                        (str(number), source, price))
        refresh_latest_prices(conn)
        conn.commit()
    with tenant(viewer) as c:
        c.execute("UPDATE collection SET status = 'ordered' WHERE printing_id = 'p1'")
    with tenant(ben) as c:
        add_copy(c, "p5")
    include_unowned(viewer)
    with materializer():
        settle()
    return held


def ids(body):
    return [row["printing_id"] for row in body["rows"]]


@pytest.mark.parametrize("found_by", ["sorted", "walked", "walked-few"])
@pytest.mark.parametrize("q", ["r:rare", "include:friends", "r:rare is:unowned"])
def test_owned_first_is_yours_then_friends_then_nobodys_in_every_sort(
        grouped, shared, monkeypatch, q, found_by):
    viewer = grouped[0]
    if found_by == "walked":
        walk(monkeypatch)
    elif found_by == "walked-few":
        # Walked, with friends' printings few enough to name.
        monkeypatch.setattr(collection, "WALK_ABOVE", 0)
    expected = {p for p, group in GROUPS.items()
                if not ("unowned" in q and group == 0) and not ("include" in q and group == 2)}
    for sort in [*SORTS, "added"]:
        for order in ("asc", "desc"):
            ask = {"sort": sort, "order": order, "include_unowned": "setting"}
            mixed = ids(found(viewer, shared, q, **ask))
            assert set(mixed) == expected
            ask["owned_first"] = 1
            whole = ids(found(viewer, shared, q, **ask))
            # Each group keeps the chosen sort's order.
            assert whole == sorted(mixed, key=GROUPS.get), (sort, order)
            by_offset = [p for offset in range(0, len(whole), 2)
                         for p in ids(found(viewer, shared, q, limit=2, offset=offset, **ask))]
            assert by_offset == whole, (sort, order)
            body = found(viewer, shared, q, limit=1, **ask)
            by_cursor = ids(body)
            while body["next_cursor"]:
                body = found(viewer, shared, q, limit=1, cursor=body["next_cursor"], **ask)
                by_cursor += ids(body)
            assert by_cursor == whole, (sort, order)


@pytest.mark.parametrize("walked", [False, True], ids=["sorted", "walked"])
def test_owned_first_counts_the_friends_the_mark_counts(grouped, shared, monkeypatch, walked):
    viewer = grouped[0]
    if walked:
        walk(monkeypatch)
    body = found(viewer, shared, "friend:ann or r:rare", include_unowned="setting", owned_first=1)
    # Ben's alone are nobody's in a search that names Ann.
    assert ids(body)[:3] == ["p0", "p1", "p3"]
    assert [row["printing_id"] for row in body["rows"] if row.get("friends")] == ["p1", "p3"]


@pytest.mark.parametrize("q", ["r:rare", "r:rare is:unowned"])
def test_owned_first_without_friends_sharing_reads_none_of_their_cards(
        grouped, shared, monkeypatch, q):
    viewer = grouped[0]
    monkeypatch.delenv("MTGC_SHARING")
    statements = []
    ask = {"sort": "price", "include_unowned": "setting"}
    mixed = ids(found(viewer, shared, q, **ask))
    status, body = search(viewer, shared, q, statements, owned_first=1, **ask)
    assert status == 200, body
    assert ids(body) == sorted(mixed, key=lambda p: GROUPS[p] != 0)
    assert not any("friends." in s for s in statements)


# --- the plans ------------------------------------------------------------

ORDERS = [("name", "idx_printings_card_name"), ("price", "idx_printings_price_tcg")]


def plan_of(viewer, shared, q, **params):
    """(the statement that found the page's printings, its plan)."""
    statements = []
    status, body = search(viewer, shared, q, statements, **params)
    assert status == 200, body
    page = next(s for s in statements if "LIMIT 250 OFFSET 0" in s)
    with contextlib.closing(open_connection(str(paths.tenant_db_file(viewer)), shared)) as conn:
        assert friends_cards.attach(conn, viewer)
        return page, [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + page)]


def walk(monkeypatch):
    """Every result is read in its sort's order, and every friend holds many."""
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    monkeypatch.setattr(collection, "WALK_ABOVE", 0)


@pytest.mark.parametrize("sort,index", ORDERS)
@pytest.mark.parametrize("q", ["include:friends", "include:friends c:r", "friend:any",
                               "include:friends o"])
def test_a_broad_search_with_friends_walks_the_index_of_its_order(
        copied, shared, monkeypatch, sort, index, q):
    walk(monkeypatch)
    page, plan = plan_of(copied[0], shared, q, sort=sort)
    assert "c.id IS NULL" in page  # the walk
    assert any(index in line for line in plan), (q, plan)
    # Each printing is tried against the friends' copies of it.
    assert any(line.startswith("SEARCH h USING") and "printing=?" in line for line in plan), plan


@pytest.mark.parametrize("sort,index", ORDERS)
@pytest.mark.parametrize("q", ["r:rare", "include:friends", "r:rare is:unowned price>=1"])
def test_owned_first_walks_the_index_for_friends_cards_and_for_nobodys(
        copied, shared, monkeypatch, q, sort, index):
    walk(monkeypatch)
    viewer = copied[0]
    include_unowned(viewer)
    page, plan = plan_of(viewer, shared, q, sort=sort, include_unowned="setting", owned_first=1)
    assert page.count("c.id IS NULL AND") == 2, page
    assert sum(index in line for line in plan) == 2, (q, plan)


@pytest.mark.parametrize("sort,index", ORDERS)
def test_owned_first_starts_from_the_printings_of_friends_who_hold_few(
        copied, shared, monkeypatch, sort, index):
    monkeypatch.setattr(collection, "WALK_ABOVE", 0)
    viewer = copied[0]
    include_unowned(viewer)
    _, plan = plan_of(viewer, shared, "r:rare", sort=sort, include_unowned="setting",
                      owned_first=1)
    # Nobody's are walked; the friends' are looked up by their ids.
    assert sum(index in line for line in plan) == 1, plan
    assert any("(printing_id=?)" in line for line in plan), plan


@pytest.mark.parametrize("sort,index", ORDERS)
def test_a_filter_few_copies_pass_starts_from_their_printings(copied, shared, sort, index):
    """friend: over a friend who holds few."""
    page, plan = plan_of(copied[0], shared, "friend:ben", sort=sort)
    assert "json_each" in page and "friends.collection" not in page
    assert "printings" in plan[0] and "(printing_id=?)" in plan[0], plan
    assert not any(index in line for line in plan), plan


@pytest.mark.parametrize("q", ["include:friends t:goblin", "friend:any t:goblin",
                               "include:friends goblin"])
def test_a_narrow_search_with_friends_starts_from_the_matching_cards(
        copied, shared, monkeypatch, q):
    """A card's type, and a word of its name, where the friends hold many."""
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    _, plan = plan_of(copied[0], shared, q)
    assert any("idx_printings_oracle" in line for line in plan), plan
    assert not any("idx_printings_card_name" in line for line in plan), plan


def test_a_price_filter_with_friends_counts_from_the_cards_to_each_price(
        copied, shared, monkeypatch):
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    statements = []
    search(copied[0], shared, "include:friends t:goblin r:rare price>1", statements)
    count = next(s for s in statements if s.startswith("SELECT COUNT(*) FROM (SELECT 1"))
    with contextlib.closing(open_connection(str(paths.tenant_db_file(copied[0])), shared)) as conn:
        assert friends_cards.attach(conn, copied[0])
        assert_prices_are_read_last(
            [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + count)])


# With walk(), Ann's three copies are too many to name.

@pytest.mark.parametrize("sort,index", ORDERS)
@pytest.mark.parametrize("q", ["friend:ann", "friend:ann (t:creature or t:instant)",
                               "friend:ann -t:land", "friend:ann o"])
def test_one_friend_with_fewer_copies_than_matching_cards_is_the_start(
        copied, shared, monkeypatch, sort, index, q):
    walk(monkeypatch)
    statements = []
    search(copied[0], shared, q, statements, sort=sort, limit=1)  # a full page is counted
    page, plan = plan_of(copied[0], shared, q, sort=sort)
    assert "NULL AS acquired_at" not in page  # no walk
    assert "printings" in plan[0] and "(printing_id=?)" in plan[0], plan
    assert not any(index in line for line in plan), plan
    # The count starts from them too.
    count = next(s for s in statements if s.startswith("SELECT COUNT(*)") and "json_each" in s
                 and "FROM printings p" in s)
    with contextlib.closing(open_connection(str(paths.tenant_db_file(copied[0])), shared)) as conn:
        assert friends_cards.attach(conn, copied[0])
        counted = [r[3] for r in conn.execute("EXPLAIN QUERY PLAN " + count)]
    assert "printings" in counted[0] and "(printing_id=?)" in counted[0], counted


@pytest.mark.parametrize("sort", ["name", "price"])
def test_one_friend_with_more_copies_than_matching_cards_starts_from_the_cards(
        copied, shared, monkeypatch, sort):
    """Ann has three copies, and one card is a goblin."""
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    page, plan = plan_of(copied[0], shared, "friend:ann t:goblin", sort=sort)
    assert "p.printing_id IN (SELECT value FROM json_each" not in page
    assert any("idx_printings_oracle" in line for line in plan), plan


@pytest.mark.parametrize("q", ["friend:ann", "friend:ann c:r", "friend:ann t:instant",
                               "friend:ann friend:ben", "friend:ann is:unowned",
                               "friend:ann o", "friend:ann price>5"])
@pytest.mark.parametrize("sort", ["name", "price"])
def test_the_results_are_the_same_however_the_friends_search_starts(
        copied, shared, monkeypatch, q, sort):
    viewer = copied[0]

    def pages():
        first = found(viewer, shared, q, sort=sort, limit=1)
        rest = []
        cursor = first.get("next_cursor")
        while cursor:
            body = found(viewer, shared, q, sort=sort, limit=1, cursor=cursor)
            rest.append(body)
            cursor = body.get("next_cursor")
        return [found(viewer, shared, q, sort=sort), first, *rest]

    def plain(bodies):
        return [{k: v for k, v in b.items() if k != "next_cursor"} for b in bodies]

    under = pages()
    monkeypatch.setattr(friends_cards, "WALK_ABOVE", 0)
    assert plain(pages()) == plain(under)


@pytest.mark.parametrize("q", ["", "t:creature", "goblin", "t:instant is:unowned"])
def test_a_search_without_friends_cards_keeps_todays_plan(copied, shared, monkeypatch, q):
    """With sharing and friends' cards there, the statement that finds a page is
    the one a site that does not share runs."""
    viewer = copied[0]
    include_unowned(viewer)

    def page_statement():
        statements = []
        search(viewer, shared, q, statements, include_unowned="setting")
        return [s for s in statements if "FROM printings p" in s or "FROM collection c" in s]

    sharing = page_statement()
    monkeypatch.delenv("MTGC_SHARING")
    assert sharing == page_statement() != []
    assert not any("friends." in s for s in sharing)


# --- the page -------------------------------------------------------------

@pytest.mark.parametrize("theme", ["dark", "light"])
def test_friends_cards_in_your_collection_on_a_phone(copied, open_friends, theme):
    page = open_friends("/collection?q=include%3Afriends")
    page.evaluate(f"ddTheme.set('{theme}')")
    rows = page.locator(".trow[data-i]")
    expect(rows).to_have_count(4)
    expect(page.locator("#status")).to_have_text(
        "4 cards. You have 2 ($10.00), friends have 2 more.")
    expect(page.locator(".trow.friend")).to_have_count(2)
    expect(page.locator(".trow.unowned")).to_have_count(0)
    expect(page.locator(".trow .badge-friend")).to_have_count(0)
    # The words stand on the status line, after your own status where you have the card.
    status = page.locator(".trow[data-i] .under.u-tablet")
    expect(status).to_have_text(
        ["Owned", "Owned · Ann, 1 free", "2 friends, 2 free", "Ben, none free"])
    expect(status.nth(2)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("menuitem", name="Select cards").click()
    expect(page.locator(".trow [data-pick]")).to_have_count(2)
    page.locator("#sel-all").click()
    expect(page.locator("#sel-count")).to_have_text("2 selected")
    page.locator("#sel-done").click()

    page.get_by_role("button", name="Grid").click()
    expect(page.locator(".tile.friend")).to_have_count(2)
    expect(page.locator(".tile .badge-friend")).to_have_count(3)
    expect(page.locator(".tile.friend .badge-friend").first).to_have_text("2 friends, 2 free")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


    page.locator("#search-input").press_sequentially(" friend:")
    expect(page.locator("#ac-dropdown")).to_contain_text("Ben")


# Where each part of a row stands, and the size of it.
PLACES = """row => {
  const at = (sel, size) => [...row.querySelectorAll(sel)].map(el => {
    const r = el.getBoundingClientRect(), top = row.getBoundingClientRect().top;
    return size ? [r.x, r.y - top, r.width, r.height] : [r.x, r.y - top];
  });
  return {height: row.getBoundingClientRect().height, name: at('.nm'), tags: at('.tag'),
          type: at('.u-phone, .c-type'), set: at('.u-set, .c-set'), price: at('.c-price a'),
          status: at('.c-status', true)};
}"""


@pytest.mark.parametrize("width", [390, 1280])
def test_a_friends_words_move_nothing_else_on_the_row(copied, open_friends, width):
    long_name = "Bartholomew Maximilian Featherstonehaugh " * 3
    friends = {"on": True}

    def answer(route):
        response = route.fetch()
        body = response.json()
        for row in body["rows"]:
            # Every row is foil, so each has a tag to stand somewhere.
            row["finish"] = "foil"
            if not friends["on"]:
                row.pop("friends", None)
            elif row.get("friends"):
                row["friends"] = [{**row["friends"][0], "name": long_name}]
        route.fulfill(response=response, json=body)

    page = open_friends("about:blank")
    page.set_viewport_size({"width": width, "height": 844})
    page.route("**/api/collection?*", answer)

    def places():
        page.goto("/collection?q=include%3Afriends")
        rows = page.locator(".trow[data-i]")
        expect(rows).to_have_count(4)
        page.evaluate("document.fonts.ready")
        return [rows.nth(i).evaluate(PLACES) for i in range(4)]

    with_words = places()
    # Krenko is yours and a friend's, Opt only friends': both say the name, cut short.
    said = page.locator(
        ".trow[data-i] .friendsays:visible")
    expect(said).to_have_count(3)
    for i in range(2):
        assert said.nth(i).evaluate(
            "el => { const box = el.closest('.under, .c-status');"
            " return box.scrollWidth > box.clientWidth; }")
    if width >= 1024:
        expect(page.locator(".trow[data-i] .c-status > span[title]").first).to_have_attribute(
            "title", f"Owned · {long_name}, 1 free")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    friends["on"] = False
    without = places()
    expect(page.locator(".friendsays")).to_have_count(0)
    assert with_words == without

