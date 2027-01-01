"""Recognising a tenant's photo reads that tenant's database, and no other (sp-msmqi3).

Upload and reset need the image store: tests/integration/test_agent_tenant_ingest.py.
"""

import contextlib

import pytest

from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.schema import init_db
from mtg_collector.services import agent
from mtg_collector.tenancy import NoTenantError, images, paths
from tests import mcp_world
from tests.agent_tenant_world import (  # noqa: F401  (fixtures)
    FRAGMENTS,
    RECOGNISED,
    add_image,
    image_status,
    world,
)
from tests.mcp_world import provider, template  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def stored_images(tmp_path, monkeypatch):
    """The image store's read, served from a local file: these steps only download."""
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"photo")

    @contextlib.contextmanager
    def open_temp(tenant_id, kind, name):
        yield photo

    monkeypatch.setattr(images, "open_temp", open_temp)


@pytest.mark.parametrize("who", ["alice", "bobby"])
def test_the_process_route_queries_the_requesting_tenants_file(world, who):
    image_id = add_image(world.dbs[who], "a.jpg")

    reply = world.request(who, "POST", f"/api/ingest2/process/{image_id}")

    assert "event: error" not in reply.text
    assert world.claude.tool_results == [f"{who.upper()}-ONLY"]


def test_startup_recovery_queries_the_file_of_the_tenant_whose_image_it_is(world):
    image_id = add_image(world.dbs["alice"], "a.jpg")

    cps._recover_pending_images(str(world.legacy))
    world.drain()

    assert image_status(world.dbs["alice"], image_id) in RECOGNISED
    assert world.claude.tool_results == ["ALICE-ONLY"]


def test_the_agent_refuses_to_run_without_a_tenant_in_multi_tenant_mode(world):
    with pytest.raises(NoTenantError, match="tenant"):
        agent.run_agent("photo.jpg", FRAGMENTS, api_key="sk")

    assert world.claude.calls == 0


def test_a_worker_with_no_tenant_refuses_before_touching_the_server_database(world):
    image_id = add_image(world.legacy, "a.jpg")

    with pytest.raises(NoTenantError, match="tenant"):
        cps._process_image_background(str(world.legacy), image_id)

    assert image_status(world.legacy, image_id) == "READY_FOR_OCR"
    assert world.claude.calls == 0


def test_a_tenant_file_without_a_catalogue_still_describes_and_finds_the_cards(world, monkeypatch):
    """A tenant file holds no catalogue: the tool's schema and cards are the shared one's."""
    shared = paths.shared_file()
    with contextlib.closing(open_connection(str(shared), wal=False)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO cards (oracle_id, name) VALUES ('o1', 'SHARED-CARD')")
        conn.commit()
    monkeypatch.setenv("MTGC_SHARED_DB", str(shared))
    with contextlib.closing(registry.open_registry()) as reg:
        carol = registry.create_tenant(reg, "carol@x.org")
    assert not mcp_world.query(paths.tenant_db_file(carol),
                               "SELECT 1 FROM sqlite_master WHERE name='cards'")
    world.claude.sql = "SELECT name FROM cards"

    agent.run_agent("photo.jpg", FRAGMENTS, api_key="sk", tenant_id=carol)

    assert world.claude.tool_results == ["SHARED-CARD"]
    description = world.claude.tools[0]["description"]
    for table in ("cards", "printings", "sets"):
        assert f"CREATE TABLE {table}" in description


def test_single_tenant_mode_queries_mtgc_db(world, monkeypatch):
    from starlette.testclient import TestClient

    from mtg_collector.asgi_app import create_app

    monkeypatch.delenv("MTGC_MULTITENANT")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk")
    image_id = add_image(world.legacy, "a.jpg")
    app = create_app(None, world.home / "static", str(world.legacy))

    with TestClient(app) as client:
        reply = client.post(f"/api/ingest2/process/{image_id}")

    assert "event: error" not in reply.text, reply.text
    assert world.claude.tool_results == ["LEGACY-ONLY"]
