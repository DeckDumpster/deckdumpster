"""`mtg data price-backfill`: each missing day from the store that holds it, or lost."""

import argparse
import gzip
import json
import sqlite3

import pytest

from mtg_collector import landing
from mtg_collector.cli import data_cmd
from mtg_collector.db.schema import init_db
from mtg_collector.lake import iceberg_prices as lake

COLUMNS = "set_code, collector_number, source, price_type, price, observed_at"


def _row(day, price, cn="1"):
    return ("lci", cn, "tcgplayer", "normal", price, day)


def _db(path, rows):
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.executemany("INSERT INTO mtgjson_uuid_map VALUES (?, 'lci', ?)", [("u-1", "1"), ("u-2", "2")])
    conn.executemany(f"INSERT INTO prices ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


class World:
    """A catalogue lacking 10-02..10-05, over a retired database, a lake and a history.

    10-02 is in the retired database and the lake (at different prices), 10-03
    only in the lake, 10-04 only upstream, 10-05 nowhere.
    """

    def __init__(self, tmp_path, monkeypatch):
        self.shared = tmp_path / "shared.sqlite"
        self.retired = tmp_path / "collection.sqlite"
        _db(self.shared, [_row("2026-10-01", 1.0), _row("2026-10-06", 6.0)])
        _db(self.retired, [_row("2026-10-02", 2.0), _row("2026-10-02", 2.5, "2")])

        warehouse = tmp_path / "wh"
        warehouse.mkdir()
        monkeypatch.setenv("MTGC_HOME", str(tmp_path))
        monkeypatch.setenv("MTGC_SHARED_DB", str(self.shared))
        monkeypatch.setenv("MTGC_LAKE_CATALOG", str(tmp_path / "cat.sqlite"))
        monkeypatch.setenv("MTGC_LAKE_WAREHOUSE", f"file://{warehouse}")
        monkeypatch.delenv("MTGC_DB", raising=False)
        self.catalog = lake.open_catalog(str(tmp_path / "cat.sqlite"), f"file://{warehouse}")

        source = tmp_path / "lake-source.sqlite"
        _db(source, [_row("2026-10-02", 99.0), _row("2026-10-03", 3.01), _row("2026-10-03", 0.29, "2")])
        conn = sqlite3.connect(source)
        lake.build(conn, self.catalog)
        conn.close()

        def history(days):
            return {"paper": {"tcgplayer": {"retail": {"normal": days}}}}

        self.history = {"data": {
            "u-1": history({"2026-10-01": 50.0, "2026-10-04": 4.0, "2026-10-06": 50.0}),
            "u-2": history({"2026-10-04": 4.5}),
            "u-unmapped": history({"2026-10-05": 5.0}),
        }}
        self.downloads = []

        def download(url, dest, **_):
            self.downloads.append(url)
            with gzip.open(dest, "wt") as f:
                json.dump(self.history, f)

        monkeypatch.setattr(data_cmd, "_download", download)
        self.retired_arg = str(self.retired)

    def run(self):
        parser = argparse.ArgumentParser()
        data_cmd.register(parser.add_subparsers())
        data_cmd.run(parser.parse_args(
            ["data", "price-backfill", "--since", "2026-10-01", "--retired-db", self.retired_arg]))

    def query(self, sql, *args):
        conn = sqlite3.connect(self.shared)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def day(self, day):
        return self.query(f"SELECT {COLUMNS} FROM prices WHERE observed_at = ? ORDER BY 2", day)


@pytest.fixture
def world(tmp_path, monkeypatch):
    landing.reset_run()
    return World(tmp_path, monkeypatch)


def test_each_day_comes_from_the_store_that_holds_it(world, capsys):
    world.run()

    # The retired database wins over the lake, and its rows are copied as they stand.
    assert world.day("2026-10-02") == [_row("2026-10-02", 2.0), _row("2026-10-02", 2.5, "2")]
    assert world.day("2026-10-03") == [_row("2026-10-03", 3.01), _row("2026-10-03", 0.29, "2")]
    assert world.day("2026-10-04") == [_row("2026-10-04", 4.0), _row("2026-10-04", 4.5, "2")]
    assert world.day("2026-10-05") == []
    # Days already held are untouched, whatever the history says of them.
    assert world.day("2026-10-01") == [_row("2026-10-01", 1.0)]
    assert world.day("2026-10-06") == [_row("2026-10-06", 6.0)]
    assert world.query("SELECT observed_date FROM price_lost_days") == [("2026-10-05",)]
    assert len(world.downloads) == 1

    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("2026-")]
    assert sorted(lines) == [
        "2026-10-02  retired database  2 rows",
        "2026-10-03  lake  2 rows",
        "2026-10-04  upstream history  2 rows",
        "2026-10-05  lost  0 rows",
    ]
    assert world.query("SELECT dates_imported, rows_inserted FROM price_fetch_log ORDER BY 1") == [
        (f'["2026-10-0{n}"]', 2) for n in (2, 3, 4)
    ]
    assert world.query("SELECT since FROM price_history_floor") == [("2026-10-01",)]

    conn = sqlite3.connect(world.shared)
    problems = lake.verify(conn, world.catalog)
    conn.close()
    assert not [p for p in problems if "catalog.prices 2026-10-03" in p]


def test_a_second_run_writes_nothing(world, capsys):
    world.run()

    def state():
        return [world.query(f"SELECT * FROM {t} ORDER BY 1, 2")
                for t in ("prices", "price_fetch_log", "price_lost_days", "price_history_floor")]

    before = state()
    capsys.readouterr()
    world.run()

    assert state() == before
    assert len(world.downloads) == 1
    assert "2026-10-05  lost  0 rows" in capsys.readouterr().out


def test_no_download_when_no_day_needs_the_history(world):
    conn = sqlite3.connect(world.retired)
    conn.executemany(f"INSERT INTO prices ({COLUMNS}) VALUES (?, ?, ?, ?, ?, ?)",
                     [_row("2026-10-04", 4.0), _row("2026-10-05", 5.0)])
    conn.commit()
    conn.close()

    world.run()

    assert world.downloads == []


def test_a_missing_retired_database_is_refused_by_name(world):
    world.retired_arg = str(world.retired) + ".gone"

    with pytest.raises(SystemExit) as e:
        world.run()

    assert world.retired_arg in str(e.value.code)
    assert world.day("2026-10-03") == []


@pytest.mark.parametrize("key", ["MTGC_LAKE_CATALOG", "MTGC_LAKE_WAREHOUSE", "MTGC_SHARED_DB"])
def test_an_unset_key_is_refused_by_name(world, monkeypatch, key):
    monkeypatch.delenv(key)

    with pytest.raises(SystemExit) as e:
        world.run()

    assert key in str(e.value.code)
    assert world.day("2026-10-02") == []


