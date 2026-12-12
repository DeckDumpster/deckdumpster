"""Two tenants and a legacy file, with the real recognition agent and a stubbed Claude.

``mcp_world``'s alice and bobby behind the multi-tenant app, beside the pre-tenancy
``legacy.sqlite`` production keeps as ``MTGC_DB``. Each of the three holds one deck
with its own name, so what the agent's ``query_local_db`` answers says which file it
read. Claude's client is the only stub in the agent: it asks one SQL query and keeps
the answer. OCR is stubbed too; no engine and no network.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import closing
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.schema import init_db
from mtg_collector.services import agent
from mtg_collector.tenancy import keycrypt, paths
from mtg_collector.tenancy.fairpool import FairPool
from tests import mcp_world
from tests.fake_oidc import FakeProvider

FRAGMENTS = [{"text": "Card", "bbox": {"x": 0, "y": 0, "w": 9, "h": 9}, "confidence": 0.9}]
RECOGNISED = ("READY_FOR_DISAMBIGUATION", "DONE")


class StubClaude:
    """``anthropic.Anthropic``: one ``query_local_db`` call, then a final answer."""

    def __init__(self):
        self.sql = "SELECT name FROM decks"
        self.calls = 0
        self.tool_results: list[str] = []
        self.tools: list[dict] = []

    def client(self, **kwargs):
        return SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls += 1
        if "output_config" in kwargs:
            return self._reply("end_turn", SimpleNamespace(type="text", text='{"cards": []}'))
        last = kwargs["messages"][-1]["content"]
        if isinstance(last, list):
            self.tool_results += [b["content"] for b in last if b["type"] == "tool_result"]
            return self._reply("end_turn", SimpleNamespace(type="text", text="done"))
        self.tools = kwargs["tools"]
        return self._reply("tool_use", SimpleNamespace(
            type="tool_use", id="t1", name="query_local_db", input={"sql": self.sql}))

    @staticmethod
    def _reply(stop_reason, block):
        return SimpleNamespace(model="claude-haiku", stop_reason=stop_reason, content=[block],
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1))


def hold_one_deck(db_file, name: str) -> None:
    with closing(open_connection(str(db_file), wal=False)) as conn:
        init_db(conn)
        conn.execute("DELETE FROM decks")
        conn.execute("INSERT INTO decks (name, created_at, updated_at) VALUES (?, 'now', 'now')",
                     (name,))
        conn.commit()


def add_image(db_file, name: str, status: str = "READY_FOR_OCR") -> int:
    """An ingest row for ``name`` with its OCR result already cached."""
    seed_ocr(db_file, name.encode())
    mcp_world.execute(
        db_file,
        "INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, '2026-01-01', '2026-01-01')",
        (name, name, hashlib.md5(name.encode()).hexdigest(), status))
    return mcp_world.query(db_file, "SELECT max(id) FROM ingest_images")[0][0]


def seed_ocr(db_file, content: bytes) -> None:
    mcp_world.execute(
        db_file,
        "INSERT INTO ingest_cache (image_md5, image_path, ocr_result, created_at) "
        "VALUES (?, 'x', ?, 'now')",
        (hashlib.md5(content).hexdigest(), json.dumps(FRAGMENTS)))


def image_status(db_file, image_id: int) -> str:
    return mcp_world.query(db_file, "SELECT status FROM ingest_images WHERE id=?", (image_id,))[0][0]


@pytest.fixture(scope="module")
def template(tmp_path_factory, db_pool, migrated_fixture_db):
    home = tmp_path_factory.mktemp("agent-home")
    copied = []

    def copy(source, target):
        copied.append(db_pool.copy(source, target))

    ids, _ = mcp_world.build_home(home, migrated_fixture_db, copy)
    yield home, ids
    for target in copied:
        db_pool.release(target)


@pytest.fixture(scope="module")
def provider():
    with FakeProvider() as p:
        yield p


@pytest.fixture
def world(tmp_path, monkeypatch, template, provider, copy_db):
    template_home, ids = template
    app = mcp_world.build_app(tmp_path, monkeypatch, provider, template_home, copy_db)
    legacy = tmp_path / "legacy.sqlite"
    monkeypatch.setenv("MTGC_DB", str(legacy))
    monkeypatch.delenv("MTGC_SHARED_DB", raising=False)
    monkeypatch.delenv("MTGC_FAKE_AGENT", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MTGC_MASTER_KEY", keycrypt.generate_master_key())
    with closing(registry.open_registry()) as reg:
        for handle in ids:
            registry.set_tenant_key(reg, handle, f"sk-{handle}")

    dbs = {handle: paths.tenant_db_file(database_id) for handle, database_id in ids.items()}
    hold_one_deck(legacy, "LEGACY-ONLY")
    for handle, db_file in dbs.items():
        hold_one_deck(db_file, f"{handle.upper()}-ONLY")

    claude = StubClaude()
    monkeypatch.setattr(agent.anthropic, "Anthropic", claude.client)
    monkeypatch.setattr("mtg_collector.services.ocr.run_ocr_with_boxes", lambda path: list(FRAGMENTS))
    pool = FairPool(max_workers=2)
    monkeypatch.setattr(cps, "_ingest_executor", pool)

    with TestClient(app, base_url="https://magic.test", follow_redirects=False) as client:
        tokens = {h: mcp_world.token_for(provider, h) for h in ids}

        def request(who, method, url, **kwargs):
            r = client.request(method, url, headers={"Authorization": f"Bearer {tokens[who]}"},
                               **kwargs)
            assert r.is_success, r.text
            return r

        def drain():
            assert pool.wait_idle(timeout=30), "the background worker never finished"

        yield SimpleNamespace(home=tmp_path, ids=ids, dbs=dbs, legacy=legacy, claude=claude,
                              request=request, drain=drain)
    pool.shutdown()
