"""``PUT /api/play/drafts/{id}``, ``GET /api/drafts`` and ``GET /api/drafts/{id}``:
keeping every draft and its packs sent by the virtual table.

Covers every acceptance check of sp-yzdamr / #1048:
- Every kind (packs, solomon, booster, pick2, quick) for 2, 3 and 4 players, with quick bots.
- Idempotency, concurrent puts, old revision after newer, state transitions, malformed/oversized.
- Key auth (unset -> 404; no/wrong key, cookie, table origin -> same 401; key opens nothing else).
- Unknown owner, another account's cube, cube changed/deleted before vs after first arrival,
  unknown printing, bad finish, exceeding deal count, merging with a /draft-saved draft.
- Sealed means sealed: while under_way, no read, tool or refusal mentions any dealt card.
- Collection, holdings, deck assignments and movement_log identical before and after all of it.
"""

from __future__ import annotations

import concurrent.futures
import json
import logging
from contextlib import closing

import pytest
from starlette.testclient import TestClient

from mtg_collector import access, oidc
from mtg_collector.asgi_app import PUBLIC_ROUTES, create_app
from mtg_collector.cli.page_routes import DRAFT_PATH, INVITE_PATH
from mtg_collector.db import registry
from mtg_collector.services.drafts import MAX_TABLE_DRAFT_BYTES
from mtg_collector.table_access import TABLE_WRITE_PATH
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.fake_oidc import FakeProvider
from tests.test_access_identity import _token, _verifier
from tests.test_deck_status_filter import World
from tests.test_drafts import HELD_SQL
from tests.test_isolation_gate import STATIC, _declared_routes
from tests.test_oidc_signin import GROUP, env_for, sign_in

OWN = "https://magic.test"
TABLE = "https://play.magic.test"
TABLE_KEY = "super-secret-table-key-0123456789abcdef"


def _auth(key: str = TABLE_KEY) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _stock_cube(world: World, cube_id: int = 1, n_cards: int = 120, n_half_decks: int = 10):
    """Populate a cube with enough owned loose cards (120+ printings, 2 copies each) and
    half-decks to support every draft kind up to 4 players + bots."""
    world.run("INSERT INTO cubes (id, name, created_at, updated_at) "
              "VALUES (?, ?, 'now', 'now')", cube_id, f"Cube {cube_id}")
    printings = []
    for i in range(n_cards):
        pid = f"p{cube_id}-{i:03d}"
        name = f"SecretCard-{cube_id}-{i:03d}"
        finishes = ("nonfoil", "foil") if i < 5 else ("nonfoil",)
        world.card(pid, name, finishes=finishes)
        copies = world.own(pid, n=2)
        if i < 5:
            copies += world.own(pid, finish="foil", n=1)
        for cid in copies:
            world.run("INSERT INTO cube_copies (collection_id, cube_id) VALUES (?, ?)",
                      cid, cube_id)
        printings.append((pid, name))

    half_decks = []
    for j in range(n_half_decks):
        deck_id = cube_id * 100 + j + 1
        dname = f"HalfDeck-{cube_id}-{j + 1}"
        world.run("INSERT INTO decks (id, name, state_id, created_at, updated_at) "
                  "VALUES (?, ?, 2, 'now', 'now')", deck_id, dname)
        cid = world.own(printings[j][0], n=1)
        world.repo(lambda repo, d=deck_id, c=cid: repo.add_cards(d, c))
        world.run("INSERT INTO cube_packs (cube_id, deck_id) VALUES (?, ?)", cube_id, deck_id)
        half_decks.append((deck_id, dname))

    return printings, half_decks


def _snapshot(world: World):
    return [world.run(sql) for sql in HELD_SQL]


def _make_card_draft(
    *, owner="u1", cube=1, kind="booster", made="2027-01-02", rev=1, state="under_way",
    players=None, packs=None,
):
    if players is None:
        players = [{"seat": 0, "name": "You", "bot": False},
                   {"seat": 1, "name": "Bo", "bot": False}]
    return {
        "v": 1, "rev": rev, "owner": owner, "cube": cube, "kind": kind,
        "made": made, "state": state, "players": players, "packs": packs or [],
        "half_decks": [],
    }


def _pack(number: int, rnd: int, seat: int | None, state: str, cards: list[dict]) -> dict:
    return {"number": number, "round": rnd, "seat": seat, "state": state, "cards": cards}


def _card(pid: str, finish: str = "nonfoil", taken_by: int | None = None,
          pick: int | None = None) -> dict:
    return {"printing": pid, "finish": finish, "taken_by": taken_by, "pick": pick}


@pytest.fixture
def provider():
    with FakeProvider() as p:
        yield p


@pytest.fixture
def site(tmp_path, monkeypatch, provider):
    """Multi-tenant OIDC app with two signed-in accounts (alice=u1, bob=u2) and MTGC_TABLE_KEY."""
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.setenv("MTGC_TABLE_URL", TABLE)
    monkeypatch.setenv("MTGC_TABLE_KEY", TABLE_KEY)
    with closing(registry.open_registry()) as reg:
        alice_id = registry.create_tenant(reg, "alice@example.org")
        bob_id = registry.create_tenant(reg, "bob@example.org")
    alice_world = World(str(paths.tenant_db_file(alice_id)))
    bob_world = World(str(paths.tenant_db_file(bob_id)))
    alice_cards, alice_halves = _stock_cube(alice_world, cube_id=1)
    bob_cards, bob_halves = _stock_cube(bob_world, cube_id=2, n_cards=20, n_half_decks=4)

    env = env_for(provider, MTGC_MCP_RESOURCE="https://magic.test/mcp")
    handler = oidc.Oidc(oidc.load_config(env))
    app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                     resolver=MultiTenantResolver(_verifier(), oidc=handler),
                     multi=True, oidc=handler)
    client = TestClient(app, base_url=OWN, follow_redirects=False)

    # Sign both users in once so Pocket ID subjects u1 and u2 are bound in registry.sqlite.
    def _login(email, sub, code):
        done = sign_in(client, provider, [GROUP], code=code, sub=sub, email=email)
        assert done.status_code == 303
        cookie = client.cookies.get(oidc.SESSION_COOKIE)
        client.cookies.clear()
        hdrs = {"Cookie": f"{oidc.SESSION_COOKIE}={cookie}"}
        # One authenticated read claims the invitation for (issuer, sub).
        assert client.get("/api/cubes", headers=hdrs).status_code == 200
        return hdrs

    alice_hdrs = _login("alice@example.org", "u1", "c1")
    bob_hdrs = _login("bob@example.org", "u2", "c2")

    client.alice_world = alice_world
    client.bob_world = bob_world
    client.alice_hdrs = alice_hdrs
    client.bob_hdrs = bob_hdrs
    client.alice_cards = alice_cards
    client.alice_halves = alice_halves
    client.bob_cards = bob_cards
    client.bob_halves = bob_halves
    client.home = tmp_path
    return client


# --- Every draft kind for 2, 3 and 4 players (plus quick bots) -------------------

@pytest.mark.parametrize("kind, pack_size, rounds_per_seat", [
    ("booster", 15, 3),
    ("pick2", 15, 3),
    ("solomon", 8, 2),
    ("quick", 15, 3),
])
@pytest.mark.parametrize("humans", [2, 3, 4])
def test_every_card_draft_kind_for_2_3_4_players_and_quick_bots(
    site, kind, pack_size, rounds_per_seat, humans
):
    before = _snapshot(site.alice_world)
    players = [{"seat": s, "name": f"Player {s}", "bot": False} for s in range(humans)]
    if kind == "quick":
        # Quick draft fills remaining pod seats with bots (total 4, 6 or 8 seats).
        for b in range(humans):
            players.append({"seat": humans + b, "name": f"Bot {b + 1}", "bot": True})
    seats = len(players)

    # Deal unique cards across every pack (within cube deal=2 per printing).
    pool = [pid for pid, _ in site.alice_cards for _ in range(2)]
    idx = 0
    sealed_packs, drafted_packs = [], []
    pnum = 1
    for rnd in range(1, rounds_per_seat + 1):
        for s in range(seats):
            if idx + pack_size > len(pool):
                break
            dealt = pool[idx:idx + pack_size]
            idx += pack_size
            sealed_packs.append(_pack(pnum, rnd, s, "sealed", [_card(p) for p in dealt]))
            drafted_packs.append(_pack(
                pnum, rnd, s, "drafted",
                [_card(p, taken_by=(s + i) % seats, pick=i + 1) for i, p in enumerate(dealt)]))
            pnum += 1

    table_id = f"{kind}-{humans}"
    # 1. Start under_way
    r1 = site.put(f"/api/play/drafts/{table_id}",
                  json=_make_card_draft(kind=kind, rev=1, state="under_way",
                                        players=players, packs=sealed_packs),
                  headers=_auth())
    assert r1.status_code == 200, r1.text
    draft_id = r1.json()["draft_id"]
    assert r1.json() == {"draft_id": draft_id, "rev": 1, "changed": True}

    got_under = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert got_under["state"] == "under_way"
    assert got_under["kind"] == kind
    assert len(got_under["players"]) == seats
    assert sum(1 for p in got_under["players"] if p["bot"]) == (humans if kind == "quick" else 0)
    assert len(got_under["packs"]) == len(sealed_packs)
    assert all(p["state"] == "sealed" and p["card_count"] == pack_size and p["cards"] is None
               for p in got_under["packs"])

    # 2. Finish -> over
    r2 = site.put(f"/api/play/drafts/{table_id}",
                  json=_make_card_draft(kind=kind, rev=2, state="over",
                                        players=players, packs=drafted_packs),
                  headers=_auth())
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"draft_id": draft_id, "rev": 2, "changed": True}

    got_over = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert got_over["state"] == "over"
    assert all(p["state"] == "drafted" and len(p["cards"]) == pack_size
               for p in got_over["packs"])
    # Verify bots' packs are kept too.
    if kind == "quick":
        bot_seats = {p["seat"] for p in players if p["bot"]}
        assert any(p["seat"] in bot_seats for p in got_over["packs"])
    # Collection, holdings, deck assignments and movement log untouched.
    assert _snapshot(site.alice_world) == before


@pytest.mark.parametrize("humans", [2, 3, 4])
def test_pack_draft_for_2_3_4_players_lists_half_decks_and_makes_no_packs(site, humans):
    before = _snapshot(site.alice_world)
    players = [{"seat": s, "name": f"Player {s}", "bot": False} for s in range(humans)]
    laid_out = site.alice_halves[:humans * 2 + 2]
    under_halves = [{"deck_id": did, "taken_by": None} for did, _ in laid_out]
    over_halves = [
        {"deck_id": did, "taken_by": (i // 2 if i < humans * 2 else None)}
        for i, (did, _) in enumerate(laid_out)
    ]

    body1 = {"v": 1, "rev": 1, "owner": "u1", "cube": 1, "kind": "packs",
             "made": "2027-01-02", "state": "under_way", "players": players,
             "packs": [], "half_decks": under_halves}
    r1 = site.put(f"/api/play/drafts/packs-{humans}", json=body1, headers=_auth())
    assert r1.status_code == 200, r1.text
    draft_id = r1.json()["draft_id"]

    body2 = {**body1, "rev": 2, "state": "over", "half_decks": over_halves}
    r2 = site.put(f"/api/play/drafts/packs-{humans}", json=body2, headers=_auth())
    assert r2.status_code == 200, r2.text

    got = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert got["kind"] == "packs"
    assert got["packs"] == []
    assert site.alice_world.run("SELECT COUNT(*) FROM draft_packs")[0][0] == 0
    assert [(h["deck_id"], h["name"], h["taken_by"]) for h in got["half_decks"]] == [
        (did, name, (i // 2 if i < humans * 2 else None))
        for i, (did, name) in enumerate(laid_out)
    ]
    assert _snapshot(site.alice_world) == before


def test_abandoned_draft_and_unused_seat_packs(site):
    before = _snapshot(site.alice_world)
    p0, p1 = site.alice_cards[0][0], site.alice_cards[1][0]
    players = [{"seat": 0, "name": "You", "bot": False},
               {"seat": 1, "name": "Bo", "bot": False}]
    # Pack 1 sealed, pack 2 unused (seat never taken) while under way.
    r1 = site.put("/api/play/drafts/ab-1", json=_make_card_draft(
        rev=1, state="under_way", players=players,
        packs=[_pack(1, 1, 0, "sealed", [_card(p0)]),
               _pack(2, 1, 1, "unused", [_card(p1)])]), headers=_auth())
    assert r1.status_code == 200, r1.text
    did = r1.json()["draft_id"]

    # While under way, even the unused pack stays sealed (cards: None).
    got = site.get(f"/api/drafts/{did}", headers=site.alice_hdrs).json()
    assert [(p["state"], p["cards"]) for p in got["packs"]] == [
        ("sealed", None), ("unused", None)]

    # Abandoned: every pack is unused, and cannot transition back.
    r2 = site.put("/api/play/drafts/ab-1", json=_make_card_draft(
        rev=2, state="abandoned", players=players,
        packs=[_pack(1, 1, 0, "unused", [_card(p0)]),
               _pack(2, 1, 1, "unused", [_card(p1)])]), headers=_auth())
    assert r2.status_code == 200, r2.text
    got2 = site.get(f"/api/drafts/{did}", headers=site.alice_hdrs).json()
    assert got2["state"] == "abandoned"
    assert [p["state"] for p in got2["packs"]] == ["unused", "unused"]

    # Cannot revive an abandoned draft with a higher rev.
    r3 = site.put("/api/play/drafts/ab-1", json=_make_card_draft(
        rev=3, state="under_way", players=players,
        packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]), headers=_auth())
    assert r3.status_code == 409
    assert _snapshot(site.alice_world) == before


# --- Idempotency, concurrency, ordering, state transitions, malformed/oversized ---

def test_idempotency_stale_rev_and_no_going_back_from_over(site):
    before = _snapshot(site.alice_world)
    p0 = site.alice_cards[0][0]
    under = _make_card_draft(rev=1, state="under_way",
                             packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])
    over = _make_card_draft(rev=2, state="over",
                            packs=[_pack(1, 1, 0, "drafted", [_card(p0, taken_by=0, pick=1)])])

    # Same request twice: second changes nothing.
    r1 = site.put("/api/play/drafts/idem-1", json=under, headers=_auth())
    r1_dup = site.put("/api/play/drafts/idem-1", json=under, headers=_auth())
    assert r1.status_code == 200 and r1.json()["changed"] is True
    assert r1_dup.status_code == 200 and r1_dup.json() == {
        "draft_id": r1.json()["draft_id"], "rev": 1, "changed": False}

    # Newer rev brings draft to over.
    r2 = site.put("/api/play/drafts/idem-1", json=over, headers=_auth())
    assert r2.status_code == 200 and r2.json()["changed"] is True

    # Old rev (1 < 2) arriving after newer (over): 200 OK, changes nothing!
    r_old = site.put("/api/play/drafts/idem-1", json=under, headers=_auth())
    assert r_old.status_code == 200 and r_old.json() == {
        "draft_id": r1.json()["draft_id"], "rev": 2, "changed": False}
    got = site.get(f"/api/drafts/{r1.json()['draft_id']}", headers=site.alice_hdrs).json()
    assert got["state"] == "over"

    # Newer rev (3 > 2) trying to go back from over to under_way: 409!
    back = _make_card_draft(rev=3, state="under_way",
                            packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])
    r_back = site.put("/api/play/drafts/idem-1", json=back, headers=_auth())
    assert r_back.status_code == 409
    assert site.get(f"/api/drafts/{r1.json()['draft_id']}",
                    headers=site.alice_hdrs).json()["state"] == "over"
    assert _snapshot(site.alice_world) == before


def test_two_concurrent_puts_produce_one_draft(site):
    p0 = site.alice_cards[0][0]
    body = _make_card_draft(rev=1, state="under_way",
                            packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])

    def send():
        return site.put("/api/play/drafts/race-1", json=body, headers=_auth())

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1, f2 = pool.submit(send), pool.submit(send)
        r1, r2 = f1.result(), f2.result()

    assert (r1.status_code, r2.status_code) == (200, 200)
    assert r1.json()["draft_id"] == r2.json()["draft_id"]
    assert sorted([r1.json()["changed"], r2.json()["changed"]]) == [False, True]
    assert site.alice_world.run("SELECT COUNT(*) FROM drafts WHERE table_id = 'race-1'")[0][0] == 1
    assert site.alice_world.run("SELECT COUNT(*) FROM draft_packs")[0][0] == 1


@pytest.mark.parametrize("raw, status", [
    (b"{", 400),
    (b"", 400),
    (b"[]", 400),
    (b"[" * 50000, 400),
    (b"{" + b" " * MAX_TABLE_DRAFT_BYTES + b"}", 413),
], ids=["cut short", "empty", "list", "too deep", "too large"])
def test_cut_short_malformed_and_oversized_bodies_are_refused(site, raw, status):
    r = site.put("/api/play/drafts/bad-raw", content=raw,
                 headers={**_auth(), "Content-Type": "application/json"})
    assert r.status_code == status
    assert site.alice_world.run("SELECT COUNT(*) FROM drafts")[0][0] == 0


def test_missing_or_extra_keys_anywhere_in_body_are_refused(site):
    p0 = site.alice_cards[0][0]
    base = _make_card_draft(rev=1, state="under_way",
                            packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])
    bad_bodies = [
        {**base, "extra": 1},
        {k: v for k, v in base.items() if k != "rev"},
        {k: v for k, v in base.items() if k != "owner"},
        {**base, "players": [{"seat": 0, "name": "You"}]},  # missing bot
        {**base, "players": [{"seat": 0, "name": "You", "bot": False, "x": 1}]},
        {**base, "packs": [{k: v for k, v in base["packs"][0].items() if k != "round"}]},
        {**base, "packs": [{**base["packs"][0], "extra": 1}]},
        {**base, "packs": [{**base["packs"][0], "cards": [{"printing": p0, "finish": "nonfoil"}]}]},
        {**base, "packs": [{**base["packs"][0], "cards": [{**_card(p0), "x": 1}]}]},
        # Pack draft with packs, or card draft with half_decks
        {**base, "kind": "packs", "half_decks": [{"deck_id": site.alice_halves[0][0], "taken_by": 0}]},
        {**base, "half_decks": [{"deck_id": site.alice_halves[0][0], "taken_by": 0}]},
        {**base, "kind": "packs", "packs": [], "half_decks": [{"deck_id": site.alice_halves[0][0]}]},
        {**base, "kind": "packs", "packs": [], "half_decks": [
            {"deck_id": site.alice_halves[0][0], "taken_by": 0, "extra": 1}]},
    ]
    for payload in bad_bodies:
        r = site.put("/api/play/drafts/bad-keys", json=payload, headers=_auth())
        assert r.status_code == 400, payload
    assert site.alice_world.run("SELECT COUNT(*) FROM drafts")[0][0] == 0


# --- Auth, key isolation, 404 when unset, no CORS on write path ------------------

def test_without_table_key_set_writing_addresses_are_404(site, monkeypatch):
    p0 = site.alice_cards[0][0]
    body = _make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])
    for val in (None, "", "   "):
        if val is None:
            monkeypatch.delenv("MTGC_TABLE_KEY", raising=False)
        else:
            monkeypatch.setenv("MTGC_TABLE_KEY", val)
        for hdrs in ({}, _auth(), site.alice_hdrs, {"Origin": TABLE}):
            r = site.put("/api/play/drafts/no-key", json=body, headers=hdrs)
            assert r.status_code == 404
            assert "access-control-allow-origin" not in r.headers


def test_wrong_auth_gives_identical_401_whether_draft_exists_or_not_and_never_logs_key(
    site, caplog
):
    caplog.set_level(logging.DEBUG)
    p0 = site.alice_cards[0][0]
    body = _make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(p0)])])

    # Create one draft so we can compare existing vs non-existing paths.
    assert site.put("/api/play/drafts/exists", json=body, headers=_auth()).status_code == 200

    bad_headers = [
        {},
        _auth("wrong-key-entirely"),
        {"Authorization": f"Basic {TABLE_KEY}"},
        site.alice_hdrs,
        {**site.alice_hdrs, "Origin": OWN},
        {**site.alice_hdrs, "Origin": TABLE},
        {"Origin": TABLE},
        {access.HEADER: _token("alice@example.org")},
    ]
    answers = set()
    for path in ("/api/play/drafts/exists", "/api/play/drafts/does-not-exist"):
        for hdrs in bad_headers:
            r = site.put(path, json=body, headers=hdrs)
            assert r.status_code == 401, (path, hdrs, r.status_code)
            assert "access-control-allow-origin" not in r.headers
            assert "access-control-allow-credentials" not in r.headers
            assert TABLE_KEY not in r.text
            answers.add((r.status_code, r.text))
    assert len(answers) == 1
    assert TABLE_KEY not in caplog.text


def test_table_key_opens_only_table_write_addresses_and_no_other_route(site):
    routes = [r for r in _declared_routes(site.app)
              if not TABLE_WRITE_PATH.fullmatch(r)
              and r not in PUBLIC_ROUTES
              and not DRAFT_PATH.fullmatch(r)
              and not INVITE_PATH.fullmatch(r)]
    assert len(routes) > 90
    for route in routes:
        r = site.get(route, headers=_auth())
        assert r.status_code in (303, 401), f"GET {route} with table key -> {r.status_code}"
        assert TABLE_KEY not in r.text
    for route in ("/api/drafts", "/api/decks", "/api/cubes",
                  "/api/play/decks", "/api/play/cubes", "/mcp"):
        assert site.get(route, headers=_auth()).status_code == 401
    # Even a valid PUT to /api/play/drafts/{id} with Origin: TABLE has no CORS headers.
    p0 = site.alice_cards[0][0]
    r = site.put("/api/play/drafts/cors-check",
                 json=_make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]),
                 headers={**_auth(), "Origin": TABLE})
    assert r.status_code == 200
    assert "access-control-allow-origin" not in r.headers
    assert "access-control-allow-credentials" not in r.headers
    assert TABLE_KEY not in r.text


# --- Owner, cube ownership, deleted cube, unknown printing, deal check -----------

def test_unknown_owner_other_accounts_cube_deleted_cube_and_unknown_printing(site):
    p0, p0_name = site.alice_cards[0]
    # 1. Unknown owner subject -> 403
    r = site.put("/api/play/drafts/x1",
                 json=_make_card_draft(owner="nobody-sub",
                                       packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]),
                 headers=_auth())
    assert r.status_code == 403

    # 2. Another account's cube (bob's cube 2 sent under alice's sub u1) -> 404
    r = site.put("/api/play/drafts/x2",
                 json=_make_card_draft(owner="u1", cube=2,
                                       packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]),
                 headers=_auth())
    assert r.status_code == 404

    # 3. Unknown printing -> 400, and printing id does NOT appear in error
    bogus_pid = "unknown-printing-xyz-999"
    r = site.put("/api/play/drafts/x3",
                 json=_make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(bogus_pid)])]),
                 headers=_auth())
    assert r.status_code == 400
    assert bogus_pid not in r.text

    # 4. Bad finish -> 400, and neither card name nor printing appears in error
    p5, p5_name = site.alice_cards[5]  # nonfoil only
    r = site.put("/api/play/drafts/x4",
                 json=_make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(p5, "foil")])]),
                 headers=_auth())
    assert r.status_code == 400
    assert p5 not in r.text and p5_name not in r.text

    # 5. Exceeds deal count (cube holds 2 nonfoil copies of p0; dealing 3 fails)
    r = site.put("/api/play/drafts/x5",
                 json=_make_card_draft(packs=[
                     _pack(1, 1, 0, "sealed", [_card(p0), _card(p0)]),
                     _pack(2, 1, 1, "sealed", [_card(p0)]),
                 ]),
                 headers=_auth())
    assert r.status_code == 400
    assert p0 not in r.text and p0_name not in r.text

    # Nothing was written by any refusal.
    assert site.alice_world.run("SELECT COUNT(*) FROM drafts")[0][0] == 0

    # 6. Cube deleted AFTER draft first arrives: later update still succeeds and packs survive!
    r_start = site.put("/api/play/drafts/survive-1",
                       json=_make_card_draft(rev=1, state="under_way",
                                             packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]),
                       headers=_auth())
    assert r_start.status_code == 200
    draft_id = r_start.json()["draft_id"]

    # Delete cube 1 (and release its copies).
    r_del = site.delete("/api/cubes/1?packs=detach",
                        headers={**site.alice_hdrs, "Origin": OWN})
    assert r_del.status_code == 200, r_del.text

    # A brand-new draft for the deleted cube 1 is refused (404).
    r_new = site.put("/api/play/drafts/after-del",
                     json=_make_card_draft(rev=1, state="under_way",
                                           packs=[_pack(1, 1, 0, "sealed", [_card(p0)])]),
                     headers=_auth())
    assert r_new.status_code == 404

    # But updating the draft that ALREADY arrived before deletion succeeds!
    r_finish = site.put("/api/play/drafts/survive-1",
                        json=_make_card_draft(
                            rev=2, state="over",
                            packs=[_pack(1, 1, 0, "drafted", [_card(p0, taken_by=0, pick=1)])]),
                        headers=_auth())
    assert r_finish.status_code == 200, r_finish.text
    got = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert got["cube_id"] is None
    assert got["state"] == "over"
    assert got["packs"][0]["cards"][0]["printing_id"] == p0


def test_source_rule_deal_limit_is_enforced_at_first_arrival_only(site):
    # Add a source rule limiting commons to 1 copy dealt (even though cube holds 2 nonfoil + 1 foil).
    p0 = site.alice_cards[0][0]
    site.alice_world.run(
        "UPDATE cubes SET rule_set_code = 'tst', rule_no_basics = 1, rule_common = 1, "
        "rule_uncommon = 1, rule_rare = 1, rule_mythic = 1 WHERE id = 1")
    # Dealing 2 nonfoil of p0 exceeds deal=1 -> refused.
    r_bad = site.put("/api/play/drafts/rule-bad",
                     json=_make_card_draft(packs=[
                         _pack(1, 1, 0, "sealed", [_card(p0), _card(p0)])]),
                     headers=_auth())
    assert r_bad.status_code == 400
    assert p0 not in r_bad.text
    # Dealing 1 foil of p0 (deal=1 for foil under rule of 1) succeeds.
    r_ok = site.put("/api/play/drafts/rule-ok",
                    json=_make_card_draft(packs=[
                        _pack(1, 1, 0, "sealed", [_card(p0, "foil")])]),
                    headers=_auth())
    assert r_ok.status_code == 200


# --- Merging with /draft-saved draft & deletion ----------------------------------

def test_draft_saved_from_link_merges_into_one_record_and_delete_removes_packs(site):
    p0, _ = site.alice_cards[0]
    # Save from the /draft#... link first.
    saved = site.post("/api/drafts", json={"draft": {
        "v": 1, "draft": "merged-1", "cube": 1, "kind": "booster", "made": "2027-01-01",
        "players": [{"seat": 0, "name": "Ana", "packs": [], "side": [], "basics": {},
                     "main": [[p0, "nonfoil", 1]]}],
    }}, headers={**site.alice_hdrs, "Origin": OWN})
    assert saved.status_code == 200, saved.text
    draft_id = saved.json()["draft_id"]

    # Draft saved before table push has state=over and packs=[].
    before_merge = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert before_merge["state"] == "over"
    assert before_merge["packs"] == []
    deck_id = before_merge["players"][0]["deck_id"]
    assert deck_id is not None

    # Table sends the same draft under the same table_id -> ONE record, decks kept, packs added!
    r = site.put("/api/play/drafts/merged-1",
                 json=_make_card_draft(
                     rev=1, state="over", made="2027-01-01",
                     players=[{"seat": 0, "name": "Ana", "bot": False},
                              {"seat": 1, "name": "Bot 1", "bot": True}],
                     packs=[_pack(1, 1, 0, "drafted", [_card(p0, taken_by=0, pick=1)])]),
                 headers=_auth())
    assert r.status_code == 200, r.text
    assert r.json()["draft_id"] == draft_id
    assert site.alice_world.run("SELECT COUNT(*) FROM drafts")[0][0] == 1

    after_merge = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert after_merge["players"][0]["deck_id"] == deck_id
    assert after_merge["players"][1]["bot"] is True
    assert len(after_merge["packs"]) == 1
    assert after_merge["packs"][0]["cards"][0]["printing_id"] == p0

    # Deleting the draft deletes its packs and decks too.
    r_del = site.delete(f"/api/drafts/{draft_id}",
                        headers={**site.alice_hdrs, "Origin": OWN})
    assert r_del.status_code == 200
    assert site.alice_world.run("SELECT COUNT(*) FROM draft_packs")[0][0] == 0
    assert site.alice_world.run("SELECT COUNT(*) FROM draft_pack_cards")[0][0] == 0


# --- Sealed means sealed: exhaustive search across reads, tools & refusals -------

def test_sealed_means_sealed_across_every_read_and_refusal(site):
    dealt = site.alice_cards[:16]
    # Pack 1 (sealed, human), Pack 2 (sealed, bot), Pack 3 (unused, untaken seat).
    players = [
        {"seat": 0, "name": "Alice", "bot": False},
        {"seat": 1, "name": "Bot 1", "bot": True},
        {"seat": 2, "name": "Empty", "bot": False},
    ]
    packs = [
        _pack(1, 1, 0, "sealed", [_card(pid) for pid, _ in dealt[:6]]),
        _pack(2, 1, 1, "sealed", [_card(pid) for pid, _ in dealt[6:12]]),
        _pack(3, 1, 2, "unused", [_card(pid) for pid, _ in dealt[12:16]]),
    ]
    r = site.put("/api/play/drafts/secret-1",
                 json=_make_card_draft(kind="quick", rev=1, state="under_way",
                                       players=players, packs=packs),
                 headers=_auth())
    assert r.status_code == 200, r.text
    draft_id = r.json()["draft_id"]

    # Every read and refusal while under way.
    responses = [
        r.text,
        site.get("/api/drafts", headers=site.alice_hdrs).text,
        site.get("/api/drafts?cube_id=1", headers=site.alice_hdrs).text,
        site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).text,
        site.get(f"/api/drafts/{draft_id}/pull", headers=site.alice_hdrs).text,
        site.post(f"/api/drafts/{draft_id}/pull",
                  json={"line": "x", "ticked": True},
                  headers={**site.alice_hdrs, "Origin": OWN}).text,
        site.get("/api/decks", headers=site.alice_hdrs).text,
        site.get("/api/play/decks", headers=site.alice_hdrs).text,
        # Refusals while under way (bad finish, unknown printing, deal exceeded, kind mismatch).
        site.put("/api/play/drafts/secret-2",
                 json=_make_card_draft(packs=[_pack(1, 1, 0, "sealed", [_card(dealt[5][0], "foil")])]),
                 headers=_auth()).text,
        site.put("/api/play/drafts/secret-3",
                 json=_make_card_draft(packs=[
                     _pack(1, 1, 0, "sealed", [_card(dealt[0][0])] * 3)]),
                 headers=_auth()).text,
        site.put("/api/play/drafts/secret-1",
                 json=_make_card_draft(kind="booster", rev=2, state="under_way",
                                       players=players, packs=packs),
                 headers=_auth()).text,
    ]
    combined = "\n".join(responses)
    for pid, name in dealt:
        assert pid not in combined, f"leaked printing {pid}"
        assert name not in combined, f"leaked card name {name}"

    # Verify non-secret pack metadata IS present while sealed.
    got = site.get(f"/api/drafts/{draft_id}", headers=site.alice_hdrs).json()
    assert [(p["number"], p["round"], p["seat"], p["state"], p["card_count"], p["cards"])
            for p in got["packs"]] == [
        (1, 1, 0, "sealed", 6, None),
        (2, 1, 1, "sealed", 6, None),
        (3, 1, 2, "unused", 4, None),
    ]

    # Filter GET /api/drafts by cube_id works and rejects bad cube_id.
    assert [d["id"] for d in site.get("/api/drafts?cube_id=1",
                                      headers=site.alice_hdrs).json()] == [draft_id]
    assert site.get("/api/drafts?cube_id=999", headers=site.alice_hdrs).json() == []
    assert site.get("/api/drafts?cube_id=abc", headers=site.alice_hdrs).status_code == 400
    assert site.get("/api/drafts/999999", headers=site.alice_hdrs).status_code == 404
    # Bob sees none of Alice's drafts.
    assert site.get("/api/drafts", headers=site.bob_hdrs).json() == []
    assert site.get(f"/api/drafts/{draft_id}", headers=site.bob_hdrs).status_code == 404
