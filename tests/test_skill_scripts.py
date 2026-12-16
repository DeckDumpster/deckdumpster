"""The agent skills' scripts, run as the agent runs them, against /mcp (sp-7af91j).

Each script is executed from its file with the arguments a user types. The only stand-in
is the network: requests for the site go to the in-process app, sign-in and all.
"""

# The fixtures are imported from their modules, which ruff reads as redefinitions.
# ruff: noqa: F811

import json
import runpy
import socket
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path

import anyio
import httpx2
import pytest
from mcp.client.auth.oauth2 import AuthorizationCodeResult

from mtg_collector import skill_client
from tests import mcp_world
from tests.mcp_world import provider, template, world  # noqa: F401 — fixtures
from tests.test_mcp_skill_tools import (  # noqa: F401 — fixtures
    COMMANDER,
    add_card_row,
    add_commander,
    commander,
    make_deck,
    own,
    printing,
)
from tests.test_oidc_signin import GROUP

SKILLS = Path(__file__).resolve().parents[1] / ".claude" / "skills"
SITE = "https://magic.test"


class _ToApp(httpx2.AsyncBaseTransport):
    def __init__(self, client):
        self.client = client

    async def handle_async_request(self, request):
        body = await request.aread()
        r = await anyio.to_thread.run_sync(lambda: self.client.request(
            request.method, str(request.url), headers=dict(request.headers), content=body))
        headers = [(k, v) for k, v in r.headers.items() if k.lower() != "content-encoding"]
        return httpx2.Response(r.status_code, headers=headers, content=r.content,
                               request=request)


@pytest.fixture
def site(world, tmp_path, monkeypatch):
    """The user's machine: an empty home, and a network on which the site is the app."""
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setattr(
        skill_client, "_http_client",
        lambda auth: httpx2.AsyncClient(auth=auth, mounts={SITE: _ToApp(world.client)}))
    return world


@pytest.fixture
def signed_in(site):
    path = skill_client.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "url": f"{SITE}/mcp",
        "tokens": {"access_token": site.tokens["alice"], "token_type": "Bearer"}}))
    return site


@pytest.fixture
def run(monkeypatch, capsys):
    def run(script, *args):
        skill = script.split("-")[0]
        path = SKILLS / skill / "scripts" / f"{script}.py"
        monkeypatch.setattr(sys, "argv", [str(path), *map(str, args)])
        capsys.readouterr()
        try:
            runpy.run_path(str(path), run_name="__main__")
        except SystemExit as e:
            if e.code not in (None, 0):
                raise
        return capsys.readouterr().out

    return run


# --- signing in ------------------------------------------------------------------

def _sign_in(site, provider, handle):
    """Run the login as a browser would answer it; returns the authorization request."""
    asked = {}

    async def redirect(url):
        asked.update(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        provider.grant("code-1", sub=handle, email=mcp_world.EMAILS[handle], groups=[GROUP])

    async def callback():
        return AuthorizationCodeResult(code="code-1", state=asked["state"])

    skill_client.login(f"{SITE}/mcp", redirect, callback)
    return asked


def test_login_signs_in_as_the_user_and_a_later_script_refreshes(site, provider, run):
    asked = _sign_in(site, provider, "alice")

    document = site.client.get("/oauth/skill-client.json").json()
    assert asked["client_id"] == document["client_id"] == f"{SITE}/oauth/skill-client.json"
    assert asked["redirect_uri"] in document["redirect_uris"]
    assert asked["resource"] == f"{SITE}/mcp"
    assert oct(skill_client.config_path().stat().st_mode & 0o777) == "0o600"

    stored = json.loads(skill_client.config_path().read_text())
    skill_client.config_path().write_text(json.dumps({**stored, "expires_at": 1}))
    assert "Forest" in run("jumpstart-card-oracle", "Forest")
    renewed = json.loads(skill_client.config_path().read_text())["tokens"]
    assert renewed["refresh_token"] != stored["tokens"]["refresh_token"]


def test_a_script_with_no_sign_in_says_how_to_sign_in(site, run):
    with pytest.raises(SystemExit) as stopped:
        run("jumpstart-card-oracle", "Forest")
    assert "skill_client login" in str(stopped.value)


def test_a_dead_sign_in_says_to_sign_in_again(site, run):
    path = skill_client.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "url": f"{SITE}/mcp",
        "tokens": {"access_token": "stale", "token_type": "Bearer"}}))
    with pytest.raises(SystemExit) as stopped:
        run("jumpstart-card-oracle", "Forest")
    assert "expired" in str(stopped.value)


# --- commander -------------------------------------------------------------------

def decks(world):
    return world.ok("list_decks")["decks"]


def test_commander_create_deck_makes_a_deck_in_the_users_collection(signed_in, commander, run):
    out = run("commander-create-deck", "Greta")
    (deck,) = decks(signed_in)
    assert f"Deck ID: {deck['id']}" in out
    assert deck["name"] == COMMANDER
    assert signed_in.ok("list_decks", who="bobby")["decks"] == []


def test_commander_find_lists_owned_commanders(signed_in, commander, run):
    out = run("commander-find", "--colors", "BG", "--cmc-max", "5")
    assert COMMANDER in out and "1 result(s)" in out


def test_commander_save_plan_saves_the_plan(signed_in, commander, run):
    deck = make_deck(signed_in, commander)
    run("commander-save-plan", deck, "food", "--sub-plans", '[{"name": "Food", "target": 8}]')
    saved = signed_in.ok("get_deck", id=deck)["deck"]
    assert saved["plan"] == "food" and "Food" in saved["sub_plans"]


def test_commander_search_shows_free_copies_in_color_and_not_held(signed_in, commander, run):
    deck = make_deck(signed_in, commander)
    (held,), _ = own(signed_in, "Abyssal Specter")
    signed_in.add_copies(deck, [held])
    (placed, free), _ = own(signed_in, "Advocate of the Beast", qty=2)
    signed_in.add_copies(signed_in.deck("Elsewhere"), [placed])
    own(signed_in, "Island")  # outside black-green
    assert placed < free

    out = run("commander-search", deck, "abyssal or advocate or island")

    assert f"collection_id: {free}\n" in out and f"collection_id: {placed}\n" not in out
    assert "Abyssal Specter" not in out
    assert "Island" not in out
    assert "No cards found" in run("commander-search", deck, "o:nothingsaysthis")
    assert "oracle" in run("commander-search", "--syntax")


def test_commander_search_offers_a_colourless_commander_no_coloured_card(signed_in, run):
    deck = make_deck(signed_in, add_commander(signed_in, "No Colour", []))
    add_card_row(signed_in, "Grey Thing", [])
    add_card_row(signed_in, "Green Thing", ["G"])

    out = run("commander-search", deck, "thing")

    assert "Grey Thing" in out and "Green Thing" not in out


def test_commander_search_prefers_a_free_copy_to_a_boxed_one(signed_in, commander, run):
    deck = make_deck(signed_in, commander)
    (boxed, free), _ = own(signed_in, "Advocate of the Beast", qty=2)
    box = signed_in.ok("create_box", name="Closet")["box"]
    signed_in.ok("add_box_copies", id=box["id"], copy_ids=[boxed])

    out = run("commander-search", deck, "advocate")

    assert f"collection_id: {free}\n" in out and f"collection_id: {boxed}\n" not in out


def test_commander_add_card_files_the_card_and_reports_progress(signed_in, commander, run):
    deck = make_deck(signed_in, commander)
    (forest,), _ = own(signed_in, "Forest")
    out = run("commander-add-card", deck, forest, "--categories", "Lands")
    assert "Added: Forest [Lands]" in out and "Nonland: 0/61" in out
    assert signed_in.ok("get_deck", id=deck)["lines"][0]["copies"][0]["copy_id"] == forest


def test_commander_add_basics_bling_and_mana_analysis(signed_in, commander, run):
    deck = make_deck(signed_in, commander)
    own(signed_in, "Forest", qty=3)
    assert "Forest: added 2/2" in run("commander-add-basics", deck, "--forest", 2)

    foil, _ = printing(signed_in, "Forest", finish="foil")
    signed_in.ok("add_copy", printing_id=foil, finish="foil")
    assert "[dry-run] No changes made" in run("commander-bling-it-up", deck, "--dry-run")
    assert "Applied" in run("commander-bling-it-up", deck)

    out = run("commander-mana-analysis", deck)
    assert f"=== Mana Analysis: {COMMANDER} ===" in out

@pytest.fixture
def loopback(monkeypatch):
    """A port of this test's own for the redirect: the shipped one is one per machine."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setattr(skill_client, "SKILL_CALLBACK_PORT", port)
    monkeypatch.setattr(skill_client, "SKILL_REDIRECT_URI",
                        f"http://127.0.0.1:{port}/callback")


def _browser(monkeypatch, site, provider, answer):
    """A browser that answers the sign-in page on the real loopback redirect."""
    threads = []

    def open_page(url):
        asked = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        provider.grant("code-1", sub="alice", email=mcp_world.EMAILS["alice"],
                       groups=[GROUP])
        back = urllib.parse.urlencode({"state": asked["state"], "iss": provider.issuer,
                                       **answer})
        threads.append(threading.Thread(
            target=lambda: urllib.request.urlopen(
                f"{asked['redirect_uri']}?{back}", timeout=5).read()))
        threads[-1].start()

    monkeypatch.setattr(webbrowser, "open", open_page)
    return threads


def test_the_login_command_takes_the_answer_from_the_browser(
        site, provider, run, loopback, monkeypatch, capsys):
    threads = _browser(monkeypatch, site, provider, {"code": "code-1"})
    skill_client.main(["", "login", "--url", f"{SITE}/mcp"])
    for thread in threads:
        thread.join()
    assert "Signed in" in capsys.readouterr().out
    assert "Forest" in run("jumpstart-card-oracle", "Forest")


def test_the_login_command_reports_a_refused_sign_in(
        site, provider, loopback, monkeypatch):
    threads = _browser(monkeypatch, site, provider, {"error": "access_denied"})
    with pytest.raises(SystemExit) as stopped:
        skill_client.main(["", "login", "--url", f"{SITE}/mcp"])
    for thread in threads:
        thread.join()
    assert "access_denied" in str(stopped.value)


def test_the_login_command_gives_up_when_nobody_signs_in(site, loopback, monkeypatch):
    monkeypatch.setattr(skill_client, "SIGN_IN_DEADLINE_S", 0.2, raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda url: None)
    with pytest.raises(SystemExit) as stopped:
        skill_client.main(["", "login", "--url", f"{SITE}/mcp"])
    assert "Nobody signed in" in str(stopped.value)


# --- jumpstart -------------------------------------------------------------------

def test_jumpstart_insert_deck_creates_the_idea_deck(signed_in, commander, run):
    out = run("jumpstart-insert-deck", "--color", "G", "--theme", "Food",
              "--description", "d", COMMANDER)
    (deck,) = decks(signed_in)
    assert f"id={deck['id']}" in out and deck["name"] == "Food (Jumpstart)"
    lines = {line["name"]: line["qty"] for line in signed_in.ok("get_deck", id=deck["id"])["lines"]}
    assert lines == {COMMANDER: 1, "Thriving Grove": 1, "Forest": 7}


def test_jumpstart_remove_cards_drops_planned_cards(signed_in, commander, run):
    run("jumpstart-insert-deck", "--color", "G", "--theme", "Food", "--description", "d",
        COMMANDER)
    (deck,) = decks(signed_in)
    out = run("jumpstart-remove-cards", "--deck", deck["id"], COMMANDER, "No Such Card")
    assert f"- {COMMANDER}" in out and "? No Such Card" in out
    assert "Deck now has 8 cards total" in out


def test_jumpstart_remove_cards_ignores_a_held_copy_of_another_printing(
        signed_in, commander, run):
    run("jumpstart-insert-deck", "--color", "G", "--theme", "Food", "--description", "d",
        COMMANDER)
    (deck,) = decks(signed_in)
    lines = signed_in.ok("get_deck", id=deck["id"])["lines"]
    planned = next(line["printing_id"] for line in lines if line["name"] == "Forest")
    ((other,),) = mcp_world.query(
        signed_in.db,
        "SELECT p.printing_id FROM printings p JOIN cards c USING (oracle_id)"
        " WHERE c.name = 'Forest' AND p.printing_id != ? AND p.finishes LIKE '%nonfoil%'"
        " ORDER BY p.printing_id LIMIT 1", (planned,))
    held = signed_in.ok("add_copy", printing_id=other, finish="nonfoil", qty=1)["copy_ids"]
    signed_in.api("POST", f"/api/decks/{deck['id']}/cards", json={"collection_ids": held})

    out = run("jumpstart-remove-cards", "--deck", deck["id"], "Forest")

    assert "- Forest" in out
    left = signed_in.api("GET", f"/api/decks/{deck['id']}/expected")
    assert "Forest" not in [card["name"] for card in left]


def test_jumpstart_search_and_find_card_show_owned_cards(signed_in, commander, run):
    own(signed_in, "Swamp", qty=2)
    out = run("jumpstart-search", "t:creature mv<=5 c=bg")
    assert "Found 1 candidates" in out and COMMANDER in out
    assert "format" in run("jumpstart-search", "--syntax")
    assert COMMANDER in run("jumpstart-find-card", "-t", "Creature", "--theme", "food", "-o")


def test_jumpstart_card_oracle_prints_the_rules_text(signed_in, run):
    out = run("jumpstart-card-oracle", COMMANDER)
    assert COMMANDER in out and "Food" in out


def test_jumpstart_scryfall_url_names_owned_printings(signed_in, commander, run, monkeypatch):
    def offline(*args, **kwargs):
        raise OSError("no network")

    monkeypatch.setattr(urllib.request, "urlopen", offline)
    out = run("jumpstart-scryfall-url", COMMANDER)
    assert "-> woe/" in out and "scryfall.com/search" in out
