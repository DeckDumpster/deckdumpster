"""The world /mcp is tested in: two tenants behind the multi-tenant app and a fake issuer.

Alice's tenant is the checked-in fixture catalogue, migrated to the current schema and
given a few copies; bobby's is empty. Used by the in-process tool tests and by the
conformance run against a real listener.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from mtg_collector import oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import CollectionEntry, CollectionRepository
from mtg_collector.db.schema import init_db
from mtg_collector.services.pack_generator import PackGenerator
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.fake_oidc import FakeProvider
from tests.test_access_identity import _verifier
from tests.test_oidc_signin import GROUP, env_for

RESOURCE = "https://magic.test/mcp"
EMAILS = {"alice": "me@example.org", "bobby": "b@x.org"}

#: Nonfoil creature printings of distinct cards alice holds, and how many copies of each.
HELD = (2, 1, 1)


@pytest.fixture(scope="module")
def template(tmp_path_factory, db_pool, migrated_fixture_db):
    """(home, ids, held): one built world for a module's tests to copy."""
    home = tmp_path_factory.mktemp("mcp-home")
    copied = []

    def copy(source, target):
        copied.append(db_pool.copy(source, target))

    ids, held = build_home(home, migrated_fixture_db, copy)
    yield home, ids, held
    for target in copied:
        db_pool.release(target)


@pytest.fixture(scope="module")
def provider():
    with FakeProvider() as p:
        yield p


def build_home(home: Path, catalogue: Path, copy=shutil.copyfile) -> tuple[dict, list[dict]]:
    """Write the registry and both tenant databases under ``home``.

    ``catalogue`` is the fixture at the current schema, and ``copy(source, target)``
    puts it in place. Returns ({handle: database_id}, the cards alice holds). Built
    once and copied per test: creating the databases costs far more than a test may.
    """
    with pytest.MonkeyPatch.context() as env:
        env.setenv("MTGC_HOME", str(home))
        reg = registry.open_registry()
        ids = {}
        for handle, email in EMAILS.items():
            ids[handle] = registry.create_tenant(reg, handle)
            registry.add_identity(reg, handle, email)
        reg.close()
        for sibling in paths.tenant_sqlite_siblings(ids["alice"]):
            sibling.unlink(missing_ok=True)
        target = paths.tenant_db_file(ids["alice"])
        copy(catalogue, target)
        held = _seed(target)
    return ids, held


def _seed(target: Path) -> list[dict]:
    with closing(open_connection(str(target), wal=False)) as conn:
        init_db(conn)
        rows = conn.execute(
            """SELECT p.printing_id, p.oracle_id, c.name FROM printings p
               JOIN cards c ON p.oracle_id = c.oracle_id
               WHERE c.type_line LIKE 'Creature%' AND p.finishes LIKE '%"nonfoil"%'
                 AND json_extract(c.legalities, '$.commander') = 'legal'
               GROUP BY p.oracle_id ORDER BY c.name, p.printing_id LIMIT ?""",
            (len(HELD),),
        ).fetchall()
        held = []
        repo = CollectionRepository(conn)
        for row, copies in zip(rows, HELD, strict=True):
            ids = [
                repo.add(CollectionEntry(id=None, printing_id=row["printing_id"],
                                         finish="nonfoil", condition="Near Mint",
                                         source="test"))
                for _ in range(copies)
            ]
            held.append({**dict(row), "copy_ids": ids})
        conn.commit()
    return held


def build_app(home: Path, monkeypatch, provider, template_home: Path, copy=shutil.copyfile,
              generator=None):
    """The multi-tenant app, resource server on, over a copy of ``template_home``.

    ``generator`` is the server's booster data, as ``run`` hands it to the app.
    """
    shutil.copytree(
        template_home, home, dirs_exist_ok=True,
        copy_function=lambda src, dst: (copy if src.endswith(".sqlite") else shutil.copy2)(
            Path(src), Path(dst)))
    monkeypatch.setenv("MTGC_HOME", str(home))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.setattr(cps, "_shared_db_path", None)
    static = home / "static"
    static.mkdir()
    handler = oidc.Oidc(oidc.load_config(env_for(provider, MTGC_MCP_RESOURCE=RESOURCE)))
    return create_app(generator, static, str(home / "legacy.sqlite"),
                      resolver=MultiTenantResolver(_verifier(), oidc=handler),
                      multi=True, oidc=handler)


def token_for(provider, handle: str) -> str:
    return provider.access_token(aud=RESOURCE, sub=handle, email=EMAILS[handle],
                                 groups=[GROUP])


def query(db_file, sql: str, params=()) -> list[tuple]:
    with closing(sqlite3.connect(db_file)) as conn:
        return conn.execute(sql, params).fetchall()


def execute(db_file, sql: str, params=()) -> None:
    with closing(sqlite3.connect(db_file)) as conn:
        conn.execute(sql, params)
        conn.commit()


INVALID_PARAMS = -32602


class World:
    def __init__(self, client, provider, ids, held):
        self.client = client
        self.ids = ids
        self.two, self.one, self.other = held
        self.tokens = {h: token_for(provider, h) for h in ids}
        self.db = str(paths.tenant_db_file(ids["alice"]))

    def rpc(self, method, params=None, who="alice"):
        r = self.client.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
            headers={"Accept": "application/json",
                     "Authorization": f"Bearer {self.tokens[who]}"})
        assert r.headers["content-type"].startswith("application/json"), (r.status_code, r.text)
        return r.json()

    def call(self, tool, who="alice", **arguments):
        body = self.rpc("tools/call", {"name": tool, "arguments": arguments}, who)
        assert "result" in body, body
        return body["result"]

    def ok(self, tool, who="alice", **arguments):
        result = self.call(tool, who, **arguments)
        assert not result.get("isError"), result["content"][0]["text"]
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        return result["structuredContent"]

    def refused(self, tool, who="alice", **arguments):
        result = self.call(tool, who, **arguments)
        assert result.get("isError") is True, result
        return result["content"][0]["text"]

    def deck(self, name="Deck", **arguments):
        return self.ok("create_deck", name=name, **arguments)["deck"]["id"]

    def line(self, card, qty=1, **extra):
        return {"printing_id": card["printing_id"], "qty": qty, **extra}

    def api(self, method, url, **kwargs):
        r = self.client.request(
            method, url, headers={"Authorization": f"Bearer {self.tokens['alice']}"}, **kwargs)
        assert r.is_success, r.text
        return r.json()

    def built_deck(self, name="Loose"):
        """A constructed deck made the way the web makes one: no plan, no copies."""
        return self.api("POST", "/api/decks", json={"name": name, "state": "constructed"})["id"]

    def add_copies(self, deck, ids, zone="mainboard"):
        self.api("POST", f"/api/decks/{deck}/cards",
                 json={"collection_ids": ids, "zone": zone})

    def plan(self, deck, card, qty=1):
        execute(
            self.db, "INSERT INTO deck_expected_cards (deck_id, printing_id, zone, quantity, "
                     "finish) VALUES (?, ?, 'mainboard', ?, 'nonfoil')",
            (deck, card["printing_id"], qty))

    def snapshot(self):
        return [query(self.db, f"SELECT * FROM {t} ORDER BY id")
                for t in ("decks", "deck_expected_cards", "deck_cards", "movement_log")]


@pytest.fixture
def world(tmp_path, monkeypatch, template, provider, copy_db, migrated_fixture_db):
    template_home, ids, held = template
    app = build_app(tmp_path, monkeypatch, provider, template_home, copy_db,
                    generator=PackGenerator(str(migrated_fixture_db)))
    with TestClient(app, base_url="https://magic.test", follow_redirects=False) as client:
        yield World(client, provider, ids, held)


def _copies(world, card):
    return world.ok("get_card", printing_id=card["printing_id"])["copies"]


def _page(world, method, url, **kwargs):
    return world.client.request(
        method, url, headers={"Authorization": f"Bearer {world.tokens['alice']}"}, **kwargs)


def _status(world, copy_id):
    ((status,),) = query(
        world.db, "SELECT status FROM collection WHERE id = ?", (copy_id,))
    return status


def _exists(world, copy_id):
    return bool(query(world.db, "SELECT 1 FROM collection WHERE id = ?", (copy_id,)))


def _hold_by_cube(world):
    cube = world.ok("create_cube", name="Keeper")["cube"]["id"]
    world.ok("set_cube_line", id=cube, oracle_id=_oracle(world, world.one), qty=1)
    world.ok("hold_cube_copies", id=cube, copy_ids=world.one["copy_ids"][:1])
    return "held by cube", "Keeper"


def _oracle(world, card):
    return query(world.db, "SELECT oracle_id FROM printings WHERE printing_id = ?",
                 (card["printing_id"],))[0][0]


def _line(cube, oracle):
    return next(ln for ln in cube["lines"] if ln["oracle_id"] == oracle)


def _order_line(card, **extra):
    return {"printing_id": card["printing_id"], "finish": "nonfoil", **extra}


def _copy(world, card, copy_id):
    (copy,) = [c for c in _copies(world, card) if c["copy_id"] == copy_id]
    return copy
