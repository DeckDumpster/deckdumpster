"""`mtg tenant check-keys`: what the serving check reads inside the running container (sp-3xd0ni).

A multi-tenant instance with no master key served /health 200 while photo ingest
was off for every tenant.
"""

import sys
from types import SimpleNamespace

import pytest

from mtg_collector.cli import main
from mtg_collector.db import registry
from mtg_collector.tenancy import keycrypt


@pytest.fixture
def key(tmp_path, monkeypatch):
    """A real registry: alice and bobby have stored keys, carol has none. Returns key A and the ids."""
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_MULTITENANT", "1")
    monkeypatch.delenv("MTGC_MASTER_KEY_FILE", raising=False)
    key_a = keycrypt.generate_master_key()
    monkeypatch.setenv("MTGC_MASTER_KEY", key_a)
    conn = registry.open_registry()
    ids = {name: registry.create_tenant(conn, f"{name}@x.org", init_files=False)
           for name in ("alice", "bobby", "carol")}
    registry.set_tenant_key(conn, "alice@x.org", "sk-ant-alice")
    registry.set_tenant_key(conn, "bobby@x.org", "sk-ant-bobby")
    conn.close()
    return SimpleNamespace(a=key_a, **ids)


def _check(monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr(sys, "argv", ["mtg", "tenant", "check-keys"])
    code = 0
    try:
        main()
    except SystemExit as exc:
        code = exc.code
    out = capsys.readouterr()
    return code, out.out + out.err


def test_missing_master_key_is_reported(key, monkeypatch, capsys):
    monkeypatch.delenv("MTGC_MASTER_KEY")
    code, out = _check(monkeypatch, capsys)
    assert code == 1
    assert "no master key: set MTGC_MASTER_KEY or MTGC_MASTER_KEY_FILE" in out


def test_unreadable_master_key_file_is_reported(key, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MTGC_MASTER_KEY")
    monkeypatch.setenv("MTGC_MASTER_KEY_FILE", str(tmp_path / "gone"))
    code, out = _check(monkeypatch, capsys)
    assert code == 1
    assert "master key does not load: cannot read MTGC_MASTER_KEY_FILE" in out
    assert "gone" not in out  # a key pasted in place of the path must not be printed


def test_each_undecryptable_tenant_key_is_named_without_any_key_value(key, monkeypatch, capsys):
    key_b = keycrypt.generate_master_key()
    conn = registry.open_registry()
    monkeypatch.setenv("MTGC_MASTER_KEY", key_b)
    registry.set_tenant_key(conn, "bobby@x.org", "sk-ant-bobby")  # bobby's opens under B
    conn.close()
    code, out = _check(monkeypatch, capsys)
    assert code == 1
    assert f"key for {key.alice} does not decrypt: ciphertext does not authenticate" in out
    assert key.bobby not in out and key.carol not in out and "@" not in out
    assert "sk-ant" not in out and key.a not in out and key_b not in out


def test_healthy_when_every_stored_key_decrypts(key, monkeypatch, capsys):
    code, out = _check(monkeypatch, capsys)
    assert code == 0, out
    assert "2 stored tenant key(s) decrypt" in out
    assert "sk-ant" not in out


def test_detached_tenants_key_is_not_checked(key, monkeypatch, capsys):
    conn = registry.open_registry()
    registry.detach_tenant(conn, "alice@x.org")
    conn.close()
    code, out = _check(monkeypatch, capsys)
    assert code == 0, out
    assert "1 stored tenant key(s) decrypt" in out


def test_single_tenant_has_nothing_to_check(key, monkeypatch, capsys):
    monkeypatch.delenv("MTGC_MULTITENANT")
    monkeypatch.delenv("MTGC_MASTER_KEY")
    code, out = _check(monkeypatch, capsys)
    assert code == 0, out
