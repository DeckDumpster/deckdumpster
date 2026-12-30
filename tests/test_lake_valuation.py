"""Offline valuation from the zone (lakehouse 12): row-identical to the online series."""

import argparse
import ast
import datetime as dt
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

import mtg_collector
from mtg_collector.cli import lake_cmd
from mtg_collector.db import growth, registry
from mtg_collector.db.schema import init_db
from mtg_collector.lake import holdings_outbox, shipper, valuation
from mtg_collector.lake import iceberg_prices as lake
from mtg_collector.tenancy import paths

_PRICE = ("INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at)"
          " VALUES (?,?,?,?,?,?)")
A = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
B = "01ARZ3NDEKTSV4RRFFQ69G5FAW"


def _day(offset):
    return (dt.datetime.now(dt.timezone.utc).date() + dt.timedelta(days=offset)).isoformat()


@pytest.fixture
def tenant(tmp_path):
    path = tmp_path / "t.sqlite"
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = OFF")
    init_db(c)
    c.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test')")
    for n in (1, 2, 3):
        c.execute("INSERT INTO cards (oracle_id, name) VALUES (?, ?)", (f"o{n}", f"Card {n}"))
        c.execute(
            "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number, rarity, finishes)"
            " VALUES (?,?,?,?, 'R', '[]')", (f"p{n}", f"o{n}", "tst", str(n)))
        c.execute("INSERT INTO mtgjson_uuid_map (uuid, set_code, collector_number) VALUES (?,?,?)",
                  (f"u{n}", "tst", str(n)))
    # prices begin before and inside the holding window; one card has none
    for off, tcg, ck in ((-30, 1.10, 0.90), (-10, 2.25, 1.75), (-2, 3.33, 2.01)):
        for n in (1, 2):
            c.execute(_PRICE, ("tst", str(n), "tcgplayer", "normal", round(tcg * n, 2), _day(off)))
            c.execute(_PRICE, ("tst", str(n), "cardkingdom", "normal", round(ck * n, 2), _day(off)))
        c.execute(_PRICE, ("tst", "1", "tcgplayer", "foil", round(tcg * 4, 2), _day(off)))
    for pid, fin, off, st in (("p1", "nonfoil", -20, "owned"), ("p1", "foil", -5, "ordered"),
                              ("p2", "nonfoil", -8, "owned"), ("p2", "nonfoil", -8, "sold"),
                              ("p3", "nonfoil", -1, "owned")):
        c.execute("INSERT INTO collection (printing_id, finish, acquired_at, source, status)"
                  " VALUES (?,?,?, 'manual', ?)", (pid, fin, f"{_day(off)}T12:00:00.000Z", st))
    c.commit()
    return c, str(path)


@pytest.fixture
def work_and_state(tenant, tmp_path):
    c, path = tenant
    wh = tmp_path / "wh"
    wh.mkdir()
    catalog = lake.open_catalog(str(tmp_path / "cat.sqlite"), f"file://{wh}")
    lake.build(c, catalog)
    shared = tmp_path / "shared.sqlite"
    shutil.copy(path, shared)
    work = valuation.open_work(str(shared))
    valuation.load_prices(work, catalog.load_table(lake.PRICES))
    state = shipper.open_state(":memory:")
    for source, rows in holdings_outbox.fold(c).items():
        for row_id, payload in rows.items():
            state.execute("INSERT INTO zone_holdings VALUES (?,?,?,?)", (A, source, row_id, json.dumps(payload)))
    return work, state


def test_offline_series_equals_online(tenant, work_and_state):
    c, _ = tenant
    work, state = work_and_state
    online = growth.series_rows(c, where_sql=growth.UNFILTERED_WHERE, params=[])
    offline = valuation.series(work, valuation.holdings(state, A))
    assert online[1] and any(r[2] for r in online[1])
    assert valuation.compare_rows(A, offline, online).agree
    assert offline == online


def test_compare_names_a_difference(tenant, work_and_state):
    c, _ = tenant
    work, state = work_and_state
    online = growth.series_rows(c, where_sql=growth.UNFILTERED_WHERE, params=[])
    state.execute("DELETE FROM zone_holdings WHERE row_id = 1 AND source = 'collection'")
    offline = valuation.series(work, valuation.holdings(state, A))
    cmp = valuation.compare_rows(A, offline, online)
    assert not cmp.agree and cmp.differing


def test_sold_card_leaves_the_whole_curve(tenant, work_and_state):
    work, state = work_and_state
    before = valuation.series(work, valuation.holdings(state, A))
    state.execute("UPDATE zone_holdings SET payload = json_set(payload, '$.status', 'sold')"
                  " WHERE source = 'collection' AND json_extract(payload, '$.printing_id') = 'p3'")
    after = valuation.series(work, valuation.holdings(state, A))
    assert before[1][-1][1] == after[1][-1][1] + 1


def test_empty_zone_is_an_empty_series(work_and_state):
    work, _ = work_and_state
    assert valuation.series(work, []) == (None, [])


def test_unknown_printing_is_refused(work_and_state):
    work, _ = work_and_state
    with pytest.raises(valuation.ValuationError):
        valuation.series(work, [{"printing_id": "nope", "finish": "nonfoil",
                                 "acquired_at": f"{_day(-1)}T00:00:00Z", "status": "owned"}])


def test_pending_outbox_blocks_comparison(tenant):
    c, _ = tenant
    state = shipper.open_state(":memory:")
    assert valuation.pending(c, state, A) > 0


def test_store_writes_the_series(tenant, work_and_state):
    c, _ = tenant
    work, state = work_and_state
    result = valuation.series(work, valuation.holdings(state, A))
    assert valuation.store(c, result, growth.collection_rev(c)) == len(result[1])
    stored = growth.read_history(c)
    assert stored.pop("written_at") and stored.pop("behind") is False
    assert stored == growth.payload(*growth.series_rows(
        c, where_sql=growth.UNFILTERED_WHERE, params=[]))


def test_unshipped_holdings_make_the_series_read_as_behind(tenant, work_and_state):
    c, _ = tenant
    work, state = work_and_state
    result = valuation.series(work, valuation.holdings(state, A))
    valuation.store(c, result, valuation.reflected_rev(c, state, A))
    assert growth.read_history(c)["behind"] is True

    with pytest.MonkeyPatch.context() as shipped:
        shipped.setattr(shipper, "cursor", lambda *_: c.execute("SELECT MAX(seq) FROM holdings_outbox").fetchone()[0])
        valuation.store(c, result, valuation.reflected_rev(c, state, A))
    assert growth.read_history(c)["behind"] is False


def test_only_the_lake_writes_the_series():
    package = Path(mtg_collector.__file__).parent
    write = re.compile(r"\b(INSERT(\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE(\s+OR\s+\w+)?|DELETE\s+FROM)"
                       r"\s+(\w+\.)?collection_value_history", re.IGNORECASE)
    writers = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        # Parsed, so that a statement split over adjacent literals is one string.
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and write.search(node.value)
    }
    assert writers == {"lake/valuation.py"}


@pytest.fixture
def nightly(tenant, tmp_path, monkeypatch):
    """`mtg lake value` over real tenant files; returns a runner and a tenant adder."""
    c, path = tenant
    home = tmp_path / "home"
    wh = tmp_path / "wh"
    wh.mkdir()
    cat = str(tmp_path / "cat.sqlite")
    lake.build(c, lake.open_catalog(cat, f"file://{wh}"))
    shared = tmp_path / "shared.sqlite"
    shutil.copy(path, shared)
    for k, v in (("MTGC_HOME", str(home)), ("MTGC_SHARED_DB", str(shared)),
                 ("MTGC_LAKE_CATALOG", cat), ("MTGC_LAKE_WAREHOUSE", f"file://{wh}")):
        monkeypatch.setenv(k, v)
    reg = registry.open_registry()

    def add(database_id, *, zone_rows_dropped=0):
        reg.execute("INSERT INTO user (handle, database_id, created_at) VALUES (?, ?, 'x')",
                    (database_id[-3:].lower(), database_id))
        reg.commit()
        db = paths.tenant_db_file(database_id)
        db.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(path, db)
        rows = holdings_outbox.fold(c)["collection"]
        held = [i for i, p in rows.items() if p["status"] in valuation.STATUSES]
        for i in held[:zone_rows_dropped]:
            del rows[i]
        state = shipper.open_state()
        for row_id, payload in rows.items():
            state.execute("INSERT INTO zone_holdings VALUES (?,?,?,?)",
                          (database_id, "collection", row_id, json.dumps(payload)))
        state.close()
        return db

    def run():
        with pytest.raises(SystemExit) as e:
            lake_cmd.run_value(argparse.Namespace(tenant=None, compare=False))
        return e.value.code

    return run, add


def _stored(db):
    c = sqlite3.connect(db)
    try:
        return (c.execute("SELECT * FROM collection_value_history ORDER BY d").fetchall(),
                c.execute("SELECT * FROM collection_value_history_meta").fetchall())
    finally:
        c.close()


def _seed_history(db):
    c = sqlite3.connect(db)
    c.execute("INSERT INTO collection_value_history VALUES ('2000-01-01', 4, 100, 90)")
    c.execute("INSERT INTO collection_value_history_meta"
              " (id, built_at, collection_rev, price_log_id, earliest, through_d)"
              " VALUES (1, 'then', 0, 0, '2000-01-01', '2000-01-01')")
    c.commit()
    c.close()
    return _stored(db)


@pytest.mark.parametrize("dropped, counted", [(1, 3), (4, 0)])
def test_short_zone_keeps_the_stored_series(nightly, capsys, dropped, counted):
    run, add = nightly
    db = add(A, zone_rows_dropped=dropped)
    before = _seed_history(db)
    assert run() == shipper.EXIT_ERROR
    assert _stored(db) == before
    newest = _day(0) if counted else "none"
    assert f"[{A}] REFUSED: newest day {newest} counts {counted} card(s); the tenant holds 4" in capsys.readouterr().out


def test_one_short_tenant_does_not_stop_the_others(nightly, capsys):
    run, add = nightly
    short = add(A, zone_rows_dropped=1)
    good = add(B)
    before = _seed_history(short)
    assert run() == shipper.EXIT_ERROR
    assert _stored(short) == before
    assert _stored(good)[0][-1][:2] == (_day(0), 4)
    out = capsys.readouterr().out
    assert f"[{A}] REFUSED" in out
    assert f"[{B}] collection value history: 21 day(s) written" in out


def test_matching_zone_is_written(nightly, capsys):
    run, add = nightly
    db = add(A)
    assert run() == 0
    assert _stored(db)[0][-1][:2] == (_day(0), 4)
    assert "REFUSED" not in capsys.readouterr().out


def test_tenant_holding_nothing_takes_an_empty_series(nightly):
    run, add = nightly
    db = add(A, zone_rows_dropped=4)
    c = sqlite3.connect(db)
    c.execute("DELETE FROM collection WHERE status IN ('owned', 'ordered')")
    c.commit()
    c.close()
    _seed_history(db)
    assert run() == 0
    assert _stored(db)[0] == []


_PEAK_PROBE = """
import resource, sys
from mtg_collector.lake import iceberg_prices as lake, valuation

table = lake.open_catalog(sys.argv[2], sys.argv[3]).load_table(lake.PRICES)
work = valuation.open_work(sys.argv[1])
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
assert valuation.load_prices(work, table) == int(sys.argv[4])
print((resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) // 1024)
"""

DAYS, ROWS_PER_DAY = 25, 200_000
PEAK_GROWTH_BOUND_MIB = 40


def test_price_load_holds_one_data_file_not_the_history(tmp_path):
    """A real Iceberg table of many day files: pyiceberg's own batch reader reads
    every file at once, which is what outgrew the unit's 3 GiB."""
    import subprocess
    import sys

    import pyarrow as pa

    wh = tmp_path / "wh"
    wh.mkdir()
    catalog = lake.open_catalog(str(tmp_path / "cat.sqlite"), f"file://{wh}")
    table, _ = lake.ensure_tables(catalog)
    ids = range(ROWS_PER_DAY)
    for d in range(DAYS):
        table.append(pa.Table.from_pydict({
            "uuid": ["u%d-%d" % (d, i) for i in ids], "set_code": ["s%d" % (i % 900) for i in ids],
            "collector_number": ["%d" % (i % 400) for i in ids], "source": ["tcgplayer"] * len(ids),
            "price_type": ["normal"] * len(ids), "price_cents": [i % 5000 for i in ids],
            "observed_date": ["2026-01-%02d" % (1 + d % 28) if d < 28 else "2026-02-%02d" % (d - 27)] * len(ids),
        }, schema=table.schema().as_arrow()))
    shared = tmp_path / "shared.sqlite"
    sqlite3.connect(shared).close()
    out = subprocess.run(
        [sys.executable, "-c", _PEAK_PROBE, str(shared), str(tmp_path / "cat.sqlite"), f"file://{wh}",
         str(DAYS * ROWS_PER_DAY)],
        capture_output=True, text=True, check=True, timeout=300)
    assert int(out.stdout.strip().splitlines()[-1]) < PEAK_GROWTH_BOUND_MIB
