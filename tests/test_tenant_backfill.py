"""Every way a tenant enters the registry puts its whole holdings in its outbox (sp-swp4ty)."""

import argparse
import sqlite3
from contextlib import closing

import pytest

from mtg_collector.cli import tenant_cmd
from mtg_collector.db import registry
from mtg_collector.lake import holdings_outbox, shipper
from mtg_collector.tenancy import paths, upgrade
from tests import test_import_archive as archives
from tests.test_upgrade_path import _monolith

home, fake_image_store = archives.home, archives.fake_image_store


def _tenant(*argv):
    parser = argparse.ArgumentParser()
    tenant_cmd.register(parser.add_subparsers())
    args = parser.parse_args(["tenant", *argv])
    args.func(args)


def _source(path):
    """A database whose rows predate the outbox."""
    _monolith(str(path))
    with closing(sqlite3.connect(path)) as c:
        c.execute("INSERT INTO sealed_collection (sealed_product_uuid, quantity, added_at) VALUES ('u', 2, 'd')")
        c.execute("DELETE FROM holdings_outbox")
        c.commit()
    return str(path)


def _assert_backfilled(email, cards, lots):
    with closing(registry.open_registry()) as reg:
        database_id = registry.find_tenant(reg, email)["database_id"]
    with closing(sqlite3.connect(paths.tenant_db_file(database_id))) as t:
        now = holdings_outbox.current(t)
        assert (len(now["collection"]), len(now["sealed_collection"])) == (cards, lots)
        assert holdings_outbox.fold(t) == now
    with closing(shipper.open_state()) as state:
        assert state.execute("SELECT rows_emitted FROM ship_backfill WHERE database_id = ?",
                             (database_id,)).fetchone() == (cards + lots,)


def test_create_records_the_backfill(home):
    _tenant("create", "a@example.com")
    _assert_backfilled("a@example.com", 0, 0)


def test_adopt_backfills_every_row(home, tmp_path):
    _tenant("adopt", "a@example.com", _source(tmp_path / "src.sqlite"))
    _assert_backfilled("a@example.com", 3, 1)


@pytest.mark.parametrize("shared_catalogue", [False, True])
def test_adopt_backfills_a_database_older_than_the_outbox(home, tmp_path, shared_catalogue):
    src = _source(tmp_path / "src.sqlite")
    if shared_catalogue:                                # as on an installed multi-tenant host
        upgrade.ensure_shared(src)
    with closing(sqlite3.connect(src)) as c:
        names = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE name LIKE 'holdings_outbox%' AND type = 'trigger'")]
        for n in names:
            c.execute(f"DROP TRIGGER {n}")
        c.execute("DROP TABLE holdings_outbox")
        c.execute("DELETE FROM schema_version WHERE version >= 54")
        c.execute("INSERT INTO schema_version (version, applied_at) VALUES (53, 'x')")
        c.commit()
    _tenant("adopt", "a@example.com", src)
    _assert_backfilled("a@example.com", 3, 1)


def test_legacy_migrate_backfills_every_row(home, tmp_path):
    _tenant("legacy-migrate", "a@example.com", _source(tmp_path / "src.sqlite"))
    _assert_backfilled("a@example.com", 3, 1)


def test_legacy_migrate_run_again_records_a_backfill_the_first_run_missed(home, tmp_path):
    src = _source(tmp_path / "src.sqlite")
    _tenant("legacy-migrate", "a@example.com", src)
    with closing(shipper.open_state()) as state:
        state.execute("DELETE FROM ship_backfill")
    _tenant("legacy-migrate", "a@example.com", src)
    _assert_backfilled("a@example.com", 3, 1)


def test_import_archive_backfills_every_row(home, tmp_path):
    _tenant("import-archive", archives._build(tmp_path), "--email", "f@example.com")
    _assert_backfilled("f@example.com", 1, 0)


def test_import_archive_dry_run_records_nothing(home, tmp_path):
    _tenant("import-archive", archives._build(tmp_path), "--email", "f@example.com", "--dry-run")
    assert not shipper.state_path().exists()


def test_a_backfill_that_cannot_be_recorded_fails_the_command_naming_the_tenant(home, capsys):
    shipper.state_path().mkdir(parents=True)          # zone.sqlite cannot be opened
    with pytest.raises(SystemExit) as e:
        _tenant("create", "a@example.com")
    assert e.value.code == 1
    with closing(registry.open_registry()) as reg:
        database_id = registry.find_tenant(reg, "a@example.com")["database_id"]
    err = capsys.readouterr().err
    assert database_id in err and f"mtg tenant migrate {database_id} && mtg lake backfill --tenant {database_id}" in err
