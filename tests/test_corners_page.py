"""Add by corners: reading a photo, fixing what was read, and where the cards go.

Tier 1 -- the real page, scripts and styles come through the real page handler in Chromium,
and every `/api/*` call is answered here, as `test_set_value_page.py` does. A browser,
because what is promised is what the person sees and what their choices send.

To run: uv run pytest tests/test_corners_page.py -v
"""

import json
from urllib.parse import urlparse

import pytest
from playwright.sync_api import expect

from tests.test_empty_state import browser  # noqa: F401
from tests.test_page_header import server  # noqa: F401
from tests.viewport import resize


def _card(pid, name, cn, **extra):
    return {"printing_id": pid, "name": name, "set_code": "fin", "collector_number": cn,
            "rarity": "common", "image_uri": f"/{pid}.jpg", "foil": False,
            "condition": "Near Mint", **extra}


READ = {
    "cards": [_card("p1", "Alpha", "1"), _card("p2", "Beta", "2", foil=True)],
    "unresolved": [
        {"reason": "card_not_found", "rarity": "U", "collector_number": "0412", "set": "FIN", "foil": False},
        {"reason": "incomplete", "rarity": "R", "collector_number": None, "set": None, "foil": False},
    ],
    "errors": ["Card not found: U 0412 FIN"],
    "image_key": "corners_x.jpg",
}
PLACES = {
    "/api/decks": [{"id": 3, "name": "Clerics", "format": "modern", "cube_id": None}],
    "/api/binders": [{"id": 4, "name": "Trade binder"}],
    "/api/boxes": [{"id": 5, "name": "Shoebox"}],
    "/api/cubes": [{"id": 6, "name": "Set cube"}],
}
FOUND = {"printing_id": "p9", "name": "Gamma", "set_code": "fin", "collector_number": "9",
         "rarity": "rare", "image_uri": "/p9.jpg", "finishes": ["nonfoil", "foil"]}


class Site:
    def __init__(self, page):
        self.page = page
        self.commits = []
        self.searches = []
        self.refuse = None
        self.places = PLACES
        page.route("**/api/**", self._answer)
        page.route("**/*.jpg", lambda route: route.abort())

    def _answer(self, route):
        path = urlparse(route.request.url).path
        if path in self.places:
            route.fulfill(json=self.places[path])
        elif path == "/api/corners/detect":
            route.fulfill(json=READ)
        elif path == "/api/ingest2/search-card":
            self.searches.append(route.request.post_data_json["query"])
            route.fulfill(json={"candidates": [FOUND]})
        elif path == "/api/corners/commit":
            body = route.request.post_data_json
            self.commits.append(body)
            if self.refuse:
                route.fulfill(status=400, body=json.dumps(self.refuse))
            else:
                route.fulfill(json={"added": [{}] * len(body["cards"]), "batch_id": 2})
        else:
            route.fulfill(status=404, json={"error": path})

    def read(self):
        self.page.set_input_files("#file-input", files=[
            {"name": "c.jpg", "mimeType": "image/jpeg", "buffer": b"x"}])
        expect(self.page.locator(".rrow")).to_have_count(2)

    def add(self):
        self.page.click("[data-act=commit]")


@pytest.fixture
def site(browser, server):  # noqa: F811
    context = browser.new_context(base_url="http://%s:%d" % server.server_address)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    site = Site(page)
    page.goto("/ingest-corners")
    expect(page.locator(".drop")).to_be_visible()
    yield site
    context.close()
    assert errors == []


@pytest.mark.parametrize("choice, sent", [
    ("Collection only", {}),
    ("Clerics (modern)", {"deck_id": 3, "deck_zone": "sideboard"}),
    ("Trade binder", {"binder_id": 4}),
    ("Shoebox", {"box_id": 5}),
    ("Set cube", {"cube_id": 6}),
])
def test_the_cards_go_where_put_them_in_says(site, choice, sent):
    site.read()
    site.page.select_option("#dest", label=choice)
    if "deck_id" in sent:
        site.page.click("[data-zone=sideboard]")
    else:
        expect(site.page.locator("[data-zone]")).to_have_count(0)
    site.add()
    expect(site.page.locator(".session li")).to_contain_text("2 cards → " + choice.split(" (")[0].replace("Collection only", "Collection"))
    (body,) = site.commits
    assert {k: v for k, v in body.items() if k.endswith("_id") or k == "deck_zone"} == sent
    assert [(c["printing_id"], c["foil"], c["condition"]) for c in body["cards"]] == [
        ("p1", False, "Near Mint"), ("p2", True, "Near Mint")]


def test_only_the_kinds_of_place_there_are_get_a_group(site):
    site.places = {**PLACES, "/api/binders": [], "/api/boxes": [], "/api/cubes": []}
    site.page.reload()
    site.read()
    assert site.page.locator("#dest optgroup").evaluate_all("g => g.map(x => x.label)") == ["A deck"]


def test_a_reading_not_found_shows_what_was_read_and_is_typed_in(site):
    site.read()
    expect(site.page.locator(".note")).to_contain_text(["U 0412 FIN", "1 corner read without a set or number"])
    site.page.click("[data-findnf]")
    expect(site.page.locator(".findform [name=q]")).to_have_value("FIN 0412 U")
    site.page.click("[data-pick]")
    expect(site.page.locator(".rrow")).to_have_count(3)
    expect(site.page.locator(".note")).to_have_count(1)
    assert site.searches == ["FIN 0412 U"]


def test_a_fixed_card_keeps_its_place_finish_and_condition(site):
    site.read()
    site.page.click("[data-r='0'] [data-finish=foil]")
    site.page.select_option("[data-r='0'] [data-cond]", "Damaged")
    site.page.click("[data-fix='0']")
    site.page.click("[data-pick]")
    first = site.page.locator("[data-r='0']")
    expect(first.locator(".nm")).to_have_text("Gamma")
    expect(first.locator("[data-finish=foil]")).to_have_attribute("aria-pressed", "true")
    expect(first.locator("[data-cond]")).to_have_value("Damaged")


def test_all_at_once_sets_finish_and_condition(site):
    site.read()
    site.page.click("[data-act=allfoil]")
    site.page.click("text=All foil")
    site.page.click("[data-act=allcond]")
    site.page.click("text=All Lightly Played")
    site.add()
    expect(site.page.locator(".session li")).to_have_count(1)
    assert {(c["foil"], c["condition"]) for c in site.commits[0]["cards"]} == {(True, "Lightly Played")}


def test_a_refused_commit_marks_the_card_and_keeps_every_edit(site):
    site.read()
    site.page.select_option("[data-r='1'] [data-cond]", "Damaged")
    site.refuse = {"error": "unknown printing_id 'p2' at card_index 1", "card_index": 1}
    site.add()
    expect(site.page.locator(".note.bad[role=alert]")).to_contain_text("unknown printing_id 'p2'")
    expect(site.page.locator(".rrow.refused .nm")).to_have_text("Beta")
    expect(site.page.locator("[data-r='1'] [data-cond]")).to_have_value("Damaged")
    site.refuse = None
    site.add()
    expect(site.page.locator(".session li")).to_have_count(1)


def test_the_camera_stays_open_and_counts_each_capture(site):
    site.page.evaluate("""() => {
        const canvas = Object.assign(document.createElement('canvas'), { width: 64, height: 48 });
        setInterval(() => canvas.getContext('2d').fillRect(0, 0, 64, 48), 30);
        navigator.mediaDevices.getUserMedia = async () => canvas.captureStream();
    }""")
    site.page.click(".drop [data-act=camera]")
    site.page.wait_for_function("document.querySelector('video')?.videoWidth > 0")
    for count in (1, 2):
        site.page.click("[data-act=shoot]")
        expect(site.page.locator(".shotimg .badge")).to_have_text(f"{count} captured")
    expect(site.page.locator("[data-act=stopcam]")).to_be_visible()


def test_on_a_phone_the_menu_holds_every_header_action(site):
    resize(site.page, 390, 844)
    site.read()
    site.page.click("#head button[aria-haspopup=menu]")
    expect(site.page.locator(".menu-list [role=menuitem]")).to_have_text(
        ["New session", "Add photos", "Review", "Batches", "Discard 2 cards"])
    site.page.keyboard.press("Escape")
    assert site.page.evaluate("document.documentElement.scrollWidth <= innerWidth")
