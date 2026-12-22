"""A deploy upgrades the shared card catalogue before the new code serves (sp-ndvq3a).

sp-nl2vqj added columns the card read selects.  `_migrate_v70_to_v71` skips a
connection with a catalogue attached, so the catalogue got them only when a writer next
opened it, and every card read failed with "no such column: p.defense" until then.
"""

import argparse
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import jwt
import pytest
from starlette.testclient import TestClient

from mtg_collector import access, oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.cli import db_cmd
from mtg_collector.db import registry
from mtg_collector.db.connection import SchemaTooOldError, require_catalogue_current
from mtg_collector.db.schema import SCHEMA_VERSION, init_db
from mtg_collector.tenancy import MultiTenantResolver, paths
from tests.fake_oidc import KID, FakeProvider
from tests.jwks_server import JwksServer
from tests.test_oidc_signin import env_for

STATIC = Path(cps.__file__).resolve().parent.parent / "static"
BOT = "deploy-check"
PRINTING = "print-1"
NEW_COLUMNS = ("defense", "face1_power", "face1_toughness", "face1_loyalty", "face1_defense")


def _catalogue_one_version_behind(path):
    """A catalogue as the previous build left it: no new columns, version 70."""
    with closing(sqlite3.connect(path)) as c:
        init_db(c)
        c.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        c.execute("INSERT INTO cards (oracle_id, name, type_line) "
                  "VALUES ('o1', 'Shared Card', 'Creature')")
        c.execute("INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, "
                  "rarity) VALUES (?, 'o1', 'tst', '1', 'R')", (PRINTING,))
        for col in NEW_COLUMNS:
            c.execute(f"ALTER TABLE printings DROP COLUMN {col}")
        c.execute("DELETE FROM schema_version")
        c.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, 'then')",
                  (SCHEMA_VERSION - 1,))
        c.commit()


@pytest.fixture(scope="module")
def jwks():
    with JwksServer() as server:
        yield server


@pytest.fixture
def world(tmp_path, monkeypatch, jwks):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.delenv("MTGC_SHARED_DB", raising=False)
    shared = paths.shared_file()
    _catalogue_one_version_behind(shared)
    monkeypatch.setenv("MTGC_SHARED_DB", str(shared))
    monkeypatch.setattr(cps, "_shared_db_path", str(shared))
    reg = registry.open_registry()
    registry.create_tenant(reg, "concierge")
    registry.add_machine_binding(reg, "concierge", BOT)
    reg.close()
    with FakeProvider() as provider:
        env = env_for(provider, MTGC_MACHINE_CLIENTS=f"{BOT},unbound-bot")
        handler = oidc.Oidc(oidc.load_config(env))
        verifier = access.AccessVerifier(access.load_config(jwks.env))
        app = create_app(None, STATIC, str(tmp_path / "legacy.sqlite"),
                         resolver=MultiTenantResolver(verifier, oidc=handler),
                         multi=True, oidc=handler)

        def bearer(client=BOT):
            now = int(time.time())
            claims = {"iss": provider.issuer, "aud": client, "sub": client,
                      "client_id": client, "iat": now, "exp": now + 300}
            t = jwt.encode(claims, provider.key, algorithm="RS256", headers={"kid": KID})
            return {"Authorization": f"Bearer {t}"}

        yield type("World", (), {
            "client": TestClient(app, base_url="https://magic.test", follow_redirects=False),
            "bearer": staticmethod(bearer), "shared": shared})


def _version(path):
    with closing(sqlite3.connect(path)) as c:
        return c.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]


def test_app_refuses_a_catalogue_older_than_it_needs(world):
    with pytest.raises(SchemaTooOldError) as err:
        require_catalogue_current(str(world.shared))
    text = str(err.value)
    assert str(SCHEMA_VERSION - 1) in text and str(SCHEMA_VERSION) in text
    assert "mtg db upgrade-catalogue" in text


def test_the_deploy_step_upgrades_the_catalogue_and_a_card_read_answers_200(world):
    db_cmd.run_upgrade_catalogue(argparse.Namespace())
    assert _version(world.shared) == SCHEMA_VERSION
    require_catalogue_current(str(world.shared))
    r = world.client.get(f"/api/card/{PRINTING}", headers=world.bearer())
    assert r.status_code == 200, r.text
    assert r.json()["name"] == "Shared Card"


def test_a_bound_machine_client_may_not_write(world):
    db_cmd.run_upgrade_catalogue(argparse.Namespace())
    r = world.client.post("/api/binders", json={"name": "x"}, headers=world.bearer())
    assert r.status_code == 405
    assert world.client.get("/api/binders", headers=world.bearer()).status_code == 200


def test_an_unbound_machine_client_still_reaches_health_and_nothing_else(world):
    assert world.client.get("/api/binders", headers=world.bearer("unbound-bot")).status_code == 401
