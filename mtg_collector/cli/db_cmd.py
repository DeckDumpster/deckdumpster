"""Database management commands: mtg db init/refresh/split"""

import os

from mtg_collector.db import (
    SCHEMA_OBJECTS,
    SCHEMA_VERSION,
    get_connection,
    init_db,
    verify_schema,
)


def register(subparsers):
    """Register the db subcommand."""
    db_parser = subparsers.add_parser("db", help="Database management commands")
    db_subparsers = db_parser.add_subparsers(dest="db_command", metavar="<subcommand>")

    # db init
    init_parser = db_subparsers.add_parser("init", help="Initialize or migrate database")
    init_parser.add_argument(
        "--force", action="store_true", help="Recreate tables even if they exist"
    )
    init_parser.set_defaults(func=run_init)

    # db upgrade-catalogue
    upgrade_parser = db_subparsers.add_parser(
        "upgrade-catalogue",
        help="Bring the shared card catalogue to this build's schema (deploy runs it first)",
    )
    upgrade_parser.set_defaults(func=run_upgrade_catalogue)

    # db verify
    verify_parser = db_subparsers.add_parser(
        "verify", help="Check that every schema object exists"
    )
    verify_parser.set_defaults(func=run_verify)

    # db refresh
    refresh_parser = db_subparsers.add_parser(
        "refresh", help="Re-fetch Scryfall data for cached printings"
    )
    refresh_parser.add_argument(
        "--all", action="store_true", help="Refresh all printings (default: only stale)"
    )
    refresh_parser.set_defaults(func=run_refresh)

    # db recache
    recache_parser = db_subparsers.add_parser(
        "recache", help="Fix non-English printings and clear set cache"
    )
    recache_parser.set_defaults(func=run_recache)

    # db split
    split_parser = db_subparsers.add_parser(
        "split", help="Split monolithic DB into shared reference + user DBs"
    )
    split_parser.add_argument(
        "--shared-out", default=None,
        help="Path for shared reference DB (default: <db_dir>/shared.sqlite)",
    )
    split_parser.add_argument(
        "--prune", action="store_true",
        help="Remove shared table data from the source DB after copying",
    )
    split_parser.set_defaults(func=run_split)

    db_parser.set_defaults(func=lambda args: db_parser.print_help())


def run_init(args):
    """Initialize the database."""
    conn = get_connection(args.db_path)

    created = init_db(conn, force=args.force)

    if created:
        print(f"Database initialized at: {args.db_path}")
        print(f"Schema version: {SCHEMA_VERSION}")
    else:
        print(f"Database already up to date (version {SCHEMA_VERSION})")
        print(f"Location: {args.db_path}")


def run_upgrade_catalogue(args):
    """Migrate the shared catalogue file itself, as its own writer.

    A catalogue is migrated only when a writer opens it, never through a tenant
    connection, so a deploy runs this before the new build serves.  Idempotent,
    and the version row is written last: a failure leaves the old version.
    """
    from mtg_collector.db.connection import file_schema_version, open_connection
    from mtg_collector.tenancy import paths as tenant_paths

    path = os.environ.get("MTGC_SHARED_DB") or str(tenant_paths.shared_file())
    if not os.path.exists(path):
        print(f"No shared catalogue at {path}; nothing to upgrade")
        return
    conn = open_connection(path, timeout=120.0)
    try:
        before = file_schema_version(conn)
        init_db(conn)
        print(f"Catalogue {path}: schema {before} -> {file_schema_version(conn)}")
    finally:
        conn.close()


def run_verify(args):
    """Report any schema objects missing from the database."""
    import os
    import sys

    from mtg_collector.db.schema import get_current_version, verify_shared_schema

    conn = get_connection(args.db_path)
    version = get_current_version(conn)
    missing = verify_schema(conn)
    missing_shared = verify_shared_schema(conn)

    print(f"Location: {args.db_path}")
    print(f"Schema version: {version} (expected {SCHEMA_VERSION})")

    if missing:
        print(f"\nMISSING {len(missing)} of {len(SCHEMA_OBJECTS)} schema objects:")
        for name in missing:
            print(f"  {name}")
        print("\nRun 'mtg db init --force' to re-apply the schema.")

    if missing_shared:
        print(f"\nMISSING {len(missing_shared)} object(s) from the shared reference DB:")
        for name in missing_shared:
            print(f"  {name}")
        # A plain 'db init --force' repairs `main` only. The shared DB needs its
        # own pass, pointed at it directly. NOT 'db split' — main is pruned, so
        # re-splitting would copy zero rows over the reference data.
        shared_path = os.environ.get("MTGC_SHARED_DB", "<shared db>")
        print(
            "\nThese are served from MTGC_SHARED_DB, not from this database, so "
            "'mtg db init --force' on this database will NOT repair them. "
            f"Re-apply the schema to the shared DB itself:\n"
            f"\n  MTGC_DB={shared_path} mtg db init --force\n"
            "\nThat is CREATE ... IF NOT EXISTS, so the reference rows survive. "
            "Production mounts the shared volume read-only — run it against a "
            "writable copy and re-publish the volume. Recreated reference tables "
            "come back EMPTY; repopulate with 'mtg data fetch'."
        )

    if missing or missing_shared:
        sys.exit(1)

    print(f"All {len(SCHEMA_OBJECTS)} schema objects present.")


def run_split(args):
    """Split a monolithic DB into shared reference + user DBs."""
    import sqlite3
    from pathlib import Path

    from mtg_collector.db.schema import SHARED_TABLES, SHARED_VIEWS
    from mtg_collector.db.table_copy import copy_table, describe

    source_path = args.db_path
    shared_path = args.shared_out
    if not shared_path:
        shared_path = str(Path(source_path).parent / "shared.sqlite")

    print(f"Source DB:  {source_path}")
    print(f"Shared DB:  {shared_path}")

    # Open source and create shared DB via ATTACH
    conn = sqlite3.connect(source_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")

    # A source with no printings has nothing to split, and the overwhelmingly
    # likely reason is that it has already been through `db split --prune` — the
    # reference rows are in somebody else's shared.sqlite. Copying zero rows over
    # --shared-out is never what a caller wanted, and it is silent: the instance
    # built from it serves 200s over a catalogue with no cards in it (de-8eu).
    # Refuse before the shared DB is created, so a re-split cannot empty one that
    # already holds the catalogue.
    printings = conn.execute("SELECT COUNT(*) FROM main.printings").fetchone()[0]
    if not printings:
        conn.close()
        raise SystemExit(
            f"ERROR: {source_path} has 0 rows in printings — nothing to split.\n"
            "       A database that has already been split with --prune keeps no "
            "reference data,\n"
            "       so splitting it again would write an empty shared DB. Start "
            "from an unpruned source."
        )

    # Create the shared DB with full schema
    shared_conn = sqlite3.connect(shared_path)
    shared_conn.row_factory = sqlite3.Row
    init_db(shared_conn)
    shared_conn.close()

    conn.execute("ATTACH DATABASE ? AS shared", (shared_path,))

    total_rows = 0
    for table in SHARED_TABLES:
        # Check if table exists in source
        exists = conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        if not exists:
            continue
        # By column name, not position: an ALTER-grown table orders its columns
        # differently from a fresh init_db (sp-63y52k).
        copied = copy_table(conn, "main", "shared", table)
        count = copied.copied_rows
        if count:
            print(f"  {describe(copied)}")
        total_rows += count

    conn.commit()

    # Refresh materialized price views in shared DB
    for view in SHARED_VIEWS:
        exists = conn.execute(
            "SELECT 1 FROM shared.sqlite_master WHERE type='table' AND name=?",
            (view,),
        ).fetchone()
        if exists:
            source_count = conn.execute(f"SELECT COUNT(*) FROM main.[{view}]").fetchone()[0]
            if source_count:
                copied = copy_table(conn, "main", "shared", view)
                count = copied.copied_rows
                print(f"  {describe(copied)}")
                total_rows += count

    conn.commit()
    print(f"\nCopied {total_rows} total rows to shared DB")

    if args.prune:
        print("\nPruning shared data from source DB...")
        pruned = 0
        for table in SHARED_TABLES:
            exists = conn.execute(
                "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",
                (table,),
            ).fetchone()
            if not exists:
                continue
            count = conn.execute(f"SELECT COUNT(*) FROM main.[{table}]").fetchone()[0]
            if count:
                conn.execute(f"DELETE FROM main.[{table}]")
                print(f"  {table}: {count} rows removed")
                pruned += count
        for view in SHARED_VIEWS:
            exists = conn.execute(
                "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?",
                (view,),
            ).fetchone()
            if exists:
                count = conn.execute(f"SELECT COUNT(*) FROM main.[{view}]").fetchone()[0]
                if count:
                    conn.execute(f"DELETE FROM main.[{view}]")
                    print(f"  {view}: {count} rows removed")
                    pruned += count
        conn.commit()
        conn.execute("VACUUM main")
        print(f"Pruned {pruned} rows from source DB")

    conn.execute("DETACH DATABASE shared")
    conn.close()
    print("Done!")


def run_recache(args):
    """Fix non-English printings in collection and clear set cache."""
    import json

    from mtg_collector.db import (
        CardRepository,
        PrintingRepository,
        SetRepository,
        get_connection,
        init_db,
    )
    from mtg_collector.services.scryfall import ScryfallAPI, cache_scryfall_data

    conn = get_connection(args.db_path)
    init_db(conn)
    api = ScryfallAPI()
    card_repo = CardRepository(conn)
    set_repo = SetRepository(conn)
    printing_repo = PrintingRepository(conn)

    # Step 1: Find non-English printings referenced by collection
    cursor = conn.execute("""
        SELECT DISTINCT p.printing_id, p.set_code, p.collector_number, p.raw_json
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        WHERE p.raw_json IS NOT NULL
          AND json_extract(p.raw_json, '$.lang') != 'en'
    """)
    non_english = cursor.fetchall()

    if non_english:
        print(f"Found {len(non_english)} non-English printing(s) in collection. Fixing...")
        conn.execute("PRAGMA foreign_keys = OFF")
        fixed = 0
        for row in non_english:
            old_id = row["printing_id"]
            set_code = row["set_code"]
            cn = row["collector_number"]
            old_lang = json.loads(row["raw_json"]).get("lang", "?")
            old_name = json.loads(row["raw_json"]).get("name", "?")

            # Fetch English version via /cards/{set}/{cn} (returns English by default)
            en_data = api.get_card_by_set_cn(set_code, cn)
            if not en_data:
                print(f"  SKIP: {old_name} ({set_code.upper()} #{cn}) — English version not found")
                continue

            new_id = en_data["id"]
            if new_id == old_id:
                # Already English despite raw_json saying otherwise — skip
                continue

            # Delete the old non-English printing first (unique constraint on set_code+cn)
            conn.execute("DELETE FROM printings WHERE printing_id = ?", (old_id,))

            # Cache the English printing
            cache_scryfall_data(api, card_repo, set_repo, printing_repo, en_data)

            # Update collection entries to point to English printing
            conn.execute(
                "UPDATE collection SET printing_id = ?,"
                " card_name = (SELECT card_name FROM printings WHERE printing_id = ?)"
                " WHERE printing_id = ?",
                (new_id, new_id, old_id),
            )
            conn.execute(
                "UPDATE deck_cards SET printing_id = ? WHERE printing_id = ?",
                (new_id, old_id),
            )

            print(f"  Fixed: {old_name} ({set_code.upper()} #{cn}) [{old_lang} -> en]")
            fixed += 1

        conn.execute("PRAGMA foreign_keys = ON")
        print(f"Fixed {fixed} printing(s)")
    else:
        print("No non-English printings found in collection.")

    # Step 2: Delete all printings not referenced by collection (cache cleanup)
    cursor = conn.execute("""
        DELETE FROM printings
        WHERE printing_id NOT IN (SELECT DISTINCT printing_id FROM collection)
    """)
    print(f"Cleaned {cursor.rowcount} cached printing(s) not in collection")

    # Step 3: Clear cache flags on all sets
    conn.execute("UPDATE sets SET cards_fetched_at = NULL")
    print("Cleared set cache flags (will re-cache on next use)")

    conn.commit()
    print("Done!")


def run_refresh(args):
    """Refresh Scryfall data for cached printings."""
    from mtg_collector.db import CardRepository, PrintingRepository, SetRepository, get_connection
    from mtg_collector.services.scryfall import ScryfallAPI, cache_scryfall_data

    conn = get_connection(args.db_path)
    printing_repo = PrintingRepository(conn)
    card_repo = CardRepository(conn)
    set_repo = SetRepository(conn)
    api = ScryfallAPI()

    # Get all printings
    cursor = conn.execute("SELECT printing_id FROM printings")
    printing_ids = [row[0] for row in cursor]

    if not printing_ids:
        print("No printings cached. Nothing to refresh.")
        return

    print(f"Refreshing {len(printing_ids)} printing(s)...")

    refreshed = 0
    errors = 0

    for printing_id in printing_ids:
        data = api.get_card_by_id(printing_id)
        if data:
            cache_scryfall_data(api, card_repo, set_repo, printing_repo, data)
            refreshed += 1
        else:
            print(f"  Failed to fetch: {printing_id}")
            errors += 1

    conn.commit()
    print(f"Refreshed {refreshed} printing(s), {errors} error(s)")
