"""`mtg data` commands read and write catalogue data in the served catalogue
(MTGC_SHARED_DB), not in the retired collection.sqlite beside it (sp-ef7mye)."""

import argparse
import gzip
import sqlite3
from unittest.mock import patch

import pytest

from mtg_collector.cli import data_cmd
from mtg_collector.db.connection import close_connection
from mtg_collector.db.schema import init_db


def _command(*argv):
    parser = argparse.ArgumentParser()
    data_cmd.register(parser.add_subparsers())
    data_cmd._run(parser.parse_args(["data", *argv]))


def _seed(path, *statements):
    conn = sqlite3.connect(path)
    init_db(conn)
    conn.execute("PRAGMA foreign_keys = OFF")
    for sql in statements:
        conn.execute(sql)
    conn.commit()
    conn.close()


def _commander(name):
    return (
        "INSERT INTO cards (oracle_id, name, type_line, oracle_text, legalities) VALUES "
        f"('{name}', '{name}', 'Legendary Creature', '', '{{\"commander\": \"legal\"}}')"
    )


def _version(value):
    return f"INSERT OR REPLACE INTO settings (key, value) VALUES ('mtgjson_version', '{value}')"


def _stored_version(path):
    conn = sqlite3.connect(path)
    row = conn.execute("SELECT value FROM settings WHERE key = 'mtgjson_version'").fetchone()
    conn.close()
    return row and row[0]


@pytest.fixture
def files(tmp_path, monkeypatch):
    """The retired file and the served catalogue, as the chain's containers see them."""
    retired, shared = tmp_path / "collection.sqlite", tmp_path / "shared.sqlite"
    monkeypatch.setenv("MTGC_HOME", str(tmp_path))
    monkeypatch.setenv("MTGC_SHARED_DB", str(shared))
    monkeypatch.delenv("MTGC_DB", raising=False)
    close_connection()
    yield str(retired), str(shared)
    close_connection()


def test_check_prices_compares_the_served_prices(files, tmp_path, capsys):
    retired, shared = files
    catalogue = [
        "INSERT INTO cards (oracle_id, name) VALUES ('o', 'Bolt')",
        "INSERT INTO sets (set_code, set_name) VALUES ('lci', 'Ixalan')",
        "INSERT INTO printings (printing_id, oracle_id, set_code, collector_number) "
        "VALUES ('p', 'o', 'lci', '1')",
    ]
    price = ("INSERT INTO latest_prices (set_code, collector_number, source, price_type, price, observed_at) "
             "VALUES ('lci', '1', 'tcgplayer', 'normal', {}, '2026-10-09')")
    _seed(retired, *catalogue, price.format(1.0),
          "INSERT INTO collection (printing_id, finish, acquired_at, source) "
          "VALUES ('p', 'nonfoil', '2026-01-01', 'manual')")
    _seed(shared, *catalogue, price.format(2.0))
    (tmp_path / "AllPricesToday.json").write_text('{"data": {}}')

    _command("check-prices")

    assert "tcgplayer: sqlite=2.0" in capsys.readouterr().out


def test_fetch_edhrec_reads_the_served_commanders(files, tmp_path):
    retired, shared = files
    _seed(retired, _commander("Old"))
    _seed(shared, _commander("New"))
    with patch.object(data_cmd, "current_run") as run, patch.object(data_cmd.time, "sleep"):
        run.return_value.fetch.return_value = b"{}"
        _command("fetch-edhrec")

    assert [p.name for p in (tmp_path / "edhrec").glob("*.json")] == ["new.json"]


def test_fetch_prices_judges_staleness_by_the_served_version(files, tmp_path):
    retired, shared = files
    _seed(retired, _version("v2"))
    _seed(shared, _version("v1"))
    (tmp_path / "AllPrintings.json").write_text("{}")
    with patch.object(data_cmd, "_fetch_mtgjson_version", return_value="v2"), \
         patch.object(data_cmd, "fetch_allprintings") as fetch:
        data_cmd._ensure_allprintings_fresh()

    fetch.assert_called_once_with(force=True)


def test_fetch_stores_the_mtgjson_version_in_the_served_catalogue(files):
    retired, shared = files
    _seed(retired, _version("v1"))
    _seed(shared, _version("v1"))

    def download(url, dest, **kwargs):
        dest.write_bytes(gzip.compress(b"{}"))

    with patch.object(data_cmd, "_download", download), \
         patch.object(data_cmd, "import_mtgjson"), \
         patch.object(data_cmd, "_fetch_mtgjson_version", return_value="v2"):
        _command("fetch", "--force")

    assert (_stored_version(shared), _stored_version(retired)) == ("v2", "v1")


def test_export_price_history_exports_the_served_prices(files, tmp_path, capsys):
    retired, shared = files
    price = ("INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
             "VALUES ('lci', '1', 'tcgplayer', 'normal', 1.0, '{}')")
    _seed(retired, price.format("2026-10-09"))
    _seed(shared, price.format("2026-10-09"), price.format("2026-10-10"))

    _command("export-price-history", "--dest", str(tmp_path / "export"))

    assert "prices: 2 rows over 2 dates" in capsys.readouterr().out
