"""``/api/play/decks``: what the virtual table's page reads of a person's own decks, and who
may read it and ``/api/play/cubes`` (what those say is ``tests/test_table_cubes.py``'s).

In-process over the real front door with two tenants, then once in a real browser
from a page at a second origin.

To run: uv run pytest tests/test_table_decks.py -v
"""

import dataclasses
from contextlib import closing
from urllib.parse import quote

import pytest
from playwright.sync_api import sync_playwright
from starlette.applications import Starlette
from starlette.responses import HTMLResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from mtg_collector import oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.schema import init_db
from mtg_collector.table_access import TABLE_PATH
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.fake_oidc import FakeProvider
from tests.live_server import serving_app
from tests.test_access_identity import _verifier
from tests.test_deck_status_filter import World
from tests.test_isolation_gate import STATIC, _declared_routes
from tests.test_oidc_signin import GROUP, env_for, sign_in

OWN = "https://magic.test"
TABLE = "https://play.magic.test"
ORIGINS = (TABLE, "https://other.magic.test", "https://evil.example", "http://play.magic.test",
           "null", None)
LISTING, ONE = "/api/play/decks", "/api/play/decks/1"
CUBES, CUBE = "/api/play/cubes", "/api/play/cubes/1"
PATHS = (LISTING, ONE, CUBES, CUBE)


def _add_cube(world):
    world.run("INSERT INTO cubes (id, name, created_at, updated_at) VALUES (1, 'C', 'now', 'now')")


@pytest.fixture
def provider():
    with FakeProvider() as p:
        yield p


def _stock(world):
    world.card("chief", "Zzz Chief", "Legendary Creature — Goblin")
    world.card("bears", "Grizzly Bears")
    world.deck(name="Goblins")
    world.plan(("chief", 1, "commander"), ("bears", 3, "mainboard"))


def _more_decks(world):
    for deck_id, name in ((2, "Empty"), (3, "angels")):
        world.run("INSERT INTO decks (id, name, format, state_id, created_at, updated_at) "
                  "VALUES (?, ?, 'standard', 1, 'now', 'now')", deck_id, name)
    world.repo(lambda repo: repo.set_expected_cards(
        3, [{"printing_id": "bears", "quantity": 2, "zone": "sideboard", "finish": "nonfoil"}]))


@pytest.fixture
def site(tmp_path, monkeypatch, provider):
    """Two tenants; only ``me`` has decks and a chosen name."""
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.setenv("MTGC_TABLE_URL", TABLE + "/")
    with closing(registry.open_registry()) as reg:
        mine = registry.create_tenant(reg, "me@example.org")
        registry.create_tenant(reg, "b@x.org")
        registry.set_name(reg, mine, "Goblin-Fan")
    world = World(str(paths.tenant_db_file(mine)))
    _stock(world)
    _more_decks(world)
    handler = oidc.Oidc(oidc.load_config(env_for(provider)))
    app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                     resolver=MultiTenantResolver(_verifier(), oidc=handler),
                     multi=True, oidc=handler)
    client = TestClient(app, base_url=OWN, follow_redirects=False)
    client.world = world
    return client


def _session(client, provider, email="me@example.org", sub="u1", code="c1", groups=(GROUP,)):
    done = sign_in(client, provider, list(groups), code=code, sub=sub, email=email)
    cookie = client.cookies.get(oidc.SESSION_COOKIE)
    client.cookies.clear()
    return done, {"Cookie": f"{oidc.SESSION_COOKIE}={cookie}"}


def _may_read(response):
    return (response.headers.get("access-control-allow-origin"),
            response.headers.get("access-control-allow-credentials"))


def _ask(client, path, origin, who=None):
    return client.get(path, headers={**(who or {}), **({"Origin": origin} if origin else {})})


def test_the_decks_with_cards_by_name_and_one_deck_as_play_sends_it(site, provider):
    _, me = _session(site, provider)

    assert site.get(LISTING, headers=me).json() == {"player": "Goblin-Fan", "decks": [
        {"id": 3, "name": "angels", "commander": None, "cards": 2, "format": "standard",
         "half": False},
        {"id": 1, "name": "Goblins", "commander": "Zzz Chief", "cards": 4, "format": "commander",
         "half": False}]}
    sent = site.get("/api/decks/1/play", headers=me).json()["list"]
    assert site.get(ONE, headers=me).json() == {
        "name": "Goblins", "list": sent, "format": "commander", "half": False}
    assert site.get(LISTING + "/99", headers=me).status_code == 404


@pytest.mark.parametrize("fmt, theme, cards, cube, half, told, part", [
    ("jumpstart", "Angels", 20, False, True, "jumpstart", "&format=jumpstart&half=1"),
    ("jumpstart", None, 20, False, True, "jumpstart", "&format=jumpstart&half=1"),
    (None, "Beginner Box - Allies", 20, False, True, None, "&half=1"),
    ("jumpstart", "Angels", 7, False, True, "jumpstart", "&format=jumpstart&half=1"),
    ("jumpstart", "Angels", 20, True, True, "jumpstart", "&format=jumpstart&half=1"),
    ("commander", None, 100, False, False, "commander", "&format=commander"),
    ("standard", None, 60, False, False, "standard", "&format=standard"),
    (None, None, 60, False, False, None, ""),
    ("", None, 60, False, False, None, ""),
    ("Kitchen & #1", None, 60, False, False, "Kitchen & #1", "&format=Kitchen%20%26%20%231"),
], ids=["jumpstart precon", "built jumpstart", "Beginner Box", "short of cards",
        "cube's pack", "commander", "sixty cards", "no format", "empty format",
        "typed format"])
def test_both_reads_and_the_link_give_the_format_and_say_a_half(
        site, provider, fmt, theme, cards, cube, half, told, part):
    _, me = _session(site, provider)
    # The Goblins deck, made into each kind.
    site.world.run("UPDATE decks SET format = ?, origin_theme = ?, is_precon = ? WHERE id = 1",
                   fmt, theme, theme is not None)
    site.world.plan(("bears", cards, "mainboard"))
    if cube:
        site.world.run("INSERT INTO cubes (id, name, created_at, updated_at) "
                       "VALUES (1, 'Cube', 'now', 'now')")
        site.world.run("INSERT INTO cube_packs (cube_id, deck_id) VALUES (1, 1)")

    listed = {d["id"]: (d["format"], d["half"])
              for d in site.get(LISTING, headers=me).json()["decks"]}
    assert listed == {1: (told, half), 3: ("standard", False)}
    one = site.get(ONE, headers=me).json()
    assert (one["format"], one["half"]) == (told, half)
    link = site.get("/api/decks/1/play", headers=me).json()["link"]
    sent = quote(one["list"], safe="")
    assert link == f"{TABLE}/deck#name=Goblins&list={sent}{part}"


def test_another_person_sees_none_of_them(site, provider):
    _, other = _session(site, provider, email="b@x.org", sub="u2", code="c2")

    assert site.get(LISTING, headers=other).json() == {"player": None, "decks": []}
    assert site.get(ONE, headers=other).status_code == 404


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("origin", ORIGINS)
def test_only_the_tables_origin_may_read_signed_in_or_out(site, provider, path, origin):
    allowed = (TABLE, "true") if origin == TABLE else (None, None)
    _add_cube(site.world)
    _, me = _session(site, provider)

    signed_in = _ask(site, path, origin, me)
    assert (signed_in.status_code, _may_read(signed_in)) == (200, allowed)
    assert "Origin" in signed_in.headers.get_list("vary")
    for mode in ({}, {"Sec-Fetch-Mode": "navigate"}, {"Sec-Fetch-Mode": "cors"}):
        signed_out = _ask(site, path, origin, mode)
        assert (signed_out.status_code, _may_read(signed_out)) == (401, allowed)
        assert "location" not in signed_out.headers


@pytest.mark.parametrize("email, groups", [("stranger@x.org", (GROUP,)),
                                           ("me@example.org", ("other",))],
                         ids=["no account", "outside the group"])
def test_a_refused_sign_in_is_a_403_the_table_can_read(site, provider, email, groups):
    done, who = _session(site, provider, email=email, sub="u9", groups=groups)
    if done.status_code == 403:  # outside the group: no session was made
        handler = oidc.Signer(bytes.fromhex("ab" * 32))
        who = {"Cookie": f"{oidc.SESSION_COOKIE}=" + handler.seal(oidc.SESSION_COOKIE, {
            "sub": "u9", "email": email, "groups": list(groups), "exp": 2**40})}

    r = _ask(site, LISTING, TABLE, who)

    assert (r.status_code, _may_read(r)) == (403, (TABLE, "true"))


def test_the_table_can_read_no_other_route(site, provider):
    _, me = _session(site, provider)
    routes = [r for r in _declared_routes(site.app) if not TABLE_PATH.fullmatch(r)]
    assert len(routes) > 90  # positive control: the extraction found the surface
    # Some routes raise on a made-up id; that answer is a 500, asked like any other.
    client = TestClient(site.app, base_url=OWN, follow_redirects=False,
                        raise_server_exceptions=False)
    for who in (me, {}):
        for route in routes:
            for method in ("GET", "OPTIONS"):
                # An event stream never ends; nothing signed in asks for one.
                if route.endswith("/stream") and who:
                    continue
                r = client.request(method, route, headers={**who, "Origin": TABLE})
                assert _may_read(r) == (None, None), (method, route)


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("setting", [None, "", "  "])
def test_with_no_table_no_origin_may_read(site, provider, monkeypatch, path, setting):
    if setting is None:
        monkeypatch.delenv("MTGC_TABLE_URL")
    else:
        monkeypatch.setenv("MTGC_TABLE_URL", setting)
    _, me = _session(site, provider)
    for origin in ORIGINS:
        for who in (me, None):
            assert _may_read(_ask(site, path, origin, who)) == (None, None)


# --- in a browser ---------------------------------------------------------------

def _elsewhere():
    return Starlette(routes=[Route("/", lambda request: HTMLResponse("<!doctype html>"))])


_READ = """async url => {
    try {
        const r = await fetch(url, {credentials: "include"});
        return [r.status, await r.json()];
    } catch (e) {
        return e.name;
    }
}"""


def test_a_page_at_the_table_reads_them_and_a_page_elsewhere_none(
        tmp_path, monkeypatch, provider):
    monkeypatch.delenv("MTGC_MULTITENANT", raising=False)
    db = str(tmp_path / "c.sqlite")
    with closing(open_connection(db)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        conn.commit()
    world = World.__new__(World)
    world.path, world.number = db, 0
    _stock(world)
    _add_cube(world)
    provider.person = {"sub": "u1", "email": "me@example.org", "groups": [GROUP]}
    handler = oidc.Oidc(oidc.load_config(env_for(provider)))

    def origin_of(server):
        return "http://%s:%d" % server.server_address

    with serving_app(create_app(None, STATIC, db, oidc=handler)) as server, \
            serving_app(_elsewhere()) as table, serving_app(_elsewhere()) as stranger, \
            sync_playwright() as pw:
        site_at = origin_of(server)
        # The addresses are known only once the servers are listening.
        handler.cfg = dataclasses.replace(handler.cfg, redirect_url=f"{site_at}/auth/callback")
        monkeypatch.setenv("MTGC_TABLE_URL", origin_of(table))
        browser = pw.chromium.launch()
        page = browser.new_page()

        def read(at, path):
            page.goto(origin_of(at))
            return page.evaluate(_READ, site_at + path)

        assert read(table, LISTING)[0] == 401
        page.goto(f"{site_at}/auth/login?return_to=/health")
        status, listed = read(table, LISTING)
        assert (status, listed["decks"]) == (200, [
            {"id": 1, "name": "Goblins", "commander": "Zzz Chief", "cards": 4,
             "format": "commander", "half": False}])
        status, deck = read(table, ONE)
        assert (status, deck["name"]) == (200, "Goblins")
        assert deck["list"].startswith("Commander\n1 Zzz Chief (TST) ")
        assert read(table, CUBES) == [200, [{"id": 1, "name": "C", "packs": 0, "cards": 0}]]
        status, cube = read(table, CUBE)
        assert (status, cube["name"]) == (200, "C")
        assert read(table, "/api/decks") == "TypeError"
        assert read(table, "/api/cubes") == "TypeError"
        assert read(stranger, CUBES) == "TypeError"
        assert read(stranger, CUBE) == "TypeError"
        assert read(stranger, LISTING) == "TypeError"
        assert read(stranger, ONE) == "TypeError"
        browser.close()
