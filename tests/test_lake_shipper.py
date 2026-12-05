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


# --- nightly refresh (sp-i10rwc) --------------------------------------------

def _walk_one(reg, state, zone, master, tenant, as_of, lines):
    class NoClose:
        def __getattr__(self, n):
            return getattr(tenant, n)

        def close(self):
            pass

    return shipper.run_all(reg, state, zone, master=master, open_tenant=lambda i: NoClose(),
                           as_of=as_of, out=lines.append)


@pytest.fixture
def nightly(tmp_path, monkeypatch, tenant, state, zone):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    from mtg_collector.db import registry
    from mtg_collector.lake import keys
    reg = registry.open_registry()
    reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES ('aaa', ?, 'x')", (A,))
    master = os.urandom(32)
    keys.register(reg, A)
    lines = []
    return lambda as_of: (_walk_one(reg, state, zone, master, tenant, as_of, lines), lines)


def _age_parts(state, put_at):
    state.execute("UPDATE ship_part SET put_at = ?", (put_at,))


def test_holdings_survive_expiry_of_their_first_parts_because_the_nightly_ship_refreshes_them(
        tenant, state, zone, nightly):
    _card(tenant)
    _card(tenant, "p2")
    tenant.execute("INSERT INTO sealed_collection (sealed_product_uuid, quantity, added_at) VALUES ('u', 2, 'd')")
    tenant.commit()
    assert nightly("2026-10-01")[0] == 0
    _age_parts(state, "2026-10-01T00:00:00Z")
    old = set(zone.list(rs.tenant_prefix(A)))
    code, lines = nightly("2026-12-05")                 # 65 days on
    assert code == 0, lines
    assert f"refresh {A}: 3 holding(s) re-emitted (older than 60 days)" in lines
    _rm_parts(zone, only=lambda k: k in old)            # the zone expires the first parts
    code, lines = nightly("2026-12-06")
    assert code == 0, lines
    assert {r[0] for r in _holdings(state)} == {"collection", "sealed_collection"}
    assert len(_holdings(state)) == 3


def test_a_recent_or_deleted_holding_is_not_refreshed(tenant, state, zone, nightly):
    _card(tenant)
    gone = _card(tenant, "p2")
    tenant.commit()
    nightly("2026-10-01")
    _age_parts(state, "2026-10-01T00:00:00Z")
    tenant.execute("DELETE FROM collection WHERE id = ?", (gone,))
    tenant.commit()
    before = tenant.execute("SELECT COUNT(*) FROM holdings_outbox").fetchone()[0]
    code, lines = nightly("2026-12-05")
    assert f"refresh {A}: 1 holding(s) re-emitted (older than 60 days)" in lines
    assert tenant.execute("SELECT COUNT(*) FROM holdings_outbox WHERE op = 'upsert' AND row_id = ?",
                          (gone,)).fetchone()[0] == 1       # its original, not a refresh
    after = tenant.execute("SELECT COUNT(*) FROM holdings_outbox").fetchone()[0]
    assert after - before == 1                           # the live holding's upsert; none for the deleted one
    _age_parts(state, "2026-12-01T00:00:00Z")            # now only 4 days old
    code, lines = nightly("2026-12-05")
    assert f"refresh {A}: 0 holding(s) re-emitted (older than 60 days)" in lines


def test_a_tenant_whose_refresh_fails_is_counted_and_the_others_still_ship(
        tmp_path, monkeypatch, state, zone):
    monkeypatch.setenv("MTGC_HOME", str(tmp_path / "home"))
    from mtg_collector.db import registry
    from mtg_collector.lake import keys
    reg = registry.open_registry()
    tenants = {}
    for h, i in (("aaa", A), ("bbb", B)):
        reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES (?, ?, 'x')", (h, i))
        keys.register(reg, i)
        c = sqlite3.connect(":memory:")
        init_db(c)
        _card(c)
        c.commit()
        tenants[i] = c

    class NoClose:
        def __init__(self, c):
            self.c = c

        def __getattr__(self, n):
            return getattr(self.c, n)

        def close(self):
            pass

    real = shipper.refresh_stale

    def refresh(tenant, st, database_id, **kw):
        if database_id == A:
            raise RuntimeError("boom")
        return real(tenant, st, database_id, **kw)

    monkeypatch.setattr(shipper, "refresh_stale", refresh)
    lines = []
    code = shipper.run_all(reg, state, zone, master=os.urandom(32), open_tenant=lambda i: NoClose(tenants[i]),
                           as_of=DAY, out=lines.append)
    assert code == shipper.EXIT_PARTIAL, lines
    assert any(A in x and "FAILED" in x and "boom" in x for x in lines)
    assert f"refresh {B}: 0 holding(s) re-emitted (older than 60 days)" in lines
    assert any(B in x and "shipped 1 event(s)" in x for x in lines)
