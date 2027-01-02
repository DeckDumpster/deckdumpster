"""A deck as a text list and as CSV: **Play this deck**, **Copy list** and **Download CSV**
on the deck page, and **Import expected list…** reading them back.

To run: uv run pytest tests/test_play_deck.py -v
"""

# The fixtures are imported from their module, which ruff reads as redefinitions.
# ruff: noqa: F811

import contextlib
import csv
import io
import json
import sqlite3
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from mtg_collector.mcp_tools.decks import TOOLS
from tests.test_deck_status_filter import (  # noqa: F401 (fixtures)
    DESKTOP,
    PHONE,
    World,
    _menu,
    _record,
    _request,
    _toast,
    browser,
    visit,
    world,
)

TABLE = "https://table.test"


def _list(world):
    return world.get("/api/decks/1/play")["list"]


def _printing(world, pid):
    (number,), = world.run("SELECT collector_number FROM printings WHERE printing_id = ?", pid)
    return f"(TST) {number}"


@pytest.mark.parametrize("line", ["in the zone", "recorded, in the mainboard", "recorded, no line"])
def test_a_commander_is_listed_once_under_commander(world, line):
    world.card("chief", "Zzz Chief", "Legendary Creature — Goblin")
    world.card("bears", "Grizzly Bears")
    world.deck()
    lines = [("bears", 1, "mainboard")]
    if line != "recorded, no line":
        lines.append(("chief", 1, "commander" if line == "in the zone" else "mainboard"))
    if line != "in the zone":
        _record(world, "chief")
    world.plan(*lines)

    assert _list(world) == (f"Commander\n1 Zzz Chief {_printing(world, 'chief')}\n"
                            f"Deck\n1 Grizzly Bears {_printing(world, 'bears')}")


def test_a_sixty_card_deck_has_its_sideboard(world):
    world.card("bolt", "Lightning Bolt")
    world.card("hill", "Mountain")
    world.card("blast", "Pyroblast")
    world.deck(fmt="standard")
    world.plan(("bolt", 4, "mainboard"), ("hill", 56, "mainboard"), ("blast", 15, "sideboard"))

    assert _list(world) == (
        f"Deck\n4 Lightning Bolt {_printing(world, 'bolt')}\n56 Mountain {_printing(world, 'hill')}\n"
        f"Sideboard\n15 Pyroblast {_printing(world, 'blast')}")


def test_a_constructed_deck_gives_its_copies_not_its_plan(world):
    world.card("planned", "Bears", finishes=("nonfoil", "foil"))
    world.card("held", "Bears", oracle="o-planned", finishes=("nonfoil", "foil"))
    world.card("missing", "Missing Card")
    world.deck("constructed", fmt="standard")
    world.plan(("planned", 2, "mainboard"), ("missing", 1, "mainboard"))
    world.own("held", "mainboard")
    world.own("held", "mainboard", finish="foil")

    assert _list(world) == f"Deck\n2 Bears {_printing(world, 'held')}"


def test_each_card_goes_by_its_own_name_and_each_printing_has_its_line(world):
    world.card("delver", "Delver of Secrets // Insectile Aberration")
    world.card("giant", "Bonecrusher Giant // Stomp")
    world.card("vanity", "Lightning Bolt")
    world.card("plain", "Lightning Bolt", oracle="o-vanity")
    world.run("UPDATE printings SET flavor_name = 'Zap of Legend' WHERE printing_id = 'vanity'")
    world.deck(fmt="standard")
    world.plan(*[(p, 1, "mainboard") for p in ("delver", "giant", "vanity", "plain")])

    assert _list(world).split("\n") == [
        "Deck",
        f"1 Bonecrusher Giant // Stomp {_printing(world, 'giant')}",
        f"1 Delver of Secrets // Insectile Aberration {_printing(world, 'delver')}",
        f"1 Lightning Bolt {_printing(world, 'vanity')}",
        f"1 Lightning Bolt {_printing(world, 'plain')}",
    ]


# -- the deck page --------------------------------------------------------------------

def _tool(world):
    """What the MCP tool answers for the deck."""
    class Tenant:
        @contextlib.contextmanager
        def transaction(self):
            with contextlib.closing(sqlite3.connect(world.path)) as conn:
                conn.row_factory = sqlite3.Row
                yield conn

    return next(t for t in TOOLS if t.name == "play_deck").handler(Tenant(), {"id": 1})


def test_the_button_opens_the_table_with_the_list_the_tool_gives(world, visit, monkeypatch):
    monkeypatch.setenv("MTGC_TABLE_URL", TABLE)
    name = "Cloud's #1 deck, R&D 100%"
    world.card("cloud", "Cloud, Planet's Champion", "Legendary Creature — Soldier")
    world.card("odd", "Rock & Roll #9")
    world.deck(name=name)
    world.plan(("cloud", 1, "commander"), ("odd", 1, "mainboard"))
    page = visit()
    asked = []

    def table(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body="")

    page.context.route(f"{TABLE}/**", table)
    with page.expect_popup() as popup:
        page.get_by_role("link", name="Play this deck").click()
    popup.value.wait_for_url(f"{TABLE}/**")

    link = urlsplit(popup.value.url)
    sent = parse_qs(link.fragment, strict_parsing=True)
    assert (link.path, link.query) == ("/deck", "")
    assert sent == {"name": [name], "list": [_tool(world)["list"]], "format": ["commander"]}
    assert "1 Cloud, Planet's Champion (TST)" in sent["list"][0]
    assert asked == [f"{TABLE}/deck"]  # the list stayed in the browser
    assert popup.value.url == _tool(world)["link"]


@pytest.mark.parametrize("setting, planned", [("", True), (TABLE, False)],
                         ids=["no table", "empty deck"])
def test_there_is_no_button_without_a_table_or_a_card(world, visit, monkeypatch, setting, planned):
    monkeypatch.setenv("MTGC_TABLE_URL", setting)
    world.card("bears", "Grizzly Bears")
    world.deck()
    if planned:
        world.plan(("bears", 1, "mainboard"))
    for viewport in ({"width": 1440, "height": 813}, PHONE):
        page = visit(viewport=viewport)
        expect(page.locator("#play")).to_be_hidden()
        page.locator("#more").click()
        expect(page.get_by_role("menuitem", name="Deck details…")).to_be_visible()
        expect(page.get_by_text("Play this deck")).to_be_hidden()


def test_on_a_phone_it_is_the_first_item_of_the_menu(world, visit, monkeypatch):
    monkeypatch.setenv("MTGC_TABLE_URL", TABLE)
    world.card("bears", "Grizzly Bears")
    world.deck()
    world.plan(("bears", 1, "mainboard"))
    page = visit(viewport=PHONE)
    expect(page.locator("#play")).to_be_hidden()
    page.locator("#more").click()
    first = page.locator(".menu-list [role=menuitem]").first
    expect(first).to_have_text("Play this deck")
    expect(first).to_have_attribute("href", _tool(world)["link"])
    expect(first).to_have_attribute("target", "_blank")


# -- out of the deck and back in ------------------------------------------------------

CHIEF = 'Borborygmos, "Bo" of the Gruul'
SPLIT = "Fire // Ice"


def _account(world):
    """The one catalogue, as each account's database sees it."""
    world.card("chief", CHIEF, "Legendary Creature — Cyclops")
    world.card("split", SPLIT, "Instant")
    world.card("shiny", "Shiny Relic", "Artifact", finishes=("nonfoil", "foil"))
    world.card("etched", "Etched Relic", "Artifact", finishes=("etched",))
    world.card("hill", "Mountain", "Basic Land — Mountain")
    world.card("blast", "Pyroblast", "Instant")


def _import(world, text, deck=1):
    status, body = _request(world.path, "POST", f"/api/decks/{deck}/expected",
                            json.dumps({"decklist": text}).encode())
    return status, json.loads(body)


def _places(world):
    return [line[:3] for line in world.expected()]  # card and printing, zone, quantity


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_a_deck_goes_out_both_ways_and_into_another_accounts_deck(
        world, visit, tmp_path, viewport):
    _account(world)
    world.deck(name="Gruul / Smash")
    world.plan(("chief", 1, "commander"), ("split", 1, "mainboard"),
               ("shiny", 2, "mainboard", "foil"), ("etched", 1, "mainboard", "etched"),
               ("hill", 30, "mainboard"), ("blast", 3, "sideboard"))
    page = visit(viewport=viewport)

    _menu(page, "#more", "Copy list")
    _toast(page, "Copied the list")
    (copied,) = page.evaluate("window.copied")
    assert copied == _tool(world)["list"]
    page.locator("#more").click()
    with page.expect_download() as download:
        page.get_by_role("menuitem", name="Download CSV").click()
    assert download.value.suggested_filename.endswith("Smash.csv")
    file = tmp_path / "deck.csv"
    download.value.save_as(file)
    sent = file.read_bytes().decode()
    assert sent == _tool(world)["csv"]
    assert list(csv.reader(io.StringIO(sent)))[:2] == [
        ["Count", "Name", "Edition", "Collector Number", "Foil", "Zone"],
        ["1", CHIEF, "TST", "1", "", "commander"]]

    for way in ("list", "csv"):
        other = World(str(tmp_path / f"{way}.sqlite"))
        _account(other)
        other.deck()
        theirs = visit(viewport=viewport, of=other)
        theirs.locator("#more").click()
        expect(theirs.get_by_role("menuitem", name="Deck details…")).to_be_visible()
        for absent in ("Copy list", "Download CSV"):  # an empty deck
            expect(theirs.get_by_role("menuitem", name=absent)).to_have_count(0)
        theirs.get_by_role("menuitem", name="Import expected list…").click()
        if way == "csv":
            theirs.locator("#f-expected-file").set_input_files(file)
            expect(theirs.locator("#f-expected-list")).not_to_have_value("")
        else:
            theirs.locator("#f-expected-list").fill(copied)
        theirs.locator("#btn-import-expected-confirm").click()
        theirs.wait_for_selector(".sheet", state="detached")

        assert _places(other) == _places(world), way
        assert other.run("SELECT commander_printing_id FROM decks") == [("chief",)], way
        if way == "csv":
            assert other.expected() == world.expected()  # foil is still foil


def test_a_constructed_deck_exports_a_row_a_finish_and_imports_as_one_line(world):
    _account(world)
    world.deck("constructed", fmt="standard")
    world.plan(("hill", 4, "mainboard"))
    world.own("shiny", "mainboard")
    world.own("shiny", "mainboard", finish="foil", n=2)

    out = world.get("/api/decks/1/play")

    assert out["csv"].splitlines()[1:] == [
        "2,Shiny Relic,TST,3,foil,mainboard", "1,Shiny Relic,TST,3,,mainboard"]
    assert out["list"] == "Deck\n3 Shiny Relic (TST) 3"
    assert _import(world, out["csv"])[0] == 200
    assert world.expected() == [("shiny", "mainboard", 3, "foil")]


def test_the_imported_commander_replaces_the_one_the_deck_recorded(world):
    _account(world)
    world.deck()
    _record(world, "split")

    assert _import(world, "Commander\n1 x (TST) 1")[0] == 200

    assert world.run("SELECT commander_printing_id FROM decks") == [("chief",)]


@pytest.mark.parametrize("text, wrong", [
    ("Deck\nMaybeboard\n1 Mountain (TST) 5", "Line 2:"),
    ("Count,Name,Zone\n1,Mountain,attic", "Line 2: unknown zone 'attic'"),
    ("Count,Name\nsome,Mountain", "Line 2: expected a quantity"),
    ("Count,Name,Foil\n1,Mountain,foil", "Line 2: finish 'foil' is not offered"),
])
def test_a_line_that_cannot_be_read_is_refused_by_number(world, text, wrong):
    _account(world)
    world.deck()

    status, body = _import(world, text)

    assert status == 400 and wrong in body["details"][0], body
    assert world.expected() == []
