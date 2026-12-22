import argparse
import sqlite3
from datetime import date

import pytest

from mtg_collector.cli import data_cmd
from mtg_collector.lake import iceberg_prices as lake
from mtg_collector.lake.zone_guard import assert_clean


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.executescript("""
    CREATE TABLE mtgjson_uuid_map (uuid TEXT, set_code TEXT, collector_number TEXT);
    CREATE TABLE prices (set_code TEXT, collector_number TEXT, source TEXT,
                         price_type TEXT, price REAL, observed_at TEXT);
    CREATE TABLE sealed_prices (tcgplayer_product_id TEXT, low_price REAL, mid_price REAL,
        high_price REAL, market_price REAL, direct_low_price REAL, observed_at TEXT);
    INSERT INTO mtgjson_uuid_map VALUES ('u-b','lci','1'),('u-a','lci','1'),('u-c','lci','2');
    INSERT INTO prices VALUES
      ('lci','1','tcgplayer','normal',1.005,'2026-10-09'),
      ('lci','1','cardkingdom','buylist_foil',0.5,'2026-10-09'),
      ('lci','2','tcgplayer','foil',3.0,'2026-10-10');
    INSERT INTO sealed_prices VALUES ('55',1.0,2.0,NULL,1.5,0.25,'2026-10-10');
    """)
    return c


@pytest.fixture
def catalog(tmp_path):
    wh = tmp_path / "wh"
    wh.mkdir()
    return lake.open_catalog(str(tmp_path / "cat.sqlite"), f"file://{wh}")


def test_cents_and_uuid_resolution(conn):
    rows = lake.price_rows(conn)
    assert len(rows) == 3
    assert {r[0] for r in rows if r[1:3] == ("lci", "1")} == {"u-a"}
    assert lake.cents(1.005) == 100 and lake.cents(None) is None


def test_build_is_idempotent_and_verifies(conn, catalog):
    assert lake.build(conn, catalog) == {"prices": 3, "sealed_prices": 1}
    assert lake.build(conn, catalog) == {"prices": 0, "sealed_prices": 0}
    assert lake.verify(conn, catalog) == []


def test_build_lands_only_new_days(conn, catalog):
    lake.build(conn, catalog)
    conn.execute("INSERT INTO prices VALUES ('lci','2','tcgplayer','normal',2.0,'2026-10-11')")
    assert lake.build(conn, catalog)["prices"] == 1
    assert lake.verify(conn, catalog) == []


def test_verify_detects_drift(conn, catalog):
    lake.build(conn, catalog)
    conn.execute("UPDATE prices SET price = 9.0 WHERE price_type = 'foil' AND set_code='lci'")
    assert lake.verify(conn, catalog)


def test_verify_passes_after_a_priced_card_leaves_the_map(conn, catalog):
    lake.build(conn, catalog)
    conn.execute("DELETE FROM mtgjson_uuid_map WHERE collector_number = '2'")
    assert lake.verify(conn, catalog) == []


def test_build_lands_a_card_with_no_id_and_verify_passes(conn, catalog):
    conn.execute("INSERT INTO prices VALUES ('zzz','9','tcgplayer','foil',3.0,'2026-10-10')")
    assert lake.build(conn, catalog)["prices"] == 4
    assert lake.verify(conn, catalog) == []
    rows = catalog.load_table(lake.PRICES).scan().to_arrow().to_pylist()
    assert [r["uuid"] for r in rows if r["set_code"] == "zzz"] == [None]


def test_build_completes_a_short_day_once_and_alters_nothing(conn, catalog):
    # a lake built when rows without an id were left out, with the old required column
    conn.execute("INSERT INTO prices VALUES ('zzz','9','tcgplayer','foil',3.0,'2026-10-10')")
    lake.build(conn, catalog)
    table = catalog.load_table(lake.PRICES)
    table.delete("set_code = 'zzz'")
    assert lake.verify(conn, catalog)
    before = sorted(map(str, catalog.load_table(lake.PRICES).scan().to_arrow().to_pylist()))

    assert lake.build(conn, catalog)["prices"] == 1
    assert lake.verify(conn, catalog) == []
    after = sorted(map(str, catalog.load_table(lake.PRICES).scan().to_arrow().to_pylist()))
    assert set(before) <= set(after) and len(after) == len(before) + 1
    assert lake.build(conn, catalog)["prices"] == 0


def test_ensure_tables_makes_a_required_uuid_optional(conn, catalog):
    from pyiceberg.schema import Schema
    from pyiceberg.types import LongType, NestedField, StringType
    old = Schema(*(NestedField(i, n, LongType() if n == "price_cents" else StringType(), required=True)
                   for i, n in enumerate(lake.PRICES_COLUMNS, start=1)))
    catalog.create_namespace_if_not_exists(lake.NAMESPACE)
    catalog.create_table(lake.PRICES, schema=old)
    lake.ensure_tables(catalog)
    assert not catalog.load_table(lake.PRICES).schema().find_field("uuid").required


def test_verify_detects_a_day_on_one_side_only(conn, catalog):
    lake.build(conn, catalog)
    conn.execute("UPDATE prices SET observed_at = '2026-10-08' WHERE observed_at = '2026-10-10'")
    days = [p.split(":")[0] for p in lake.verify(conn, catalog)]
    assert days == ["catalog.prices 2026-10-08", "catalog.prices 2026-10-10"]


def test_age_alarm(conn, catalog):
    lake.build(conn, catalog)
    assert lake.check_age(catalog, date(2026, 10, 11)) == []
    assert lake.check_age(catalog, date(2026, 10, 20))


def test_empty_tables_are_stale(catalog):
    lake.ensure_tables(catalog)
    assert len(lake.check_age(catalog, date(2026, 10, 11))) == 2


def test_catalog_columns_pass_the_guard(catalog):
    lake.ensure_tables(catalog)
    tables = {i: [f.name for f in catalog.load_table(i).schema().fields]
              for i in (lake.PRICES, lake.SEALED_PRICES)}
    assert_clean(tables=tables)


def test_partitioned_on_observed_date(catalog):
    prices, _ = lake.ensure_tables(catalog)
    assert [f.name for f in prices.spec().fields] == ["observed_date"]


# ── The commands read the catalogue the site serves (sp-ef7mye) ──


def _price_file(path, days):
    c = sqlite3.connect(path)
    c.executescript("""
    CREATE TABLE mtgjson_uuid_map (uuid TEXT, set_code TEXT, collector_number TEXT);
    CREATE TABLE prices (set_code TEXT, collector_number TEXT, source TEXT,
                         price_type TEXT, price REAL, observed_at TEXT);
    CREATE TABLE sealed_prices (tcgplayer_product_id TEXT, low_price REAL, mid_price REAL,
        high_price REAL, market_price REAL, direct_low_price REAL, observed_at TEXT);
    INSERT INTO mtgjson_uuid_map VALUES ('u-a','lci','1');
    """)
    for day in days:
        c.execute("INSERT INTO prices VALUES ('lci','1','tcgplayer','normal',1.0,?)", (day,))
        c.execute("INSERT INTO sealed_prices VALUES ('55',1.0,2.0,3.0,1.5,0.5,?)", (day,))
    c.commit()
    c.close()


@pytest.fixture
def served(tmp_path, monkeypatch):
    """A retired collection.sqlite ending one day in, beside a catalogue two days ahead."""
    retired, shared = tmp_path / "collection.sqlite", tmp_path / "shared.sqlite"
    _price_file(retired, ["2026-10-26"])
    _price_file(shared, ["2026-10-26", "2026-10-27", "2026-10-28"])
    wh = tmp_path / "wh"
    wh.mkdir()
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_SHARED_DB", str(shared))
    monkeypatch.delenv("MTGC_DB", raising=False)
    monkeypatch.setenv("MTGC_LAKE_CATALOG", str(tmp_path / "cat.sqlite"))
    monkeypatch.setenv("MTGC_LAKE_WAREHOUSE", f"file://{wh}")
    return retired, lambda: lake.open_catalog(str(tmp_path / "cat.sqlite"), f"file://{wh}")


def _command(name):
    parser = argparse.ArgumentParser()
    data_cmd.register(parser.add_subparsers())
    with pytest.raises(SystemExit) as e:
        data_cmd._run(parser.parse_args(["data", name]))
    return e.value.code


def test_lake_build_lands_every_day_the_served_catalogue_holds(served, capsys):
    assert _command("lake-build") == 0
    assert _command("lake-verify") == 0
    catalog = served[1]()
    for ident in (lake.PRICES, lake.SEALED_PRICES):
        days = catalog.load_table(ident).scan().to_arrow().column("observed_date")
        assert sorted(days.to_pylist()) == ["2026-10-26", "2026-10-27", "2026-10-28"]


def test_lake_verify_reports_the_days_the_lake_lacks(served, capsys):
    retired, catalog = served
    conn = sqlite3.connect(retired)
    lake.build(conn, catalog())
    conn.close()

    assert _command("lake-verify") == 1
    out = capsys.readouterr().out
    for ident in (lake.PRICES, lake.SEALED_PRICES):
        for day in ("2026-10-27", "2026-10-28"):
            assert f"{ident} {day}" in out
        assert f"{ident} 2026-10-26" not in out


@pytest.mark.parametrize("command", ["lake-build", "lake-verify"])
def test_lake_commands_refuse_without_the_served_catalogue(served, monkeypatch, capsys, command):
    lake.ensure_tables(served[1]())
    monkeypatch.delenv("MTGC_SHARED_DB")

    assert _command(command) != 0
    assert "MTGC_SHARED_DB" in capsys.readouterr().err
