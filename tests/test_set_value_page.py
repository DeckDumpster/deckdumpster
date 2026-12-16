"""The Set value page: figures from known rows, driven the way a person drives it.

The real page, scripts and styles come through the real page handler, as in
`test_empty_state.py`; only the two reads the page makes are answered here.
"""

from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from tests.test_empty_state import browser  # noqa: F401
from tests.test_page_header import server  # noqa: F401

SETS = [
    {"set_code": "bbb", "set_name": "Beta Set", "set_type": "expansion", "released_at": "2025-06-01"},
    {"set_code": "aaa", "set_name": "Alpha Set", "set_type": "expansion", "released_at": "2024-02-09"},
]
LONG = "Red Dragon With A Very Long Name That Goes On For Many Words Indeed"


def _row(set_code, cn, name, rarity, colors, price, owned=0, **extra):
    return {
        "name": name, "set_code": set_code, "set_name": set_code.upper(), "collector_number": cn,
        "rarity": rarity, "colors": colors, "price": price, "finishes": '["nonfoil"]',
        "frame_effects": None, "border_color": "black", "full_art": 0, "promo": 0,
        "promo_types": None, "owned": owned, **extra,
    }


ROWS = [
    _row("aaa", "1", "Alpha Angel", "common", '["W"]', 0.05),
    _row("aaa", "2", "Blue Bear", "uncommon", '["U"]', 0.10, owned=2),
    _row("aaa", "3", "Green Gold Hydra", "rare", '["R","G"]', 1.00, frame_effects='["showcase"]'),
    _row("aaa", "4", "Green Elf", "mythic", '["G"]', 12.00, owned=1, border_color="borderless"),
    _row("aaa", "5", "Unpriced Relic", "rare", "[]", None),
    _row("bbb", "1", "Black Knight", "common", '["B"]', 0.40, promo=1),
    _row("bbb", "2", LONG, "mythic", '["R"]', 60.0, owned=3, frame_effects='["extendedart"]',
         full_art=1, promo_types='["boosterfun"]', finishes='["nonfoil","foil","etched"]'),
    # Full art alone is not "special".
    _row("bbb", "3", "Golem", "uncommon", "[]", 10.0, full_art=1),
    _row("bbb", "4", "Plain Merfolk", "common", '["U"]', 2.00),
    # Outside common to mythic: the page never counts it.
    _row("bbb", "5", "Guest", "special", '["U"]', 99.0),
]

BINS = ["$0–0.1", "$0.1–0.25", "$0.25–0.5", "$0.5–1", "$1–2",
        "$2–5", "$5–10", "$10–20", "$20–50", "$50+"]


class Site:
    """The page on the real server, its two reads answered from `rows`."""

    def __init__(self, page):
        self.page = page
        self.rows = ROWS
        self.requests = []
        self.held = None
        page.route("**/api/sets/index", lambda route: route.fulfill(json=SETS))
        page.route("**/api/set-value-data", self._answer)

    def _answer(self, route):
        self.requests.append(route.request.post_data_json)
        if self.held is not None:
            self.held.append(route)
        else:
            self.fulfil(route)

    def fulfil(self, route, rows=None):
        wanted = route.request.post_data_json["sets"]
        route.fulfill(json=[r for r in (rows or self.rows) if r["set_code"] in wanted])

    def open(self, query="?s=aaa&s=bbb"):
        self.page.goto("/set-value" + query)
        self.page.wait_for_selector("#stats .stat" if query else ".empty-state")

    def add_set(self, text):
        self.page.fill("#set-search", text)
        self.page.press("#set-search", "Enter")

    def fact(self, label):
        return self.page.locator("#stats .stat", has_text=label).locator(".v").inner_text()

    def printings(self):
        return int(self.fact("Printings"))

    def names(self):
        return self.page.locator("#top .trow .nm").all_inner_texts()

    def narrow(self, terms):
        self.page.fill("#q", terms)

    def button(self, group, name):
        self.page.get_by_role("group", name=group).get_by_role("button", name=name, exact=True).click()

    def table(self, split):
        """{series: [count per bin]} as the table view shows it."""
        self.button("Split by", split)
        self.button("Chart or table", "Table")
        heads = self.page.eval_on_selector_all("#chart thead th", "ths => ths.map(t => t.dataset.series)")
        cells = self.page.eval_on_selector_all(
            "#chart tbody tr", "rows => rows.map(r => [...r.cells].map(c => c.textContent.trim()))")
        assert [row[0] for row in cells] == BINS
        return {series: [int(row[i] or 0) for row in cells] for i, series in enumerate(heads) if i}

    def chart_counts(self):
        """Each bar's printing count, from the chart's own accessible names."""
        self.button("Chart or table", "Chart")
        labels = self.page.eval_on_selector_all(
            "#chart g.bin", "gs => gs.map(g => g.getAttribute('aria-label'))")
        return [int(label.split(": ")[1].split()[0]) for label in labels]

    def chart_segments(self):
        """The series colours each bar draws, baseline up."""
        self.button("Chart or table", "Chart")
        return self.page.eval_on_selector_all(
            "#chart g.bin",
            "gs => gs.map(g => [...g.querySelectorAll('[fill^=\\'var(--series-\\']')]"
            ".map(e => e.getAttribute('fill')))")


def _site(browser, server, **options):  # noqa: F811
    context = browser.new_context(base_url="http://%s:%d" % server.server_address, **options)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    # Counts the reads the page has finished, so a test can wait for one it must ignore.
    page.add_init_script("""
        window.answered = 0;
        const json = Response.prototype.json;
        Response.prototype.json = function () {
            return json.call(this).then(v => { setTimeout(() => window.answered++); return v; });
        };""")
    yield Site(page)
    context.close()
    assert errors == []


@pytest.fixture
def site(browser, server):  # noqa: F811
    yield from _site(browser, server, viewport={"width": 1152, "height": 800})


@pytest.fixture
def phone(browser, server):  # noqa: F811
    yield from _site(browser, server, viewport={"width": 390, "height": 844}, has_touch=True)


def test_picking_a_set_shows_its_figures_with_nothing_else_pressed(site):
    site.open("")
    assert site.page.locator("#set-search").is_visible()
    assert not site.page.locator("#stats").is_visible()
    site.page.fill("#set-search", "alp")
    assert site.page.locator("#sugg button").inner_text().split("\n")[-1].strip().endswith("2024")
    site.page.press("#set-search", "Enter")
    site.page.wait_for_selector("#chart g.bin")
    assert (site.printings(), len(site.names())) == (5, 4)
    assert site.requests == [{"sets": ["aaa"], "source": "tcgplayer", "price_type": "normal"}]


def test_a_set_is_found_by_its_code(site):
    site.open("")
    site.add_set("bbb")
    site.page.wait_for_selector("#chart g.bin")
    assert site.printings() == 4


def test_source_finish_and_removal_update_the_page_by_themselves(site):
    site.open()
    assert site.printings() == 9
    site.rows = [{**r, "price": 3.0} for r in ROWS]
    site.button("Price source", "CK buylist")
    site.page.wait_for_function("answered === 3")
    assert site.requests[-1] == {"sets": ["aaa", "bbb"], "source": "cardkingdom", "price_type": "normal"}
    assert site.fact("Median price") == "$3.00"
    site.rows = [{**r, "price": 7.0} for r in ROWS]
    site.button("Finish", "Foil")
    site.page.wait_for_function("answered === 4")
    assert site.requests[-1] == {"sets": ["aaa", "bbb"], "source": "cardkingdom", "price_type": "foil"}
    assert site.fact("Median price") == "$7.00"
    site.page.get_by_role("button", name="Remove Alpha Set").click()
    site.page.wait_for_function("answered === 5")
    assert site.requests[-1]["sets"] == ["bbb"]
    assert site.printings() == 4
    site.page.get_by_role("button", name="Remove Beta Set").click()
    site.page.wait_for_selector(".empty-state")
    assert not site.page.locator("#stats").is_visible()


def test_an_older_answer_arriving_last_does_not_replace_the_newer_figures(site):
    site.open()
    site.held = []
    with site.page.expect_request("**/api/set-value-data"):
        site.button("Price source", "CK buylist")
    with site.page.expect_request("**/api/set-value-data"):
        site.button("Finish", "Foil")
    older, newer = site.held
    site.fulfil(newer, [{**r, "price": 7.0} for r in ROWS])
    site.page.wait_for_function("answered === 3")
    site.fulfil(older, [{**r, "price": 3.0} for r in ROWS])
    site.page.wait_for_function("answered === 4")
    assert site.fact("Median price") == "$7.00"


def test_adding_a_set_shows_no_figures_until_its_answer_arrives(site):
    site.open("?s=aaa")
    site.held = []
    with site.page.expect_request("**/api/set-value-data"):
        site.add_set("bbb")
    assert not site.page.locator("#stats").is_visible()
    assert site.page.locator("#loading").is_visible()
    site.fulfil(site.held[0])
    site.page.wait_for_function("answered === 3")
    assert site.printings() == 9


def test_suggestions_put_the_code_then_the_name_start_then_the_main_set_first(site):
    def named(code, name, kind):
        return {"set_code": code, "set_name": name, "set_type": kind, "released_at": None}

    sets = [named("s01", "The Ori Vault", "expansion"), named("s02", "Oriole Tokens", "token"),
            named("s03", "Origins", "core"), named("ori", "Zed Promos", "promo")]
    site.page.route("**/api/sets/index", lambda route: route.fulfill(json=sets))
    site.open("")
    site.page.fill("#set-search", "ori")
    codes = site.page.eval_on_selector_all("#sugg button", "bs => bs.map(b => b.dataset.addset)")
    assert codes == ["ori", "s03", "s02", "s01"]


def test_pointing_at_a_bar_names_its_counts_by_series(site):
    site.open()
    site.page.locator("#chart [data-bin='7']").hover()
    tip = " ".join(site.page.locator("#tip").inner_text().split())
    assert tip == "$10–20 · 2 printings Alpha Set 1 Beta Set 1"


def test_past_eight_sets_the_series_colours_repeat(site):
    codes = [f"s{n:02d}" for n in range(9)]
    site.rows = [_row(c, "1", f"Card {c}", "rare", "[]", 1.5) for c in codes]
    site.open("?" + "&".join(f"s={c}" for c in codes))
    colours = site.page.eval_on_selector_all(
        "#legend i", "is => is.map(i => getComputedStyle(i).backgroundColor)")
    assert len(set(colours[:8])) == 8 and colours[8] == colours[0]


def test_the_switches_sit_in_the_set_row_and_the_dearest_title_has_none(site):
    site.open()
    for group in ("Price source", "Finish"):
        assert site.page.locator("#pick").get_by_role("group", name=group).count() == 1
    title = site.page.locator(".panel-title", has_text="Dearest")
    assert title.count() == 1
    assert title.get_by_role("button").count() == 0
    assert site.page.locator(".site nav a[aria-current=page]").inner_text() == "Sets"


@pytest.mark.parametrize("terms, expected", [
    ("is:owned", 3), ("is:unowned", 6), ("-is:owned", 6), ("is:special", 4), ("is:normal", 5),
    ("price>=1", 5), ("price<=1", 4), ("price>1", 4), ("price<1", 3), ("price=1", 1),
    ("r:r", 2), ("r:rm", 4), ("c:g", 1), ("c:m", 1), ("c:c", 2), ("c:wu", 3), ("s:bbb", 4),
    ("green", 2), ("green elf", 1),
    ("is:owned price>=1 r:m", 2), ("is:unowned s:bbb price<=1", 1), ("is:special c:m green", 1),
])
def test_a_search_term_narrows_as_typed(site, terms, expected):
    site.open()
    site.narrow(terms)
    assert site.printings() == expected


def test_the_box_lists_its_terms(site):
    site.open()
    site.page.get_by_role("button", name="Search terms").click()
    text = site.page.get_by_role("dialog").inner_text()
    for term in ("is:owned", "is:unowned", "is:special", "is:normal", "price>=1", "r:rm", "c:g", "s:"):
        assert term in text


def test_the_totals_and_values_are_right_and_follow_a_term(site):
    site.open()
    assert (site.printings(), site.fact("Median price")) == (9, "$2.00")  # the higher middle price
    assert "8 with a price" in site.page.locator("#stats").inner_text()
    assert site.page.locator(".tiers").get_attribute("aria-label") == (
        "Under $0.40 25%, $0.40–2 25%, $2–10 13%, $10+ 38%")
    header = site.page.locator(".phead .stats").inner_text()
    for fact in ("2 sets", "9 printings", "owned $192", "the rest $13.45"):
        assert fact in " ".join(header.split())
    site.narrow("s:aaa")
    header = " ".join(site.page.locator(".phead .stats").inner_text().split())
    assert (site.printings(), site.fact("Median price")) == (5, "$1.00")
    assert "owned $12.20" in header and "the rest $1.05" in header
    assert site.page.locator(".tiers").get_attribute("aria-label") == (
        "Under $0.40 50%, $0.40–2 25%, $2–10 0%, $10+ 25%")


def _bins(*at):
    counts = [0] * 10
    for i in at:
        counts[i] += 1
    return counts


@pytest.mark.parametrize("split, series", [
    ("None", {"all": _bins(0, 1, 2, 4, 5, 7, 7, 9)}),
    ("Set", {"aaa": _bins(0, 1, 4, 7), "bbb": _bins(2, 5, 7, 9)}),
    ("Rarity", {"common": _bins(0, 2, 5), "uncommon": _bins(1, 7), "rare": _bins(4),
                "mythic": _bins(7, 9)}),
    ("Colour", {"W": _bins(0), "U": _bins(1, 5), "B": _bins(2), "R": _bins(9), "G": _bins(7),
                "C": _bins(7), "M": _bins(4)}),
    ("Owned", {"owned": _bins(1, 7, 9), "not": _bins(0, 2, 4, 5, 7)}),
])
def test_each_split_counts_its_series_in_ten_bins(site, split, series):
    site.open()
    table = site.table(split)
    total = table.pop("total")
    assert total == _bins(0, 1, 2, 4, 5, 7, 7, 9)  # a price on an edge is in the upper bin
    assert (table or {"all": total}) == series
    assert site.chart_counts() == total
    columns = list(table.values()) or [total]
    assert site.chart_segments() == [
        [f"var(--series-{j + 1})" for j, column in enumerate(columns) if column[i]] for i in range(10)]


def test_two_sets_start_split_by_set_and_one_does_not(site):
    def pressed():
        return site.page.get_by_role("group", name="Split by").locator("[aria-pressed=true]").inner_text()

    site.open("?s=aaa")
    assert pressed() == "None"
    site.add_set("bbb")
    assert pressed() == "Set"


@pytest.mark.parametrize("view, finish, field", [("Chart", "Non-foil", "usd"), ("Table", "Foil", "usd_foil")])
def test_choosing_a_bin_lists_only_its_printings(site, view, finish, field):
    site.open()
    site.button("Finish", finish)
    site.button("Chart or table", view)
    every = site.names()
    bin_10_20 = site.page.locator("#chart [data-bin='7']")
    bin_10_20.click()
    assert site.names() == ["Green Elf", "Golem"]
    assert site.printings() == 9
    note = site.page.locator("#binnote")
    assert "2 printings" in note.inner_text()
    link = urlparse(note.get_by_role("link").get_attribute("href"))
    assert link.netloc == "scryfall.com"
    assert parse_qs(link.query)["q"] == [f"(s:aaa or s:bbb) {field}>=10 {field}<20"]
    bin_10_20.click()
    assert site.names() == every
    bin_10_20.click()
    note.get_by_role("button", name="Show every price").click()
    assert site.names() == every
    bin_10_20.click()
    site.narrow("s:")
    site.narrow("")
    assert site.names() == every


def test_the_list_opens_with_twenty_dearest_and_shows_all_on_request(site):
    site.rows = [_row("aaa", str(n), f"Card {n}", "rare", "[]", float(n)) for n in range(1, 26)]
    site.open("?s=aaa")
    assert site.names() == [f"Card {n}" for n in range(25, 5, -1)]
    site.page.get_by_role("button", name="Show all 25").click()
    assert site.names() == [f"Card {n}" for n in range(25, 0, -1)]


def test_a_row_names_its_printing_and_links_to_it(site):
    site.open()
    row = site.page.locator("#top .trow").first
    text = " ".join(row.inner_text().split())
    for part in (LONG, "BBB 2", "M", "EA", "FA", "Foil", "Etched", "3", "$60.00"):
        assert part in text
    assert row.locator(".nm").get_attribute("href") == "/card/bbb/2"
    price = row.get_by_role("link", name="$60.00")
    assert price.get_attribute("href") == "https://scryfall.com/card/bbb/2"


def test_a_price_is_shown_in_full_and_a_header_sum_in_whole_dollars(site):
    site.rows = [_row("aaa", "1", "Lotus", "rare", "[]", 3667.51, owned=1)]
    site.open("?s=aaa")
    assert site.page.locator("#top .trow .c-price").inner_text() == "$3,667.51"
    assert "owned $3,668" in " ".join(site.page.locator(".phead .stats").inner_text().split())


def test_a_row_opens_its_card(site):
    # The dearest printing has no image; the next has one.
    image = "https://img.test/normal/elf.jpg"
    site.rows = [{**r, "image_uri": image if r["name"] == "Green Elf" else None} for r in ROWS]
    site.open()
    rows = site.page.locator("#top .trow")
    rows.filter(has_text="Green Elf").locator(".c-rarity").hover()
    expect(site.page.locator(".peek .frame img")).to_have_attribute("src", image)
    rows.first.locator(".c-rarity").hover()
    expect(site.page.locator(".peek")).to_have_count(0)
    site.page.locator("#top .trow").first.locator(".c-rarity").click()
    site.page.wait_for_url("**/card/bbb/2")


def _column_starts(page):
    return page.eval_on_selector_all(
        "#top .chead, #top .trow",
        "rows => rows.map(r => [...r.children].map(c => Math.round(c.getBoundingClientRect().x)))")


def test_the_list_columns_do_not_move_with_what_the_cells_hold(site):
    site.open()
    every = _column_starts(site.page)
    assert len(every[0]) == 7 and all(row == every[0] for row in every)
    site.narrow("angel")
    assert _column_starts(site.page)[0] == every[0]


# Where each column of the mockup's list starts, as a share of the table's width. Measured
# on set-value.html (design/system@caaceff95) with its set symbols loaded, at 900 to 1920 wide:
# they widen the Set column, and the shares are the same at each of those widths.
MOCKUP_STARTS = [0, .0502, .4778, .6149, .6914, .8176, .9035]


@pytest.mark.parametrize("width", [800, 1152, 1536])
def test_the_list_columns_sit_where_the_mockup_puts_them(site, width):
    site.page.set_viewport_size({"width": width, "height": 867})
    site.open()
    table = site.page.locator("#top .ctable").bounding_box()
    for starts in _column_starts(site.page):
        assert [(x - table["x"]) / table["width"] for x in starts] == pytest.approx(
            MOCKUP_STARTS, abs=2 / table["width"])


def _sideways(page):
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def _off_screen(page):
    return page.eval_on_selector_all(
        "button, a[href], input", """els => els.filter(e => e.checkVisibility())
            .filter(e => { const r = e.getBoundingClientRect(); return r.left < 0 || r.right > innerWidth; })
            .map(e => e.outerHTML.slice(0, 80))""")


@pytest.mark.parametrize("width", [600, 768, 1023])
def test_a_tablet_never_scrolls_sideways_and_keeps_the_names(site, width):
    site.page.set_viewport_size({"width": width, "height": 900})
    site.open()
    assert (_sideways(site.page), _off_screen(site.page)) == (0, [])
    assert min(n.bounding_box()["width"] for n in site.page.locator("#top .trow .c-name").all()) > 120
    heads = site.page.locator("#top .chead > span")
    assert [h.is_visible() for h in heads.all()] == [True] * 7
    edges = [h.evaluate("h => [h.scrollWidth - h.clientWidth, h.textContent]") for h in heads.all()]
    assert [text for over, text in edges if over > 0] == []


@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_a_bin_is_chosen_by_keyboard(site, key):
    site.open()
    for view in ("Chart", "Table"):
        site.button("Chart or table", view)
        site.page.locator("#chart [data-bin='7']").press(key)
        assert site.names() == ["Green Elf", "Golem"]
        site.page.locator("#chart [data-bin='7']").press(key)
        assert len(site.names()) == 8


def test_enter_on_a_row_opens_its_card(site):
    site.open()
    site.page.locator("#top .trow").first.press("Enter")
    site.page.wait_for_url("**/card/bbb/2")


def test_a_phone_never_scrolls_sideways(phone):
    phone.open()
    assert (_sideways(phone.page), _off_screen(phone.page)) == (0, [])
    # The columns a phone has no room for are said on a line under the name.
    assert "M · EA · FA · Foil · Etched" in phone.page.locator("#top .trow").first.inner_text()
    phone.page.locator("#chart [data-bin='7']").tap()
    assert phone.names() == ["Green Elf", "Golem"]
    phone.table("Colour")
    assert (_sideways(phone.page), _off_screen(phone.page)) == (0, [])
    for row in phone.page.locator("#top .trow").all_inner_texts():
        assert row.count("$") == 1


def test_a_phone_holds_many_sets_split_by_set(phone):
    codes = [f"s{n:02d}" for n in range(12)]
    phone.rows = [_row(c, "1", f"Card {c}", "rare", "[]", 1.5) for c in codes]
    phone.open("?" + "&".join(f"s={c}" for c in codes))
    table = phone.table("Set")
    assert [table[c][4] for c in codes] == [1] * 12
    assert (_sideways(phone.page), _off_screen(phone.page)) == (0, [])
