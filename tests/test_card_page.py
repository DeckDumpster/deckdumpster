"""The card page: which printing a link opens on, and what tapping another does.

The real page in Chromium, its API answered by the real handler over a seeded
database, as `test_box_controls_page.py` does.

To run: uv run pytest tests/test_card_page.py -v
"""

import json
import re
import sqlite3

import pytest
from playwright.sync_api import expect

from tests.test_box_controls_page import ORIGIN, browser, page  # noqa: F401
from tests.test_boxes import call, db_path, make, query  # noqa: F401
from tests.viewport import resize


@pytest.fixture
def two_printings(db_path):  # noqa: F811
    """Lightning Bolt as TST #1 (owned) at $5 and a second printing, TS2 #7, at $1."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    [name, oracle_id] = conn.execute(
        "SELECT c.name, c.oracle_id FROM cards c JOIN printings p USING (oracle_id) "
        "WHERE p.set_code = 'tst' AND p.collector_number = '1'").fetchone()
    conn.execute("INSERT INTO sets (set_code, set_name, released_at) VALUES ('ts2', 'Test Two', '2020-01-01')")
    conn.execute(
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes, card_name) "
        "VALUES ('second', ?, 'ts2', '7', 'common', '[\"nonfoil\"]', ?)", (oracle_id, name))
    # A printing with no nonfoil finish is priced as a foil.
    conn.execute("UPDATE printings SET finishes = '[\"nonfoil\"]' WHERE set_code = 'tst' AND collector_number = '1'")
    for set_code, cn, price in (("tst", "1", 5), ("ts2", "7", 1)):
        for table in ("prices", "latest_prices"):
            conn.execute(
                f"INSERT INTO {table} (set_code, collector_number, source, price_type, price, observed_at) "
                "VALUES (?, ?, 'tcgplayer', 'normal', ?, '2026-12-01')", (set_code, cn, price))
    conn.commit()
    conn.close()
    return name


def _in_view(page):  # noqa: F811
    return page.locator('.prow[aria-selected="true"]')


def test_a_printing_link_opens_on_it_and_tapping_another_replaces_the_address(page, two_printings):  # noqa: F811
    page.goto(f"{ORIGIN}/collection")
    page.goto(f"{ORIGIN}/card/tst/1")
    expect(_in_view(page)).to_contain_text("TST")
    page.get_by_role("button", name="Other printings…").click()

    page.locator(".prow", has_text="Test Two").click()

    expect(page).to_have_url(f"{ORIGIN}/card/ts2/7")
    expect(page.locator(".hero .pset")).to_have_text("Test Two")
    expect(page.locator('.hero [data-act="buy"]')).to_contain_text("$1.00")
    expect(page.locator("#pstats")).to_contain_text("TS2")
    page.reload()
    expect(page.locator(".hero .pset")).to_have_text("Test Two")
    page.go_back()
    expect(page).to_have_url(f"{ORIGIN}/collection")


def test_a_name_link_opens_on_the_printing_you_have_most_of(page, two_printings):  # noqa: F811
    page.goto(f"{ORIGIN}/card/{two_printings}")

    expect(_in_view(page)).to_contain_text("TST")
    expect(page.locator("#cstats")).to_contain_text("printing")


def _numbers(page):  # noqa: F811
    return page.locator("#copies .prow .setmark").evaluate_all("els => els.map(e => e.textContent.split(' ').pop().trim())")


def test_your_printings_are_the_links_first_then_by_copies_then_value_and_stay_put(page, db_path, two_printings):  # noqa: F811
    conn = sqlite3.connect(db_path)
    for number, price in (("8", 90), ("9", 2)):
        conn.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes, card_name) "
            "SELECT ?, oracle_id, set_code, ?, rarity, finishes, card_name FROM printings WHERE printing_id = 'second'",
            (f"p{number}", number))
        for table in ("prices", "latest_prices"):
            conn.execute(
                f"INSERT INTO {table} (set_code, collector_number, source, price_type, price, observed_at) "
                "VALUES ('ts2', ?, 'tcgplayer', 'normal', ?, '2026-12-01')", (number, price))
    conn.commit()
    conn.close()
    for printing_id, qty in (("second", 4), ("p9", 1), ("p8", 1)):
        status, out = call(db_path, "POST", "/api/collection",
                           {"printing_id": printing_id, "finish": "nonfoil", "qty": qty})
        assert status == 200, out

    page.goto(f"{ORIGIN}/card/tst/1")
    expect(page.locator("#copies .prow")).to_have_count(4)
    assert _numbers(page) == ["1", "7", "8", "9"]

    page.locator("#copies .prow").last.click()
    expect(page).to_have_url(f"{ORIGIN}/card/ts2/9")
    assert _numbers(page) == ["1", "7", "8", "9"]

    page.goto(f"{ORIGIN}/card/{two_printings}")
    expect(page.locator("#copies .prow")).to_have_count(4)
    assert _numbers(page) == ["7", "1", "8", "9"]
    expect(_in_view(page)).to_contain_text("Test Two")

    # The condition starts past the picture on a wide screen, and a phone drops the indent.
    def _measure():
        expect(page.locator("#copies .copyrow .cond").first).to_be_visible()
        expect(page.locator("#copies .prow .frame").first).to_be_visible()
        return page.evaluate("""() => {
            const cond = document.querySelector('#copies .copyrow .cond').getBoundingClientRect();
            const picture = document.querySelector('#copies .prow .frame').getBoundingClientRect();
            return {cond: cond.x, picture: picture.x, pictureRight: picture.right};
        }""")

    wide = _measure()
    assert wide["cond"] > wide["pictureRight"]
    # card-detail.js redraws #copies on phone.addEventListener('change', render); wait for that frame.
    resize(page, 390, 844)
    phone = _measure()
    assert phone["cond"] == phone["picture"]


def test_a_card_you_have_none_of_lists_every_printing_cheapest_first(page, db_path, two_printings):  # noqa: F811
    for copy in query(db_path, "SELECT id FROM collection"):
        status, out = call(db_path, "DELETE", f"/api/collection/{copy['id']}?confirm=true")
        assert status == 200, out

    page.goto(f"{ORIGIN}/card/{two_printings}")

    expect(page.locator("#prrows .prow")).to_have_count(2)
    assert page.locator("#prrows .prow .price").all_inner_texts() == ["$1.00", "$5.00"]
    expect(_in_view(page)).to_contain_text("Test Two")
    expect(page.locator("#yours")).to_be_hidden()
    expect(page.locator('.hero [data-act="buy"]')).to_have_class(re.compile("btn-primary"))


def test_the_cubes_that_call_for_the_card_are_listed(page, db_path, two_printings):  # noqa: F811
    cube = make(db_path, "cubes", "Legacy")
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO cube_lines (cube_id, oracle_id, qty, printing_id) "
                 "SELECT ?, oracle_id, 2, 'second' FROM printings WHERE printing_id = 'second'", (cube,))
    conn.commit()
    conn.close()

    page.goto(f"{ORIGIN}/card/tst/1")

    row = page.locator("#lists .lrow")
    expect(row).to_contain_text("Legacy")
    expect(row).to_contain_text("wants 2 · prefers TS2 #7 · holds none")


def test_a_phone_holds_the_header_actions_in_the_menu_and_does_not_scroll_sideways(page, two_printings):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{ORIGIN}/card/tst/1")
    expect(page.locator("#add")).to_be_hidden()

    page.locator("#more").click()

    for name in ("Add a copy…", "Find in collection", "Open on Scryfall"):
        expect(page.get_by_role("menuitem", name=name)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


@pytest.mark.parametrize("width", [1280, 390])
def test_each_copy_says_when_it_landed_and_from_where_oldest_first(page, db_path, two_printings, width):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("DELETE FROM status_log")
    conn.execute("DELETE FROM collection")
    conn.execute("INSERT INTO batches (id, batch_uuid, name, created_at) VALUES (152, 'u', 'The List binder', '2026-10-05T12:00:00Z')")
    conn.execute("INSERT INTO orders (id, seller_name, order_date, created_at) VALUES (116, 'Casket', '2026-09-01', '2026-09-01T12:00:00Z')")
    # id, status, acquired_at, order, batch
    for row in ((1, "owned", "2026-10-05T12:00:00Z", None, 152), (2, "owned", "2026-03-13T12:00:00Z", None, None),
                (3, "ordered", "2026-09-01T12:00:00Z", 116, None), (4, "owned", "2026-09-01T12:00:00Z", 116, None)):
        conn.execute(
            "INSERT INTO collection (id, printing_id, finish, status, acquired_at, order_id, batch_id, source) "
            "SELECT ?, printing_id, 'nonfoil', ?, ?, ?, ?, 'manual' FROM printings WHERE set_code = 'tst' AND collector_number = '1'", row)
    # Copy 4 was received later than it was ordered.
    conn.execute("INSERT INTO status_log (collection_id, from_status, to_status, changed_at) "
                 "VALUES (4, 'ordered', 'owned', '2026-11-20T12:00:00Z')")
    conn.commit()
    conn.close()
    page.set_viewport_size({"width": width, "height": 844})
    page.goto(f"{ORIGIN}/card/tst/1")

    rows = page.locator("#copies .copyrow")
    expect(rows).to_have_count(4)
    assert rows.evaluate_all("els => els.map(e => e.dataset.c)") == ["2", "1", "4", "3"]
    assert rows.locator(".landed").evaluate_all("els => els.map(e => e.textContent)") == [
        "2026-03-13", "2026-10-05", "2026-11-20", "—"]
    expect(rows.first.locator(".landed")).to_be_visible()
    expect(rows.first.locator(".cond")).to_be_visible()
    boxes = rows.evaluate_all("""els => els.map(e => {
        const landed = e.querySelector('.landed').getBoundingClientRect();
        const cond = e.querySelector('.cond').getBoundingClientRect();
        return {x: landed.x, y: landed.y, condBottom: cond.bottom};
    })""")
    assert len({b["x"] for b in boxes}) == 1
    # One line a row on every width: Landed is a column, From waits in the panel.
    assert boxes[0]["y"] < boxes[0]["condBottom"]
    assert page.evaluate("document.documentElement.scrollWidth") <= width

    facts = page.locator(".copypanel .pfacts")
    for index, (text, href) in enumerate([("Import", None), ("The List binder", "/batches/152"),
                                          ("Order #116", "/orders/116"), ("Order #116", "/orders/116")]):
        rows.nth(index).locator(".cond").click()
        expect(facts).to_contain_text(text)
        if href:
            expect(facts.get_by_role("link", name=text)).to_have_attribute("href", href)


def test_a_selected_copy_opens_a_panel_that_escape_and_close_clear(page, db_path, two_printings):  # noqa: F811
    page.goto(f"{ORIGIN}/card/tst/1")
    row = page.locator("#copies .copyrow").first
    assert page.locator("#name .mv").count() == 0
    expect(page.locator(".copypanel")).to_have_count(0)
    row.locator(".cond").click()
    expect(row).to_have_attribute("aria-selected", "true")
    expect(page.locator("#hero .copypanel")).to_have_count(1)
    page.keyboard.press("Escape")
    expect(page.locator(".copypanel")).to_have_count(0)
    expect(page.locator("#copies .copyrow").first).to_have_attribute("aria-selected", "false")
    page.locator("#copies .copyrow").first.locator(".cond").click()
    page.locator("[data-panel-close]").click()
    expect(page.locator(".copypanel")).to_have_count(0)


def test_flipping_shows_each_faces_own_stats_on_the_page_and_in_the_modal(page, db_path, two_printings):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE cards SET name = 'Siege // Walker', type_line = 'Battle // Planeswalker' "
                 "WHERE name = ?", (two_printings,))
    conn.execute("UPDATE printings SET layout = 'transform', image_uri = 'https://img.test/front/a.jpg', "
                 "defense = '5', face1_loyalty = '3'")
    conn.commit()
    conn.close()

    def both_faces(face_text, flip):
        expect(face_text).to_contain_text("Defense 5")
        expect(face_text).not_to_contain_text("Loyalty")
        flip.click()
        expect(face_text).to_contain_text("Loyalty 3")
        expect(face_text).not_to_contain_text("Defense")

    page.goto(f"{ORIGIN}/card/tst/1")
    both_faces(page.locator("#type"), page.locator('.hero [data-act="flip"]'))

    page.goto(f"{ORIGIN}/collection")
    page.locator("#vtbody .trow .nm", has_text="Siege").first.click()
    sheet = page.locator(".cardsheet")
    both_faces(sheet.locator(".oracle"), sheet.locator('[data-act="flip"]'))


ROOM = "(You may cast either half.)"
TWO_SPELLS = {
    "adventure": ("{W} // {1}{W}", [("Bofur", "{W}", "Legendary Creature — Dwarf", "Lifelink"),
                                    ("Concerted Care", "{1}{W}", "Instant — Adventure", "Gain hexproof.")]),
    "prepare": ("{1}{W}{B} // {1}{W}", [("Abigale", "{1}{W}{B}", "Creature — Bird", "Flying"),
                                        ("Heroic Stanza", "{1}{W}", "Sorcery", "Put a counter.")]),
    "split": ("{U} // {4}{U}", [("Fire", "{U}", "Instant", "Two damage."), ("Ice", "{4}{U}", "Sorcery", "Tap it.")]),
    "room": ("{U} // {4}{U}", [("Bottomless Pool", "{U}", "Enchantment — Room", f"Return it.\n{ROOM}"),
                               ("Locker Room", "{4}{U}", "Enchantment — Room", f"Draw a card.\n{ROOM}")]),
}


def _print_as(db_path, name, layout, cost, parts, **stats):  # noqa: F811
    faces = [dict(zip(("name", "mana_cost", "type_line", "oracle_text"), part)) for part in parts]
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE cards SET name = ?, type_line = ?, mana_cost = ?, oracle_text = ? WHERE name = ?",
                 (*(" // ".join(f[k] for f in faces) for k in ("name", "type_line")), cost, faces[0]["oracle_text"], name))
    conn.execute("UPDATE printings SET layout = ?, raw_json = ?, flavor_text = 'Said once.', image_uri = 'https://img.test/front/a.jpg' "
                 "WHERE oracle_id = (SELECT oracle_id FROM cards WHERE name = ?)",
                 (layout, json.dumps({"card_faces": faces}), " // ".join(f["name"] for f in faces)))
    for column, value in stats.items():
        conn.execute(f"UPDATE printings SET {column} = ?", (value,))
    conn.commit()
    conn.close()


@pytest.mark.parametrize("kind", TWO_SPELLS)
def test_a_cards_two_spells_are_told_apart_on_the_page_and_in_the_modal(page, db_path, two_printings, kind):  # noqa: F811
    cost, parts = TWO_SPELLS[kind]
    equal = kind in ("split", "room")
    _print_as(db_path, two_printings, "split" if equal else kind, cost, parts)
    names, types = [p[0] for p in parts], list(dict.fromkeys(p[2] for p in parts))

    def told(title, type_line, oracle):
        expect(oracle.locator(".spell .sname")).to_have_text(names if equal else names[1:])
        expect(oracle.locator(".spell .stype")).to_have_text([p[2] for p in parts][0 if equal else 1:])
        assert oracle.locator(".spell .cost").evaluate_all("els => els.map(e => e.getAttribute('aria-label'))") == \
            [p[1] for p in parts][0 if equal else 1:]
        expect(title).to_contain_text(" // ".join(names) if equal else names[0])
        assert (names[1] in title.inner_text()) == equal
        costs = title.locator(".cost").evaluate_all("els => els.map(e => [e.getAttribute('aria-label'), e.children.length])")
        assert costs == [[p[1], p[1].count("{")] for p in (parts if equal else parts[:1])]
        assert type_line.inner_text().split(" · ")[0] == (" // ".join(types) if equal else types[0])
        text = oracle.inner_text()
        assert all(text.count(p[3].split("\n")[0]) == 1 for p in parts)
        assert text.count(ROOM) == (kind == "room")
        assert "//" not in text

    page.goto(f"{ORIGIN}/card/tst/1")
    told(page.locator("#name"), page.locator("#type"), page.locator("#oracle"))

    page.goto(f"{ORIGIN}/collection")
    page.locator("#vtbody .trow .nm", has_text=names[0]).first.click()
    sheet = page.locator(".cardsheet")
    told(sheet.locator(".ctitle"), sheet.locator(".ctype"), sheet.locator(".oracle"))


def test_a_flip_card_turns_its_one_image_over_and_shows_the_other_half(page, db_path, two_printings):  # noqa: F811
    _print_as(db_path, two_printings, "flip", "{3}{R}", [
        ("Akki Lavarunner", "{3}{R}", "Creature — Goblin Warrior", "Haste"),
        ("Tok-Tok", "", "Legendary Creature — Goblin Shaman", "Protection from red")],
        power="1", toughness="1", face1_power="2", face1_toughness="2")

    def turns(root, name, type_line, oracle, stats):
        expect(name).to_contain_text("Akki Lavarunner")
        expect(stats).to_contain_text("1/1")
        root.locator('[data-act="flip"]').click()
        expect(name).to_contain_text("Tok-Tok")
        expect(type_line).to_contain_text("Goblin Shaman")
        expect(oracle).to_contain_text("Protection from red")
        expect(stats).to_contain_text("2/2")
        image = root.locator(".frame img").first
        assert "/front/" in image.get_attribute("src")
        assert image.evaluate("e => getComputedStyle(e).transform").startswith("matrix(-1")

    page.goto(f"{ORIGIN}/card/tst/1")
    turns(page.locator(".hero"), page.locator("#name"), page.locator("#type"), page.locator("#oracle"), page.locator("#type"))

    page.goto(f"{ORIGIN}/collection")
    page.locator("#vtbody .trow .nm", has_text="Akki").first.click()
    sheet = page.locator(".cardsheet")
    turns(sheet, sheet.locator(".ctitle"), sheet.locator(".ctype"), sheet.locator(".oracle"), sheet.locator(".pt"))


@pytest.mark.parametrize("finish, drawn", [("foil", ["foil-fx"]), ("etched", ["etched-fx"]), ("nonfoil", [])])
def test_the_card_page_shows_the_finish_of_the_copy_in_view(page, two_printings, db_path, finish, drawn):  # noqa: F811
    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE collection SET finish = ?", (finish,))
    conn.commit()
    conn.close()
    page.goto(f"{ORIGIN}/card/tst/1")
    effect = "e => [...e.classList].filter(c => c.endsWith('-fx'))"
    image = page.locator("#hero .frame")
    assert image.evaluate(effect) == []
    # Its row stands for all its copies, which share the finish.
    assert page.locator('.prow[aria-selected="true"] .frame').evaluate(effect) == drawn

    page.locator("#copies .copyrow").first.click()
    expect(page.locator(".copypanel")).to_be_visible()

    assert image.evaluate(effect) == drawn


FOUR = {"tcgplayer_normal": 10, "cardkingdom_buylist_normal": 6, "tcgplayer_foil": 90, "cardkingdom_buylist_foil": 60}
NAMES = {"tcgplayer_normal": "TCGplayer market", "cardkingdom_buylist_normal": "Card Kingdom buys at",
         "tcgplayer_foil": "TCGplayer foil", "cardkingdom_buylist_foil": "Card Kingdom buys foil at"}


@pytest.fixture
def priced(page, two_printings, db_path):  # noqa: F811
    """Opens a printing whose history has the given series; the owned copy is tst #1."""
    def open_(series=FOUR, finish="nonfoil", sources="tcg,ck", path="/card/tst/1"):
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE collection SET finish = ?", (finish,))
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('price_sources', ?)", (sources,))
        conn.commit()
        conn.close()
        page.route("**/api/price-history/**", lambda route: route.fulfill(json={
            key: [{"date": "2026-08-01", "price": top}, {"date": "2026-12-01", "price": top - 1}]
            for key, top in series.items()}))
        page.goto(f"{ORIGIN}{path}")
        page.locator(".pricebox .serieskey").wait_for()
        return page
    return open_


def _drawn(page):  # noqa: F811
    """The series in the chart's table, and the highest figure on its axis."""
    names = page.locator(".pricebox thead th").evaluate_all("ths => ths.slice(1).map(t => t.textContent)")
    axis = page.locator(".chart .axis text").evaluate_all(
        "ts => Math.max(...ts.map(t => t.textContent).filter(t => t[0] === '$').map(t => +t.slice(1)))")
    return names, axis


@pytest.mark.parametrize("finish, sources, shown, axis", [
    ("nonfoil", "tcg,ck", ["tcgplayer_normal", "cardkingdom_buylist_normal"], 10),
    ("foil", "tcg,ck", ["tcgplayer_foil", "cardkingdom_buylist_foil"], 100),
    ("etched", "tcg,ck", ["tcgplayer_foil", "cardkingdom_buylist_foil"], 100),
    ("nonfoil", "tcg", ["tcgplayer_normal"], 10),
    ("nonfoil", "ck", ["cardkingdom_buylist_normal"], 6),
])
def test_the_chart_draws_your_copies_finish_from_the_stores_you_price_by(priced, finish, sources, shown, axis):
    page = priced(finish=finish, sources=sources)
    assert _drawn(page) == ([NAMES[k] for k in shown], axis)
    assert "No " not in page.locator(".serieskey").inner_text()

    page.get_by_role("button", name="All prices").click()
    assert _drawn(page) == (list(NAMES.values()), 100)
    expect(page.get_by_role("button", name="All prices")).to_be_focused()
    page.get_by_role("button", name="Mine").click()
    assert _drawn(page)[0] == [NAMES[k] for k in shown]


def test_a_printing_you_own_no_copy_of_draws_every_finish_and_has_no_mine(priced):
    page = priced(path="/card/ts2/7")
    assert _drawn(page)[0] == list(NAMES.values())
    assert page.locator(".cs-which").count() == 0


def test_a_finish_with_no_history_draws_no_line_and_offers_all_prices(priced):
    page = priced(series={k: v for k, v in FOUR.items() if k.endswith("normal")}, finish="foil")
    expect(page.locator(".serieskey > span")).to_have_text(["No foil prices for this printing"])
    assert page.locator(".pricebox svg, .pricebox table").count() == 0
    page.get_by_role("button", name="All prices").click()
    assert _drawn(page)[0] == [NAMES["tcgplayer_normal"], NAMES["cardkingdom_buylist_normal"]]


def test_all_prices_is_offered_only_when_it_adds_a_line(priced):
    page = priced(series={k: v for k, v in FOUR.items() if k.endswith("normal")})
    assert len(_drawn(page)[0]) == 2
    assert page.locator(".cs-which").count() == 0


@pytest.mark.parametrize("series, sources, said", [
    (["tcgplayer_normal"], "tcg,ck", "No Card Kingdom prices for this printing"),
    (["tcgplayer_normal"], "tcg", None),
    (["tcgplayer_normal", "cardkingdom_buylist_foil"], "tcg,ck", "No Card Kingdom non-foil prices for this printing"),
    (["tcgplayer_foil"], "tcg", "No non-foil prices for this printing"),
])
def test_only_a_store_you_price_by_is_said_to_have_no_prices(priced, series, sources, said):
    page = priced(series={k: FOUR[k] for k in series}, sources=sources)
    text = page.locator(".serieskey").inner_text()
    assert (said in text) if said else ("No " not in text)


def test_the_range_keeps_to_the_lines_shown(priced):
    page = priced()
    page.locator(".cs-range [data-r='3M']").click()
    assert len(_drawn(page)[0]) == 2
    expect(page.locator(".cs-range [data-r='3M']")).to_have_attribute("aria-pressed", "true")
