"""Shipper and read-back (lakehouse 11): at-least-once, cursor after PUT, gap, zone_holdings."""

import os
import sqlite3

import pytest

from mtg_collector.db.schema import init_db
from mtg_collector.lake import crypto, holdings_outbox, shipper
from mtg_collector.lake import resolve as rs

A = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
B = "01BX5ZZKBKACTAV9WEVGEMMVRY"
DAY = "2026-10-14"


@pytest.fixture
def key():
    return crypto.derive_key(os.urandom(32), A)


@pytest.fixture
def tenant():
    c = sqlite3.connect(":memory:")
    c.execute("PRAGMA foreign_keys = OFF")
    init_db(c)
    return c


@pytest.fixture
def state():
    return shipper.open_state(":memory:")


@pytest.fixture
def zone(tmp_path):
    return shipper.Zone(str(tmp_path / "zone"))


def _card(c, pid="p1", status="owned"):
    return c.execute(
        "INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
        "VALUES (?, 'nonfoil', '2026-01-01T00:00:00.000Z', 'manual', ?)", (pid, status)).lastrowid


def _ship(tenant, state, zone, key, **kw):
    tenant.commit()
    return shipper.ship_tenant(tenant, state, zone, A, key, as_of=DAY, **kw)


def test_ship_readback_and_three_numbers(tenant, state, zone, key):
    i = _card(tenant)
    j = _card(tenant, "p2")
    tenant.execute("UPDATE collection SET status = 'sold' WHERE id = ?", (i,))
    tenant.execute("DELETE FROM collection WHERE id = ?", (j,))
    tenant.execute("INSERT INTO sealed_collection (sealed_product_uuid, quantity, added_at) VALUES ('u', 2, 'd')")
    r = _ship(tenant, state, zone, key)
    assert (r.events, r.parts, r.gap) == (5, 1, None)
    b = shipper.readback_tenant(zone, state, A, key)
    assert (b.events, b.rows) == (5, 2)
    c = shipper.check_tenant(tenant, state, A)
    assert (c.outbox, c.shipped, c.read_back) == (5, 5, 5) and c.folded_equal and c.ok
    assert holdings_outbox.fold(tenant)["collection"].keys() == {i}


def test_nothing_plaintext_in_the_zone(tenant, state, zone, key, tmp_path):
    _card(tenant, "secretprinting")
    _ship(tenant, state, zone, key)
    for root, _, files in os.walk(tmp_path / "zone"):
        for f in files:
            assert b"secretprinting" not in open(os.path.join(root, f), "rb").read()


def test_cursor_moves_only_after_put(tenant, state, key):
    _card(tenant)
    tenant.commit()

    class Boom(shipper.Zone):
        def put(self, key, blob):
            raise OSError("PUT failed")

    z = Boom("/tmp")
    with pytest.raises(OSError):
        shipper.ship_tenant(tenant, state, z, A, key, as_of=DAY)
    assert shipper.cursor(state, A) == 0
    assert state.execute("SELECT COUNT(*) FROM ship_part").fetchone()[0] == 0


def test_crash_after_put_before_cursor_resends_same_object(tenant, state, zone, key):
    _card(tenant)
    tenant.commit()
    _ship(tenant, state, zone, key)
    keys1 = zone.list(rs.tenant_prefix(A))
    blob1 = zone.get(keys1[0])
    state.execute("DELETE FROM ship_cursor")          # the crash: PUT done, cursor lost
    state.execute("DELETE FROM ship_part")
    r = _ship(tenant, state, zone, key)
    assert r.events == 1
    assert zone.list(rs.tenant_prefix(A)) == keys1 and zone.get(keys1[0]) == blob1
    shipper.readback_tenant(zone, state, A, key)
    assert shipper.check_tenant(tenant, state, A).ok


def test_resend_on_another_day_doubles_events_and_changes_nothing(tenant, state, zone, key):
    _card(tenant)
    tenant.commit()
    shipper.ship_tenant(tenant, state, zone, A, key, as_of="2026-10-13")
    state.execute("DELETE FROM ship_cursor")
    shipper.ship_tenant(tenant, state, zone, A, key, as_of=DAY)
    assert len(zone.list(rs.tenant_prefix(A))) == 2
    b = shipper.readback_tenant(zone, state, A, key)
    assert (b.events, b.rows) == (1, 1)
    assert shipper.check_tenant(tenant, state, A).ok


def test_incremental_ships_only_past_cursor(tenant, state, zone, key):
    _card(tenant)
    _ship(tenant, state, zone, key)
    _card(tenant, "p2")
    r = _ship(tenant, state, zone, key)
    assert r.events == 1
    assert len(zone.list(rs.tenant_prefix(A))) == 2
    assert _ship(tenant, state, zone, key).events == 0


def test_batches(tenant, state, zone, key):
    for n in range(5):
        _card(tenant, f"p{n}")
    r = _ship(tenant, state, zone, key, batch=2)
    assert (r.events, r.parts) == (5, 3)
    shipper.readback_tenant(zone, state, A, key)
    assert shipper.check_tenant(tenant, state, A).ok


def test_gap_stops_the_shipper_and_is_recorded(tenant, state, zone, key):
    for n in range(4):
        _card(tenant, f"p{n}")
    tenant.execute("DELETE FROM holdings_outbox WHERE seq IN (2, 3)")
    r = _ship(tenant, state, zone, key)
    assert r.gap == (2, 3) and r.events == 1
    assert shipper.cursor(state, A) == 1
    assert shipper.open_gaps(state, A) == [(2, 3)]
    again = _ship(tenant, state, zone, key)           # never ships across it
    assert again.gap == (2, 3) and again.events == 0
    assert len(shipper.open_gaps(state, A)) == 1
    shipper.readback_tenant(zone, state, A, key)
    assert not shipper.check_tenant(tenant, state, A).ok


def test_gap_resolution_repairs_lost_delete(tenant, state, zone, key):
    i, j = _card(tenant), _card(tenant, "p2")
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    tenant.execute("DELETE FROM collection WHERE id = ?", (j,))
    tenant.execute("DELETE FROM holdings_outbox WHERE op = 'delete'")   # the lost delete
    _card(tenant, "p3")
    r = _ship(tenant, state, zone, key)
    assert r.gap and shipper.open_gaps(state, A)
    shipper.readback_tenant(zone, state, A, key)
    assert shipper.resolve_gap(tenant, state, A) > 0
    assert shipper.open_gaps(state, A) == []
    assert _ship(tenant, state, zone, key).gap is None
    b = shipper.readback_tenant(zone, state, A, key)
    assert b.rows == 2                                  # the ghost row is gone
    c = shipper.check_tenant(tenant, state, A)
    assert c.folded_equal and c.ok
    got = {r[0] for r in state.execute("SELECT row_id FROM zone_holdings")}
    assert j not in got and i in got


def test_resolve_requires_readback(tenant, state, zone, key):
    _card(tenant)
    _card(tenant, "p2")
    tenant.execute("DELETE FROM holdings_outbox WHERE seq = 1")
    r = _ship(tenant, state, zone, key)
    assert r.gap == (1, 1)
    _card(tenant, "p3")
    state.execute("INSERT INTO ship_part VALUES ('k', ?, 9, 9, 1, 'x')", (A,))
    with pytest.raises(shipper.ZoneError, match="read-back"):
        shipper.resolve_gap(tenant, state, A)


def test_readback_detects_a_lost_part(tenant, state, zone, key):
    for n in range(3):
        _card(tenant, f"p{n}")
    _ship(tenant, state, zone, key, batch=1)
    mid = [k for k in zone.list(rs.tenant_prefix(A)) if "part-seq-2-2" in k][0]
    os.remove(os.path.join(zone.root, mid))
    with pytest.raises(shipper.ZoneIncomplete, match="2-2"):
        shipper.readback_tenant(zone, state, A, key)


def test_readback_rejects_another_tenants_part_and_wrong_key(tenant, state, zone, key):
    _card(tenant)
    _ship(tenant, state, zone, key)
    with pytest.raises(crypto.LakeCryptoError):
        shipper.readback_tenant(zone, state, A, crypto.derive_key(os.urandom(32), A))
    src = zone.list(rs.tenant_prefix(A))[0]
    dst = src.replace(A, B)
    zone.put(dst, zone.get(src))                        # copied under another tenant
    with pytest.raises(crypto.LakeCryptoError):
        shipper.readback_tenant(zone, state, B, crypto.derive_key(os.urandom(32), B))


def test_backfill_once(tenant, state):
    _card(tenant)
    tenant.execute("DELETE FROM holdings_outbox")      # a row that predates the triggers
    assert shipper.backfill(tenant, state, A) == 1
    with pytest.raises(shipper.ZoneError):
        shipper.backfill(tenant, state, A)
    assert shipper.backfill(tenant, state, A, again=True) == 1


def test_run_all_exit_codes(tmp_path, monkeypatch, zone):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    from mtg_collector.db import registry
    from mtg_collector.lake import keys
    reg = registry.open_registry()
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('aaa', ?, 'x')", (A,))
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('bbb', ?, 'x')", (B,))
    master = os.urandom(32)
    keys.register(reg, A)
    keys.tombstone(reg, B, "gone")
    state = shipper.open_state(":memory:")
    t = sqlite3.connect(":memory:")
    init_db(t)
    t.execute("INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
              "VALUES ('p', 'nonfoil', 'x', 'm', 'owned')")
    t.commit()
    lines = []

    t_real = t

    class NoClose:
        def __getattr__(self, n):
            return getattr(t_real, n)

        def close(self):
            pass

    def run():
        return shipper.run_all(reg, state, zone, master=master, open_tenant=lambda i: NoClose(),
                               as_of=DAY, out=lines.append)

    assert run() == 0, lines
    assert any("tombstoned" in x for x in lines)
    for pid in ("q", "r"):
        t_real.execute("INSERT INTO collection (printing_id, finish, acquired_at, source, status) "
                       "VALUES (?, 'nonfoil', 'x', 'm', 'owned')", (pid,))
    t_real.execute("DELETE FROM holdings_outbox WHERE seq = 2")
    t_real.commit()
    assert run() == shipper.EXIT_GAP
    reg.execute("DELETE FROM user WHERE database_id = ?", (B,))
    unregistered = "01CX5ZZKBKACTAV9WEVGEMMVRY"
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('ccc', ?, 'x')", (unregistered,))
    state.execute("DELETE FROM ship_gap")
    state.execute("UPDATE ship_cursor SET shipped_through = 3")
    assert run() == shipper.EXIT_PARTIAL


def test_put_never_creates_directories_on_an_object_store(tmp_path):
    """S3 has no directories; Arrow's create_dir there issues HeadBucket, which the
    tenant policy (ListBucket scoped to tenant/*) denies (sp-7yqfjs)."""
    class ObjectStore:
        def __init__(self):
            self.written = {}

        def create_dir(self, *a, **k):
            raise AssertionError("create_dir on an object store issues HeadBucket")

        def open_output_stream(self, path):
            store = self

            class Out:
                def __enter__(s):
                    return s

                def __exit__(s, *a):
                    return False

                def write(s, blob):
                    store.written[path] = blob

            return Out()

    z = shipper.Zone(str(tmp_path / "zone"))
    z.fs = ObjectStore()
    z.put("a/b/part.bin", b"x")
    assert z.fs.written == {f"{z.root}/a/b/part.bin": b"x"}


def _rm_parts(zone, only=None):
    for k in zone.list(rs.tenant_prefix(A)):
        if only is None or only(k):
            os.remove(os.path.join(zone.root, k))


def _holdings(state):
    return sorted(state.execute("SELECT source, row_id, payload FROM zone_holdings").fetchall())


def test_vanished_holdings_are_refused_and_zone_holdings_kept(tenant, state, zone, key):
    _card(tenant)
    _card(tenant, "p2")
    tenant.execute("INSERT INTO sealed_collection (sealed_product_uuid, quantity, added_at) VALUES ('u', 2, 'd')")
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    before = _holdings(state)
    assert len(before) == 3
    _rm_parts(zone)
    with pytest.raises(shipper.HoldingsVanished) as e:
        shipper.readback_tenant(zone, state, A, key)
    assert e.value.by_source == {"collection": 2, "sealed_collection": 1}
    assert f"mtg lake backfill --tenant {A}" in str(e.value)
    assert _holdings(state) == before


def test_run_all_exits_distinctly_on_vanished_holdings(tmp_path, monkeypatch, tenant, state, zone, key):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    from mtg_collector.db import registry
    from mtg_collector.lake import keys
    reg = registry.open_registry()
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('aaa', ?, 'x')", (A,))
    master = os.urandom(32)
    keys.register(reg, A)
    _card(tenant)
    tenant.commit()
    lines = []

    class NoClose:
        def __getattr__(self, n):
            return getattr(tenant, n)

        def close(self):
            pass

    def run():
        return shipper.run_all(reg, state, zone, master=master, open_tenant=lambda i: NoClose(),
                               as_of=DAY, out=lines.append)

    assert run() == 0, lines
    before = _holdings(state)
    _rm_parts(zone)
    assert run() == shipper.EXIT_VANISHED == 4
    assert any(A in x and "1 card(s)" in x for x in lines)
    assert _holdings(state) == before


def test_expired_superseded_parts_pass_readback_and_check(tenant, state, zone, key):
    _card(tenant)
    _card(tenant, "p2")
    _ship(tenant, state, zone, key)
    first = set(zone.list(rs.tenant_prefix(A)))
    holdings_outbox.emit(tenant)
    shipper.ship_tenant(tenant, state, zone, A, key, as_of="2026-10-15")
    _rm_parts(zone, only=lambda k: k in first)
    b = shipper.readback_tenant(zone, state, A, key)
    assert b.rows == 2
    c = shipper.check_tenant(tenant, state, A)
    assert c.expired == 2 and c.ok


def test_a_delete_shipped_since_the_last_read_is_not_vanished(tenant, state, zone, key):
    i, j = _card(tenant), _card(tenant, "p2")
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    tenant.execute("DELETE FROM collection WHERE id = ?", (j,))
    holdings_outbox.emit(tenant)                      # re-states i after the delete of j
    _ship(tenant, state, zone, key)
    _rm_parts(zone, only=lambda k: "part-seq-1-2" in k)
    shipper.readback_tenant(zone, state, A, key)
    assert {r[1] for r in _holdings(state)} == {i}


def test_rows_that_predate_the_outbox_are_reported_until_backfilled(tenant, state, zone, key):
    _card(tenant)
    _card(tenant, "p2")
    tenant.execute("DELETE FROM holdings_outbox")      # both predate the triggers
    tenant.execute("DELETE FROM sqlite_sequence WHERE name = 'holdings_outbox'")
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    c = shipper.check_tenant(tenant, state, A)
    assert not c.ok
    assert c.holdings["collection"] == shipper.Holdings(zone=0, tenant=2, differing=2)

    shipper.backfill(tenant, state, A)
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    c = shipper.check_tenant(tenant, state, A)
    assert c.ok and c.holdings["collection"] == shipper.Holdings(zone=2, tenant=2, differing=0)


def test_rows_not_yet_shipped_count_as_held_by_the_zone(tenant, state, zone, key):
    i, j = _card(tenant), _card(tenant, "p2")
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    tenant.execute("DELETE FROM collection WHERE id = ?", (j,))
    tenant.execute("UPDATE collection SET status = 'sold' WHERE id = ?", (i,))
    _card(tenant, "p3")
    tenant.commit()
    c = shipper.check_tenant(tenant, state, A)
    assert c.pending == 3 and c.ok
    assert c.holdings["collection"] == shipper.Holdings(zone=2, tenant=2, differing=0)


def test_a_row_whose_contents_differ_is_reported_though_the_counts_match(tenant, state, zone, key):
    i = _card(tenant)
    _ship(tenant, state, zone, key)
    shipper.readback_tenant(zone, state, A, key)
    tenant.execute("UPDATE collection SET status = 'sold' WHERE id = ?", (i,))
    tenant.execute("DELETE FROM holdings_outbox WHERE seq > 1")   # the change never reached the outbox
    c = shipper.check_tenant(tenant, state, A)
    assert not c.ok
    assert c.holdings["collection"] == shipper.Holdings(zone=1, tenant=1, differing=1)


def _check_cli(tmp_path, monkeypatch, ids, capsys):
    """`mtg lake check` over a scratch home; returns (exit code, output lines)."""
    from types import SimpleNamespace

    from mtg_collector.cli import lake_cmd
    from mtg_collector.db import registry

    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    reg = registry.open_registry()
    for n, i in enumerate(ids):
        reg.execute("INSERT OR IGNORE INTO user (handle, database_id, created_at) VALUES (?, ?, 'x')",
                    (f"user{n}", i))
    reg.close()
    with pytest.raises(SystemExit) as e:
        lake_cmd.run_check(SimpleNamespace(tenant=None))
    return e.value.code, capsys.readouterr().out.splitlines()


def _tenant_file(tmp_path, database_id):
    from mtg_collector.tenancy import paths

    os.environ["MTGC_HOME"] = str(tmp_path / "home")   # restored by monkeypatch in the caller
    path = paths.tenant_db_file(database_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("PRAGMA foreign_keys = OFF")
    init_db(c)
    return c


def test_check_reports_every_tenant_and_names_the_short_one(tmp_path, monkeypatch, zone, capsys):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    state = shipper.open_state()
    for database_id, short in ((A, True), (B, False)):
        t = _tenant_file(tmp_path, database_id)
        _card(t)
        if short:
            t.execute("DELETE FROM holdings_outbox")
        t.commit()
        k = crypto.derive_key(os.urandom(32), database_id)
        shipper.ship_tenant(t, state, zone, database_id, k, as_of=DAY)
        shipper.readback_tenant(zone, state, database_id, k)
        t.close()
    code, out = _check_cli(tmp_path, monkeypatch, [A, B], capsys)
    assert code == 1
    (a,) = [x for x in out if A in x]
    (b,) = [x for x in out if B in x]
    assert "collection zone=0 tenant=1" in a and a.endswith("DIFFERS")
    assert "collection zone=1 tenant=1" in b and "sealed_collection zone=0 tenant=0" in b and b.endswith("OK")


def test_check_fails_a_tenant_whose_file_is_missing_and_reports_the_rest(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    _tenant_file(tmp_path, B).close()
    code, out = _check_cli(tmp_path, monkeypatch, [A, B], capsys)
    assert code == 1
    assert any(A in x and "FAILED" in x for x in out)
    assert any(B in x and x.endswith("OK") for x in out)
    assert not (tmp_path / "home" / "tenants" / f"{A}.sqlite").exists()


def test_check_judges_an_active_tenant_whose_lake_key_is_tombstoned(tmp_path, monkeypatch, capsys):
    """The shipper skips it, so this is the only thing left to say its holdings are not there."""
    from mtg_collector.db import registry
    from mtg_collector.lake import keys

    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    t = _tenant_file(tmp_path, A)
    _card(t)
    t.execute("DELETE FROM holdings_outbox")
    t.commit()
    t.close()
    reg = registry.open_registry()
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('user0', ?, 'x')", (A,))
    keys.tombstone(reg, A, "erased")
    reg.close()
    code, out = _check_cli(tmp_path, monkeypatch, [A], capsys)
    assert code == 1
    assert any(A in x and x.endswith("DIFFERS") for x in out)
