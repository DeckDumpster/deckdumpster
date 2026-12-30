"""
Hand-written implementation for homepage_page_structure.
Verifies the home page in both themes, its figures against the reads behind
them, its value line, the orders callout, and the phone layout.
"""

import datetime as dt
import re

from tests.stored_series import container_script
from tests.ui.budget import ROUND_TRIP_BUDGET_MS

# Six batches (so "the last five" leaves one out), one order awaiting two copies
# and one already received (so the callout's link has something to leave out),
# and 40 days of holdings and Card Kingdom prices (so 30 days can show a change).
_SEED = """
import sqlite3, datetime as dt
col = sqlite3.connect('/data/collection.sqlite')
sh = sqlite3.connect('/data/shared.sqlite')
today = dt.date.today()
for i in range(6):
    col.execute("INSERT INTO batches (batch_uuid, name, batch_type, card_count, created_at) "
                "VALUES (?, ?, 'csv_import', ?, ?)",
                ('home-%d' % i, 'Home batch %d' % i, i + 1, '2099-01-0%dT12:00:00Z' % (i + 1)))
ids = [r[0] for r in col.execute("SELECT id FROM collection WHERE status = 'owned' ORDER BY id LIMIT 3")]
for n, (seller, status, held) in enumerate((('Waiting Seller', 'ordered', ids[:2]),
                                            ('Arrived Seller', 'owned', ids[2:]))):
    oid = col.execute("INSERT INTO orders (order_number, seller_name, created_at) VALUES (?, ?, ?)",
                      ('HOME-%d' % n, seller, today.isoformat())).lastrowid
    for cid in held:
        col.execute("UPDATE collection SET order_id = ?, status = ? WHERE id = ?", (oid, status, cid))
old = (today - dt.timedelta(days=40)).isoformat()
col.execute("UPDATE collection SET acquired_at = ?", (old + 'T12:00:00.000Z',))
col.commit()
pairs = sh.execute("SELECT DISTINCT set_code, collector_number FROM printings").fetchall()
pids = [r[0] for r in col.execute("SELECT DISTINCT printing_id FROM collection")]
pairs = sh.execute("SELECT DISTINCT set_code, collector_number FROM printings WHERE printing_id IN (%s)"
                   % ",".join("?" * len(pids)), pids).fetchall()
sh.executemany("INSERT OR REPLACE INTO prices "
               "(set_code,collector_number,source,price_type,price,observed_at) VALUES (?,?,?,?,?,?)",
               [(s, c, 'cardkingdom', t, price, day) for s, c in pairs for t in ('normal', 'foil')
                for price, day in ((0.01, old), (1.0, today.isoformat()))])
sh.commit()
"""

# The computed colour of `selector`'s property, and of a token, in one form.
_PAINT = """([selector, property, token]) => {
  const probe = document.createElement('i');
  probe.style.color = `var(${token})`;
  document.body.append(probe);
  const wanted = getComputedStyle(probe).color;
  probe.remove();
  return [getComputedStyle(document.querySelector(selector))[property], wanted];
}"""

GROWTH = "**/api/collection/growth*"
LOADING = "Loading the last 30 days…"
UNREADABLE = "The last 30 days could not be read."

PHONE = {"width": 390, "height": 844}


def money(value):
    return f"${value:,.2f}"


def get(harness, path):
    response = harness.page.request.get(f"{harness.base_url}{path}",
                                        timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    assert response.ok, f"{path}: {response.status}"
    return response.json()


def check(harness, actual, expected, what):
    assert actual == expected, f"{what}: {actual!r} != {expected!r}"


def load(harness, theme=None):
    if theme:
        harness.page.evaluate("t => localStorage.setItem('dd-theme', t)", theme)
    harness.navigate("/")
    harness.wait_for_visible("#spark svg")
    harness.wait_for_visible("#counts b")
    harness.wait_for_visible("#recent a")


def no_callout(harness):
    harness.db_exec("import sqlite3; c = sqlite3.connect('/data/collection.sqlite'); "
                    "c.execute(\"UPDATE collection SET status = 'owned' WHERE status = 'ordered'\"); c.commit()")
    harness.navigate("/")
    harness.wait_for_text("0 awaiting delivery")
    harness.assert_hidden("#callout")


def themes(harness):
    seen = {}
    for theme in ("dark", "light"):
        load(harness, theme)
        check(harness, harness.page.evaluate("document.documentElement.getAttribute('data-theme')"),
              "light" if theme == "light" else None, "data-theme")
        for part, args in {
            "background": ["body", "backgroundColor", "--bg"],
            "value": ["#value", "color", "--text"],
            "line": ["#spark path", "stroke", "--accent"],
        }.items():
            actual, wanted = harness.page.evaluate(_PAINT, args)
            check(harness, actual, wanted, f"{theme} {part}")
            seen.setdefault(part, []).append(actual)
    for part, (dark, light) in seen.items():
        assert dark != light, f"{part} is the same in both themes: {dark}"
    load(harness, "dark")


def figures(harness):
    page = harness.page
    summary = get(harness, "/api/collection/summary")
    sets = get(harness, "/api/sets/index")
    batches = get(harness, "/api/batches")
    orders = get(harness, "/api/orders")
    check(harness, page.inner_text("#value"), money(summary["total_value"]), "value")
    counts = " ".join(page.inner_text("#counts").split())
    begun = sum(s["owned_all"] > 0 for s in sets)
    finished = sum(s["total_all"] > 0 and s["owned_all"] == s["total_all"] for s in sets)
    for text in (f"{summary['owned_copies']:,} cards",
                 f"{summary['reserved_copies']:,} in decks and cubes",
                 f"{summary['available_copies']:,} free",
                 f"{summary['decks']:,} decks",
                 f"{begun:,} sets begun, {finished:,} finished"):
        assert text in counts, f"counts lack {text!r}: {counts!r}"
    linked = {
        "cards": summary["owned_copies"], "decks": summary["decks"],
        "cubes": len(get(harness, "/api/cubes")), "binders": len(get(harness, "/api/binders")),
        "boxes": len(get(harness, "/api/boxes")),
        "sealed": get(harness, "/api/sealed/collection/stats")["total_quantity"],
        "orders": len(orders), "batches": len(batches), "sets": len(sets),
    }
    for name, count in linked.items():
        check(harness, page.inner_text(f"#n-{name}"), f"{count:,}", f"count on {name}")
    hrefs = page.eval_on_selector_all("#recent a", "els => els.map(e => e.getAttribute('href'))")
    check(harness, hrefs, [f"/batches/{b['id']}" for b in batches[:5]] + ["/batches"], "recent batches")
    assert len(batches) > 5, "the seed must leave a batch out of the last five"


def line(harness):
    page = harness.page
    vals = page.get_attribute("#spark", "data-vals").split(",")
    check(harness, money(float(vals[-1])), page.inner_text("#value"), "the line's last point")
    box = page.locator("#spark").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    harness.wait_for_visible("#spark .tip")
    read_out = page.inner_text("#spark .tip")
    assert re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}: \$[\d,]+\.\d\d", read_out), read_out


def open_home(harness, answer):
    """Load the page with `answer` handling the history read. Not load(): a held
    read never lets the network go idle."""
    harness.page.route(GROWTH, answer)
    harness.page.goto(f"{harness.base_url}/", wait_until="domcontentloaded",
                      timeout=harness._budget(ROUND_TRIP_BUDGET_MS))


def reads(harness, selector, text):
    try:
        harness.page.wait_for_function(
            "([s, t]) => document.querySelector(s)?.textContent === t", arg=[selector, text],
            timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    except Exception as error:
        raise AssertionError(
            f"{selector}: {harness.page.text_content(selector)!r} != {text!r}") from error


def history_pending(harness):
    page = harness.page
    value = money(get(harness, "/api/collection/summary")["total_value"])
    held = []
    open_home(harness, lambda route: held.append(route))
    reads(harness, "#value", value)
    reads(harness, "#spark", LOADING)
    check(harness, page.is_hidden("#change"), True, "change hidden while loading")
    # "Prices from" redraws the value while the history is still out, and the
    # reads it replaced no longer have a say in the line.
    toggle = "#price-sources [data-v='tcg']"
    page.click(toggle, timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    reads(harness, "#value-label", "Your collection, at Card Kingdom buylist")
    page.click(toggle, timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    reads(harness, "#value-label", "Your collection, at TCGplayer market")
    reads(harness, "#spark", LOADING)
    assert len(held) == 3, f"{len(held)} history reads"
    held[2].continue_()
    page.wait_for_selector("#spark svg", timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    drawn = page.get_attribute("#spark", "data-vals")
    # The failure reaches the page as an error once the page has dealt with it.
    with page.expect_event("pageerror", timeout=harness._budget(ROUND_TRIP_BUDGET_MS)):
        held[0].fulfill(status=500)
    assert page.is_visible("#spark svg"), "a replaced read's failure drew over the line"
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    held[1].fulfill(json={"dates": [today], "tcg_values": [1], "ck_values": [1]})
    # A later round trip: by the time it is back, the stale answer is in.
    page.evaluate("() => fetch('/api/settings').then(r => r.json())")
    check(harness, page.get_attribute("#spark", "data-vals"), drawn, "line after a stale answer")
    page.unroute(GROWTH)


def history_failed(harness):
    page = harness.page
    value = money(get(harness, "/api/collection/summary")["total_value"])
    open_home(harness, lambda route: route.fulfill(status=500))
    reads(harness, "#value", value)
    reads(harness, "#spark", UNREADABLE)
    check(harness, page.is_hidden("#change"), True, "change hidden after a failed read")
    page.unroute(GROWTH)


def history_ends_yesterday(harness):
    page = harness.page
    history = get(harness, "/api/collection/growth?range=30")
    today = dt.datetime.now(dt.timezone.utc).date()
    check(harness, history["dates"][-1], today.isoformat(), "last day")
    # A history that reaches today has that day replaced, not repeated.
    load(harness)
    vals = [float(v) for v in page.get_attribute("#spark", "data-vals").split(",")]
    check(harness, len(vals), len(history["dates"]), "points when the history ends today")
    check(harness, vals[-2], history["tcg_values"][-2], "the day before today")

    history = {k: v[:-1] if isinstance(v, list) else v for k, v in history.items()}
    open_home(harness, lambda route: route.fulfill(json=history))
    page.wait_for_selector("#spark svg", timeout=harness._budget(ROUND_TRIP_BUDGET_MS))
    vals = [float(v) for v in page.get_attribute("#spark", "data-vals").split(",")]
    check(harness, len(vals), len(history["dates"]) + 1, "points")
    check(harness, vals[-2], history["tcg_values"][-1], "the history's last day")
    check(harness, money(vals[-1]), page.inner_text("#value"), "today's point")
    box = page.locator("#spark").bounding_box()
    page.mouse.move(box["x"] + box["width"] - 1, box["y"] + box["height"] / 2)
    check(harness, page.inner_text("#spark .tip"),
          f"{today:%b} {today.day}: {page.inner_text('#value')}", "today's label")
    page.unroute(GROWTH)


def history_behind(harness):
    """A card added since the series was stored: its figures, and their age."""
    page = harness.page
    stored = get(harness, "/api/collection/growth?range=30")
    harness.db_exec("import sqlite3; c = sqlite3.connect('/data/collection.sqlite'); "
                    "c.execute(\"UPDATE collection SET finish = finish WHERE id = "
                    "(SELECT MIN(id) FROM collection)\"); c.commit()")
    load(harness)
    reads_behind = page.inner_text("#series-age")
    assert reads_behind.startswith("Value history as of "), reads_behind
    vals = [float(v) for v in page.get_attribute("#spark", "data-vals").split(",")]
    check(harness, vals, stored["tcg_values"], "the line when behind")
    check(harness, get(harness, "/api/collection/growth?range=30")["written_at"],
          stored["written_at"], "written_at after being asked")
    harness.db_exec(container_script())


def price_source(harness):
    page = harness.page
    check(harness, page.inner_text("#value-label"),
          "Your collection, at TCGplayer market", "value label")
    market = get(harness, "/api/collection/growth?range=30")["tcg_values"]
    change = get(harness, "/api/collection/summary")["total_value"] - market[0]
    check(harness, page.inner_text("#change b"),
          ("−" if change < 0 else "+") + money(abs(change)), "change at TCGplayer market")
    harness.click_by_selector("#price-sources [data-v='tcg']")
    # The page redraws the value and its line in place, and again from scratch.
    harness.wait_for_text("at Card Kingdom buylist")
    harness.wait_for_visible("#series-label")
    load(harness)
    check(harness, page.inner_text("#value-label"),
          "Your collection, at Card Kingdom buylist", "value label")
    check(harness, page.inner_text("#series-label"), "Card Kingdom retail", "line label")
    retail = get(harness, "/api/collection/growth?range=30")["ck_values"]
    change = retail[-1] - retail[0]
    assert change, "the seed must leave the 30 days something to show"
    check(harness, page.inner_text("#change b"),
          ("−" if change < 0 else "+") + money(abs(change)), "change")


def callout(harness):
    page = harness.page
    waiting = [o for o in get(harness, "/api/orders") if o["ordered_count"]]
    copies = sum(o["ordered_count"] for o in waiting)
    check(harness, " ".join(page.inner_text("#callout span:first-child").split()),
          f"{copies} cards are on their way, in {len(waiting)} order{'' if len(waiting) == 1 else 's'}.",
          "callout")
    check(harness, page.inner_text("#d-orders"), f"{len(waiting)} awaiting delivery", "orders line")
    harness.click_by_selector("#callout a")
    harness.wait_for_visible("#list .trow")
    listed = page.eval_on_selector_all(
        "#list .trow a.nm", "els => els.map(e => e.getAttribute('href'))")
    check(harness, sorted(listed), sorted(f"/orders/{o['id']}" for o in waiting), "orders listed")


def phone(harness):
    budget = harness._budget(ROUND_TRIP_BUDGET_MS)
    context = harness.page.context.browser.new_context(
        viewport=PHONE, has_touch=True, is_mobile=True, ignore_https_errors=True)
    try:
        page = context.new_page()
        page.goto(f"{harness.base_url}/", wait_until="networkidle", timeout=budget)
        page.wait_for_selector("#spark svg", timeout=budget)
        page.wait_for_selector("#recent a", timeout=budget)
        # A block that is not shown (People, while the site does not share) has no boxes.
        for links in page.locator(".links:visible").all():
            boxes = [a.bounding_box() for a in links.locator(".lk").all()]
            columns = sorted({round(b["x"]) for b in boxes})
            assert len(columns) == 2, f"links sit in {len(columns)} columns"
            assert round(boxes[0]["y"]) == round(boxes[1]["y"]) < round(boxes[2]["y"])
        assert page.locator(".lk .d:visible").count() == 0, "a link shows its line"
        for name in ("Menu", "Search the collection", "Settings"):
            assert page.locator(f".site .btn[aria-label='{name}']").is_visible(), name
        assert page.locator(".site .brand").is_visible()
        assert page.locator(".site nav a:visible").count() == 0, "the header shows a nav link"
        assert page.locator("button:visible", has_text="⋯").count() == 0
        width = page.evaluate("document.documentElement.scrollWidth")
        assert width <= PHONE["width"], f"the page scrolls sideways: {width}px"
        page.tap("#spark", timeout=budget)
        assert page.locator("#spark .tip").is_visible(), "a touch reads no day"
    finally:
        context.close()


def steps(harness):
    no_callout(harness)
    harness.db_exec(_SEED)
    harness.db_exec(container_script())
    themes(harness)
    figures(harness)
    line(harness)
    history_pending(harness)
    history_failed(harness)
    history_ends_yesterday(harness)
    history_behind(harness)
    load(harness)
    phone(harness)
    callout(harness)
    load(harness)
    price_source(harness)
    harness.screenshot("final_state")
