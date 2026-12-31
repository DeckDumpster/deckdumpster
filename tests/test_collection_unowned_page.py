"""Searches that include unowned cards answer in two statements.

The first finds the page's printings, joining only what the search and the sort
read; the second makes every lookup a row shows, for those printings alone. The
answers have to be those of the one statement that did both: the second
statement without its restriction to the page, ordered by every sort key.

A result too large to sort whole is found another way (`WALK_ABOVE`): the rows
with no copy are read off an index in the sort's order. Its answers have to be
the same, and what it reads must not grow with the result.

To run: uv run pytest tests/test_collection_unowned_page.py -v
"""

import json
import re
import sqlite3

import pytest

from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import (
    Card,
    CardRepository,
    Printing,
    PrintingRepository,
    Set,
    SetRepository,
)
from mtg_collector.db.schema import init_db, refresh_latest_prices
from mtg_collector.routes import collection
from mtg_collector.routes.collection import collection_list
from tests.test_collection_cursor import SORTS, tied_db  # noqa: F401 -- a fixture
from tests.test_collection_sort_plan import _RecordingConnection

_PAGE_ONLY = " AND p.printing_id IN (SELECT value FROM json_each(?))"

# A search of each shape, and shared-link card lists: cards owned (with several
# copies, in both finishes) and not.
_LIST = ",".join(f"{s}:{n}" for s in ("aaa", "bbb") for n in (1, 2, 3, 4, 6, 8))
QUERIES = [
    {"q": "is:unowned"},
    {"q": "card is:unowned"},
    {"q": "t:instant is:unowned"},
    {"q": "s:BBB is:unowned"},
    {"q": "is:unowned or r:rare"},
    {"cards": _LIST},
    {"cards": _LIST, "q": "t:artifact"},
]


def _ask(db, **params):
    """(body, [(sql, params)] of the statements that read printings)."""
    conn = _RecordingConnection(db)
    reply = collection_list(lambda: conn, {k: [str(v)] for k, v in params.items()})
    conn.really_close()
    assert reply.status == 200, reply.obj
    return reply.obj, [s for s in conn.statements if "FROM printings p" in s[0]]


def _page_statements(statements):
    """(the one that finds the page, the one that reads its rows)."""
    find = next(s for s in statements if " LIMIT ? OFFSET ?" in s[0])
    show = next(s for s in statements if _PAGE_ONLY in s[0] and s is not find)
    return find, show


def _in_one_statement(db, statement, params, order):
    """Every row of the result, joined and sorted whole."""
    assert _PAGE_ONLY in statement
    keys = sorted(set(re.findall(r"AS (_k\d+)", statement)), key=lambda k: int(k[2:]))
    direction = "DESC" if order == "desc" else "ASC"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        statement.replace(_PAGE_ONLY, "")
        + " ORDER BY " + ", ".join(f"{k} {direction}" for k in keys),
        params[:-1],
    ).fetchall()
    conn.close()
    return rows


def _shown(row):
    """The columns of a row that the copies and the price joins decide."""
    price = row["tcg_price"]
    return (row["printing_id"], row["finish"], row["condition"], row["qty"],
            None if price is None else str(price))


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", SORTS)
@pytest.mark.parametrize("query", QUERIES, ids=str)
def test_rows_order_totals_and_next_page_are_the_one_statement_answers(tied_db, query, sort, order):  # noqa: F811
    ask = {**query, "sort": sort, "order": order, "limit": 3}
    first, statements = _ask(tied_db, **ask)
    whole = _in_one_statement(tied_db, *_page_statements(statements)[1], order)

    assert [_shown(r) for r in first["rows"]] == [_shown(r) for r in whole[:3]]
    assert first["total"] == len(whole)
    assert first["total_qty"] == sum(r["qty"] for r in whole)
    assert first["total_value"] == pytest.approx(
        sum(float(r["tcg_price"] or 0) * r["qty"] for r in whole))

    by_offset, _ = _ask(tied_db, **ask, offset=3)
    assert [_shown(r) for r in by_offset["rows"]] == [_shown(r) for r in whole[3:6]]
    # Only where no row has a copy: a cursor's seek on a copy's column can leave
    # an owned row some of its copies, which an offset does not.
    if first["next_cursor"] and not any(r["qty"] for r in whole):
        by_cursor, _ = _ask(tied_db, **ask, cursor=first["next_cursor"])
        assert by_cursor["rows"] == by_offset["rows"]


def _joined(sql):
    return set(re.findall(r"(?:FROM|JOIN) (\w+) ", sql.split("WHERE ", 1)[0]))


@pytest.mark.parametrize("q,sort,read", [
    ("is:unowned", "date_added", set()),
    ("is:unowned", "name", set()),
    ("is:unowned", "location", set()),
    ("is:unowned", "cmc", {"cards"}),
    ("is:unowned", "price", set()),
    ("t:instant is:unowned", "date_added", {"cards"}),
    ("s:bbb is:unowned", "price", set()),
])
def test_only_the_returned_rows_get_lookups_the_search_and_sort_do_not_need(tied_db, q, sort, read):  # noqa: F811
    body, statements = _ask(tied_db, q=q, sort=sort, limit=2)
    (find, _), (show, show_params) = _page_statements(statements)
    assert _joined(find) == {"printings", "collection"} | read, find
    assert " LIMIT ? OFFSET ?" in find
    assert _PAGE_ONLY in show
    assert json.loads(show_params[-1]) == [r["printing_id"] for r in body["rows"]]


def test_a_name_search_does_not_read_every_printing(tied_db):  # noqa: F811
    _, statements = _ask(tied_db, q="card is:unowned", sort="date_added", limit=2)
    conn = sqlite3.connect(tied_db)
    for sql, params in statements:
        plan = [r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
        assert not [s for s in plan if re.match(r"SCAN (p|printings)\b", s)], plan
    conn.close()


# ── A result too large to sort whole ──

_ON = {"include_unowned": "setting"}
BROAD = [
    {"q": "is:unowned"},
    {"q": "card is:unowned"},
    {"q": "t:instant is:unowned"},
    {"q": "is:unowned price>=1"},
    {"q": "is:unowned price>1 price<3"},
    {"q": "is:unowned -price>1"},
    {**_ON, "q": "price>1"},
    {"q": "is:unowned -is:wanted"},
    {"q": "is:unowned or r:rare"},
    {**_ON, "q": "mv>=0"},
    {**_ON, "q": "mv>=0", "owned_first": "1"},
    {**_ON, "q": "t:instant"},
    {**_ON, "q": "t:instant", "owned_first": "1", "expand": "copies"},
]


@pytest.fixture
def mixed_db(tied_db):  # noqa: F811
    """`tied_db` with the setting on, and Card Kingdom and foil prices that
    disagree with TCGplayer's, so each price order is its own."""
    conn = sqlite3.connect(tied_db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('include_unowned', '1')")
    for n in range(1, 9):
        for source, price_type, price in (
            ("cardkingdom", "normal", n % 4), ("cardkingdom", "buylist_normal", (n + 1) % 3),
            ("cardkingdom", "foil", 9 - n), ("tcgplayer", "foil", n % 2),
        ):
            if n % 3 and not (price_type == "buylist_normal" and n % 2):
                conn.execute(
                    "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
                    "VALUES ('aaa', ?, ?, ?, ?, '2025-01-01')", (str(n), source, price_type, price))
    refresh_latest_prices(conn)
    conn.commit()
    conn.close()
    return tied_db


def _answers(db, monkeypatch, walk_above, ask):
    """A first page, an offset window and a cursor walk to the end."""
    monkeypatch.setattr(collection, "WALK_ABOVE", walk_above)
    first, _ = _ask(db, **ask, limit=3)
    bodies = [first, _ask(db, **ask, limit=3, offset=4)[0]]
    cursor = first["next_cursor"]
    while cursor:
        bodies.append(_ask(db, **ask, limit=2, cursor=cursor)[0])
        cursor = bodies[-1]["next_cursor"]
        assert len(bodies) < 60
    for body in bodies:
        body.pop("next_cursor")
    return bodies


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", SORTS + ["added"])
@pytest.mark.parametrize("query", BROAD, ids=str)
def test_a_walked_result_is_the_sorted_one(mixed_db, monkeypatch, query, sort, order):
    ask = {**query, "sort": sort, "order": order}
    sorted_whole = _answers(mixed_db, monkeypatch, 10**9, ask)
    assert _answers(mixed_db, monkeypatch, 0, ask) == sorted_whole


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", ["price", "tcg_price", "ck_price"])
def test_a_walked_price_order_follows_the_first_source(mixed_db, monkeypatch, sort, order):
    conn = sqlite3.connect(mixed_db)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', 'ck,tcg')")
    conn.commit()
    conn.close()
    ask = {**_ON, "q": "mv>=0", "sort": sort, "order": order}
    sorted_whole = _answers(mixed_db, monkeypatch, 10**9, ask)
    assert _answers(mixed_db, monkeypatch, 0, ask) == sorted_whole


def _catalogue(path, printings):
    """Unowned printings spread evenly over every value a sort orders by."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    init_db(conn)
    cards, rows = CardRepository(conn), PrintingRepository(conn)
    for s in range(4):
        SetRepository(conn).upsert(Set(set_code=f"s{s}", set_name=f"s{s}"))
    for n in range(printings):
        cards.upsert(Card(
            oracle_id=f"o{n}", name=f"Card {n:05}", cmc=n % 5,
            type_line=("Creature", "Instant")[n // 4 % 2], color_identity=[("R", "U")[n // 2 % 2]]))
        rows.upsert(Printing(
            printing_id=f"p{n:05}", oracle_id=f"o{n}", set_code=f"s{n % 4}",
            collector_number=str(n), rarity=("common", "rare")[n // 3 % 2], finishes=["nonfoil"]))
        if n % 3:
            conn.execute(
                "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
                "VALUES (?, ?, 'tcgplayer', 'normal', ?, '2025-01-01')", (f"s{n % 4}", str(n), n % 7))
    refresh_latest_prices(conn)
    conn.commit()
    conn.close()


@pytest.fixture(scope="module")
def catalogues(tmp_path_factory):
    """A tenant over a shared catalogue, as deployed, at one size and four times it."""
    made = []
    for printings in (500, 2000):
        root = tmp_path_factory.mktemp(f"cat{printings}")
        _catalogue(root / "shared.sqlite", printings)
        tenant = open_connection(str(root / "tenant.sqlite"), str(root / "shared.sqlite"))
        init_db(tenant)
        tenant.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('include_unowned', '1')")
        tenant.commit()
        tenant.close()
        made.append((root / "tenant.sqlite", root / "shared.sqlite"))
    return made


def _steps_to_find_a_page(tenant, shared, ask):
    """How much SQLite does in the statement that picks the page: its own
    instructions, counted in hundreds."""
    def connect():
        conn = _RecordingConnection(tenant)
        conn._conn.close()
        conn._conn = open_connection(str(tenant), str(shared))
        conn._conn.row_factory = sqlite3.Row
        return conn

    conn = connect()
    reply = collection_list(lambda: conn, {k: [str(v)] for k, v in ask.items()})
    conn.really_close()
    assert reply.status == 200 and len(reply.obj["rows"]) == 10, reply.obj
    sql, params = next(s for s in conn.statements if " LIMIT ? OFFSET ?" in s[0])
    conn = connect()
    steps = [0]

    def count():
        steps[0] += 1

    conn._conn.set_progress_handler(count, 100)
    conn.execute(sql, params).fetchall()
    conn.really_close()
    return steps[0]


@pytest.mark.parametrize("order", ["asc", "desc"])
@pytest.mark.parametrize("sort", SORTS)
@pytest.mark.parametrize("query", [
    {"q": "is:unowned"}, {"q": "t:creature is:unowned"}, {**_ON, "q": "mv>=0"},
], ids=str)
def test_a_page_of_a_broad_search_does_not_read_the_whole_result(catalogues, monkeypatch, query, sort, order):
    # A search on what it is sorted by has its matches in one stretch of the
    # order, and the walk passes everything before it.
    if (query["q"], sort) == ("t:creature is:unowned", "type"):
        pytest.skip("matches are one stretch of the type order")
    monkeypatch.setattr(collection, "WALK_ABOVE", 0)
    ask = {**query, "sort": sort, "order": order, "limit": 10}
    small, large = (_steps_to_find_a_page(*c, ask) for c in catalogues)
    # Four times the matches. Reading them all would take four times the steps.
    assert large <= small + 3, (small, large)


#: The count as one statement that groups every row of the result.
_GROUPED_COUNT = """SELECT COUNT(*) FROM (SELECT 1 FROM cards card
    CROSS JOIN printings p ON p.oracle_id = card.oracle_id
    LEFT JOIN collection c ON p.printing_id = c.printing_id AND +c.status IN ('owned', 'ordered')
    WHERE card.type_line LIKE '%Creature%'
    GROUP BY p.printing_id, c.finish, c.condition, c.status)"""


def test_the_count_of_a_broad_search_does_not_group_the_result(tmp_path):
    """Grouped rows are one printing's copies in one finish: a tenth of the
    printings are held, in two finishes, two copies of one of them."""
    shared, tenant = tmp_path / "shared.sqlite", tmp_path / "tenant.sqlite"
    _catalogue(shared, 2000)
    conn = open_connection(str(tenant), str(shared))
    init_db(conn)
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('include_unowned', '1')")
    conn.executemany(
        "INSERT INTO collection (printing_id, finish, condition, acquired_at, source, status, card_name) "
        "VALUES (?, ?, 'Near Mint', '2025-01-01', 'manual', 'owned', 'x')",
        [(f"p{n:05}", finish) for n in range(0, 2000, 10) for finish in ("nonfoil", "nonfoil", "foil")])
    conn.commit()
    conn.close()

    def connect():
        recording = _RecordingConnection(tenant)
        recording._conn.close()
        recording._conn = open_connection(str(tenant), str(shared))
        recording._conn.row_factory = sqlite3.Row
        return recording

    conn = connect()
    reply = collection_list(lambda: conn, {
        k: [v] for k, v in {**_ON, "q": "t:creature", "limit": "10"}.items()})
    conn.really_close()
    # The copy rows, which also give the sums, and the printings.
    counting = [s for s in conn.statements
                if "printings p" in s[0] and s[0].startswith("SELECT COUNT(*)")]
    assert len(counting) == 2, counting

    def steps(statements):
        conn, done = connect(), [0]

        def step():
            done[0] += 1

        conn._conn.set_progress_handler(step, 100)
        answers = [conn.execute(*s).fetchall()[0][0] for s in statements]
        conn.really_close()
        return done[0], answers

    sums, printings = sorted(counting, key=lambda s: "SUM(qty" not in s[0])
    grouped, (total,) = steps([(_GROUPED_COUNT, [])])
    unjoined, _ = steps([printings])
    assert reply.obj["total"] == total
    # The other statement is the sums', which a first page runs whatever counts.
    assert unjoined < grouped / 2, (unjoined, grouped)


@pytest.mark.parametrize("ask", [
    {"q": "is:unowned t:goblin r:rare price>1"},
    {"q": "is:unowned t:goblin id:r price>1"},
    {**_ON, "q": "t:goblin r:rare price>1"},
], ids=str)
def test_a_price_filter_counts_from_the_cards_to_each_price_by_its_key(catalogues, ask):
    tenant, shared = catalogues[0]
    conn = _RecordingConnection(tenant)
    conn._conn.close()
    conn._conn = open_connection(str(tenant), str(shared))
    conn._conn.row_factory = sqlite3.Row
    reply = collection_list(lambda: conn, {k: [v] for k, v in ask.items()})
    assert reply.status == 200, reply.obj
    count = next(s for s in conn.statements
                 if s[0].startswith("SELECT COUNT(*) FROM (SELECT 1"))
    assert_prices_are_read_last(
        [r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {count[0]}", count[1])])
    conn.really_close()


@pytest.mark.parametrize("source", ["tcg", "ck"])
def test_a_price_filter_and_its_negation_split_the_unowned_cards(mixed_db, source):
    """A card with no price is on the negated side."""
    conn = sqlite3.connect(mixed_db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', ?)",
                 (f"{source},{'ck' if source == 'tcg' else 'tcg'}",))
    conn.execute("DELETE FROM prices WHERE set_code = 'aaa' AND collector_number = '4'")
    refresh_latest_prices(conn)
    conn.commit()
    conn.close()

    def rows(q):
        return {r["printing_id"]: r[f"{source}_price"] for r in _ask(mixed_db, q=q)[0]["rows"]}

    every = rows("is:unowned")
    over = {p for p, price in every.items() if price is not None and float(price) >= 0}
    assert over and None in every.values()
    assert set(rows("is:unowned price>=0")) == over
    assert set(rows("is:unowned -price>=0")) == set(every) - over


@pytest.mark.parametrize("walk_above", [0, 10**9], ids=["walked", "sorted"])
@pytest.mark.parametrize("sort", ["price", "name"])
@pytest.mark.parametrize("ask", [
    {"q": "is:unowned price>5"},
    {"q": "is:unowned r:rare price>1"},
    {"q": "is:unowned r:mythic price>20"},
    {**_ON, "q": "r:rare price>1"},
], ids=str)
def test_a_broad_price_search_reads_each_price_from_its_printing(
        catalogues, monkeypatch, ask, sort, walk_above):
    """Where no row has a copy the count and the page start from the prices,
    but a walk by name keeps the name's index."""
    monkeypatch.setattr(collection, "WALK_ABOVE", walk_above)
    tenant, shared = catalogues[0]

    def connect():
        conn = _RecordingConnection(tenant)
        conn._conn.close()
        conn._conn = open_connection(str(tenant), str(shared))
        conn._conn.row_factory = sqlite3.Row
        return conn

    conn = connect()
    reply = collection_list(lambda: conn, {
        k: [v] for k, v in {**ask, "sort": sort, "limit": "10"}.items()})
    conn.really_close()
    assert reply.status == 200, reply.obj
    count = next(s for s in conn.statements
                 if s[0].startswith(("SELECT COUNT(*) FROM (SELECT 1", "SELECT COUNT(*) \n"))
                 and "printings p" in s[0])
    find = next(s for s in conn.statements if " LIMIT ? OFFSET ?" in s[0])
    conn = connect()
    plans = [[r[3] for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
             for sql, params in (count, find)]
    conn.really_close()
    for (sql, _), plan in zip((count, find), plans):
        # A copy's price alone is looked up.
        assert "CASE WHEN c.id IS NULL THEN p.price_tcg ELSE" in sql
    if ask.get("include_unowned"):
        return
    assert not [s for s, _ in (count, find) if "LEFT JOIN latest_prices" in s]
    walked_by_name = walk_above == 0 and sort == "name" and reply.obj["total"]
    for plan, index in zip(plans, (
            "idx_printings_price_tcg (price_tcg>?)",
            "idx_printings_card_name" if walked_by_name else "idx_printings_price_tcg (price_tcg>?)")):
        printings = [line for line in plan if re.match(r"(SEARCH|SCAN) (p|shared\.printings) ", line)]
        assert printings and index in printings[0], plan


def assert_prices_are_read_last(plan):
    """Cards, then their printings, then each printing's price by its whole key."""
    # A plan names a shared catalogue's table, or on older SQLite its alias.
    names = {"card": "cards", "shared.cards": "cards", "p": "printings",
             "shared.printings": "printings", "shared.latest_prices": "prices", "_tcg_q": "prices"}
    reads = [line for line in plan if line.split()[1] in names]
    assert [names[line.split()[1]] for line in reads[:3]] == ["cards", "printings", "prices"], plan
    assert "idx_printings_oracle" in reads[1], plan
    for line in reads[2:]:
        assert "(set_code=? AND collector_number=? AND source=? AND price_type=?)" in line, plan
    assert not [line for line in reads if "AUTOMATIC" in line], plan


def test_a_printing_cached_after_its_price_is_given_it(tmp_path):
    conn = sqlite3.connect(tmp_path / "c.sqlite")
    conn.row_factory = sqlite3.Row
    init_db(conn)
    conn.execute(
        "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
        "VALUES ('s0', '1', 'tcgplayer', 'normal', 2.5, '2025-01-01')")
    refresh_latest_prices(conn)
    CardRepository(conn).upsert(Card(oracle_id="o", name="Late"))
    SetRepository(conn).upsert(Set(set_code="s0", set_name="s0"))
    PrintingRepository(conn).upsert(Printing(
        printing_id="p", oracle_id="o", set_code="s0", collector_number="1", finishes=["nonfoil"]))
    assert conn.execute("SELECT price_tcg FROM printings").fetchone()[0] == 2.5
    conn.close()
