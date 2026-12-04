"""deckdumpster's batched TCGplayer Mass Entry tool, driven in Chromium (sp-80g2d2).

Tier 1 -- no container, no network. The real `static/tcg-batched-entry.js` runs on a
stand-in Mass Entry page at https://www.tcgplayer.com/massentry served by `page.route`,
with the cart gateway routed to canned answers, as `test_set_browse_tile_number.py`
drives its page. The failure body is the one observed on 2026-12-03, verbatim in shape;
the success body and the no-`inputErrors` failure are the smallest forms of it (the
latter has never been captured: `inputErrors` is just empty).

To run: uv run pytest tests/test_tcg_batched_entry.py -v
"""

import json
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from mtg_collector.cli import crack_pack_server as cps

TOOL = Path(cps.__file__).resolve().parent.parent / "static" / "tcg-batched-entry.js"
PAGE = "https://www.tcgplayer.com/massentry"
CART = "https://www.tcgplayer.com/cart"
GATEWAY = "https://mpgateway.tcgplayer.com/v1/cart/massentry/addtocartandretrieve*"

SELECTED_PRINTINGS = [{"printing": "Normal"}]
SELECTED_CONDITIONS = [{"condition": "Near Mint"}]

# What the page's own Add to Cart does: one XHR carrying the whole list.
_PAGE_HTML = """<!doctype html><title>Mass Entry</title>
<button id="add">Add to Cart</button>
<script>
document.getElementById('add').onclick = () => {
  const x = new XMLHttpRequest();
  x.open('POST', 'https://mpgateway.tcgplayer.com/v1/cart/massentry/addtocartandretrieve?mpfev=5800');
  x.setRequestHeader('Content-Type', 'application/json');
  x.withCredentials = true;
  x.send(JSON.stringify(window.__body));
};
</script>"""


def _product(name, number="1"):
    return {"quantity": 1, "name": name, "setCode": "ISD", "cardNumber": number}


def _failure(input_errors):
    return {
        "errors": [],
        "results": [{
            "success": False, "cartKey": None, "addedListings": [],
            "errors": [{"code": "CAPI-9", "message": None, "inputErrors": input_errors}],
        }],
    }


def _success(cart_key):
    return {"errors": [], "results": [{
        "success": True, "cartKey": cart_key, "addedListings": [], "errors": []}]}


class Gateway:
    """The cart: a product named in `bad` is refused, and refuses the batch it is in."""

    def __init__(self, bad, names_lines):
        self.bad = set(bad)
        self.names_lines = names_lines
        self.requests = []
        self.added = []

    def answer(self, route):
        body = json.loads(route.request.post_data)
        self.requests.append(body)
        bad = [p for p in body["products"] if p["name"] in self.bad]
        if bad and self.names_lines:
            out = _failure([
                {"errorType": "InvalidProduct", "error": f"{p['name']} [ISD] ",
                 "entry": f"1 {p['name']} [ISD]"} for p in bad])
        elif bad:
            out = _failure([])
        else:
            self.added.extend(p["name"] for p in body["products"])
            out = _success(body["cartKey"])
        route.fulfill(status=200, content_type="application/json", body=json.dumps(out))


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def run(browser):
    contexts = []

    def go(names, gateway):
        ctx = browser.new_context()
        contexts.append(ctx)
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route(PAGE + "*", lambda r: r.fulfill(
            status=200, content_type="text/html", body=_PAGE_HTML))
        page.route(CART, lambda r: r.fulfill(
            status=200, content_type="text/html", body="<title>Cart</title>cart"))
        page.route(GATEWAY, gateway.answer)
        page.goto(PAGE)
        page.evaluate(
            "b => { window.__body = b }",
            {"cartKey": "k-123", "selectedPrintings": SELECTED_PRINTINGS,
             "selectedConditions": SELECTED_CONDITIONS,
             "products": [_product(n, str(i)) for i, n in enumerate(names)]})
        page.add_script_tag(path=str(TOOL))
        page.click("#add")
        assert not errors, errors
        return page

    yield go
    for ctx in contexts:
        ctx.close()


def _result(page):
    page.wait_for_function("window.__mtgResult !== undefined")
    return page.evaluate("window.__mtgResult")


def _keeps_the_pages_choices(gateway):
    assert gateway.requests
    for body in gateway.requests:
        assert body["cartKey"] == "k-123"
        assert body["selectedPrintings"] == SELECTED_PRINTINGS
        assert body["selectedConditions"] == SELECTED_CONDITIONS


def test_named_rejects_are_listed_and_the_good_line_is_added(run):
    gw = Gateway(bad={"Totally Fake Card", "Also Fake"}, names_lines=True)
    page = run(["Good Card", "Totally Fake Card", "Also Fake"], gw)
    result = _result(page)

    assert gw.added == ["Good Card"]
    assert sorted(f[0] for f in result["failed"]) == [
        "1 Also Fake [ISD] 2", "1 Totally Fake Card [ISD] 1"]
    panel = page.inner_text("body")
    assert panel.count("InvalidProduct") == 2
    assert "Cart Optimizer" in panel
    assert page.locator("#mtg-me-copy").count() == 1
    _keeps_the_pages_choices(gw)


def test_an_unnamed_failure_is_halved_until_the_bad_line_is_alone(run):
    names = [f"Card {i}" for i in range(10)] + ["Bad Card"]
    gw = Gateway(bad={"Bad Card"}, names_lines=False)
    page = run(names, gw)
    result = _result(page)

    assert [f[0] for f in result["failed"]] == ["1 Bad Card [ISD] 10"]
    assert sorted(gw.added) == sorted(names[:10])
    assert len(gw.requests[-1]["products"]) <= 2
    _keeps_the_pages_choices(gw)


def test_sixty_lines_go_out_in_batches_of_at_most_twenty_five(run):
    names = [f"Card {i}" for i in range(60)]
    gw = Gateway(bad=set(), names_lines=True)
    page = run(names, gw)
    _result(page)

    assert [len(b["products"]) for b in gw.requests] == [25, 25, 10]
    assert gw.added == names
    _keeps_the_pages_choices(gw)


def test_with_no_rejects_the_page_goes_to_the_cart(run):
    gw = Gateway(bad=set(), names_lines=True)
    page = run(["Good Card"], gw)

    page.wait_for_selector("text=Cart Optimizer")  # the cart opens 1.2 s later
    page.wait_for_url(CART)
    _keeps_the_pages_choices(gw)
