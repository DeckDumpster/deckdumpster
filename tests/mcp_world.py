"""The world /mcp is tested in: two tenants behind the multi-tenant app and a fake issuer.

Alice's tenant is the checked-in fixture catalogue, migrated to the current schema and
given a few copies; bobby's is empty. Used by the in-process tool tests and by the
conformance run against a real listener.
"""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mtg_collector import oidc
from mtg_collector.asgi_app import create_app
from mtg_collector.cli import crack_pack_server as cps
from mtg_collector.db import registry
from mtg_collector.db.connection import open_connection
from mtg_collector.db.models import CollectionEntry, CollectionRepository
from mtg_collector.db.schema import init_db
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
