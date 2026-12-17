"""Data management commands: mtg data fetch / import-prices / check-prices"""

import gzip
import itertools
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import urllib.error
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote

from mtg_collector.db.connection import get_shared_write_path
from mtg_collector.jsonstream import iter_object_members
from mtg_collector.landing import current_run
from mtg_collector.utils import get_mtgc_home, now_iso


def _download(url: str, dest: Path, *, source: str, dataset: str):
    """Download a URL to a file, landing the bytes verbatim in the raw zone."""
    current_run().download(url, dest, source=source, dataset=dataset)

_IMPORT_BATCH = 50_000
MTGJSON_URL = "https://mtgjson.com/api/v5/AllPrintings.json.gz"
MTGJSON_PRICES_URL = "https://mtgjson.com/api/v5/AllPricesToday.json.gz"
# The past 90 days of prices, same shape as AllPricesToday.
MTGJSON_PRICE_HISTORY_URL = "https://mtgjson.com/api/v5/AllPrices.json.gz"
MTGJSON_META_URL = "https://mtgjson.com/api/v5/Meta.json"

# Variant-suffix patterns for grouping sibling jumpstart-style decks:
#   "Angels (1)" / "Angels (2)" (J25, JMP, J22, most of TLE)
#   "Courageous 1" / "Courageous 2" (LTR)
_VARIANT_PAREN = re.compile(r"^(.+?)\s*\((\d+)\)\s*$")
_VARIANT_TRAIL = re.compile(r"^(.+?)\s+(\d+)\s*$")


def _detect_deck_variants(deck_names):
    """Map each deck name to (base_name, variation).

    A name only counts as a variant when 2+ siblings within the set share the
    same stem — single decks keep their full name and variation=None.
    """
    parsed = {}
    for n in deck_names:
        m = _VARIANT_PAREN.match(n)
        if m:
            parsed[n] = (m.group(1), int(m.group(2)))
            continue
        m = _VARIANT_TRAIL.match(n)
        if m:
            parsed[n] = (m.group(1), int(m.group(2)))
            continue
        parsed[n] = (None, None)
    stem_counts = defaultdict(int)
    for stem, v in parsed.values():
        if stem is not None:
            stem_counts[stem] += 1
    out = {}
    for n, (stem, v) in parsed.items():
        if stem is not None and stem_counts[stem] >= 2:
            out[n] = (stem, v)
        else:
            out[n] = (n, None)
    return out


def get_allprintings_path() -> Path:
    """Get the default path for AllPrintings.json."""
    return get_mtgc_home() / "AllPrintings.json"


def get_allpricestoday_path() -> Path:
    """Get the default path for AllPricesToday.json."""
    return get_mtgc_home() / "AllPricesToday.json"


def register(subparsers):
    """Register the data subcommand."""
    parser = subparsers.add_parser(
        "data",
        help="Manage MTGJSON data files",
    )
    data_sub = parser.add_subparsers(dest="data_command", metavar="<subcommand>")

    fetch_parser = data_sub.add_parser(
        "fetch",
        help="Download AllPrintings.json from MTGJSON",
    )
    fetch_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if file already exists",
    )

    fetch_prices_parser = data_sub.add_parser(
        "fetch-prices",
        help="Download AllPricesToday.json from MTGJSON",
    )
    fetch_prices_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if file already exists",
    )

    data_sub.add_parser(
        "rebuild-growth",
        help="Rebuild the growth series of every tenant (offline; exits 2 if any failed)",
    )

    data_sub.add_parser(
        "import",
        help="Import AllPrintings.json into SQLite (cards, booster sheets, configs)",
    )

    data_sub.add_parser(
        "import-prices",
        help="Import AllPricesToday.json into SQLite prices table",
    )

    check_parser = data_sub.add_parser(
        "check-prices",
        help="Spot-check SQLite prices against AllPricesToday.json",
    )
    check_parser.add_argument(
        "--sample",
        type=int,
        default=10,
        help="Number of random cards to check (default: 10)",
    )

    fetch_sealed_parser = data_sub.add_parser(
        "fetch-sealed-prices",
        help="Fetch sealed product prices from TCGCSV (TCGPlayer mirror)",
    )
    fetch_sealed_parser.add_argument(
        "--set-code",
        help="Only fetch prices for products in this set",
    )

    import_sealed_parser = data_sub.add_parser(
        "import-sealed-products",
        help="Import sealed products from TCGCSV (supplements MTGJSON catalog)",
    )
    import_sealed_parser.add_argument(
        "--set-code",
        help="Only import products for this set code",
    )

    fetch_edhrec_parser = data_sub.add_parser(
        "fetch-edhrec",
        help="Download EDHREC recommendation data for every legal commander",
    )
    fetch_edhrec_parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download even if data already exists",
    )

    data_sub.add_parser(
        "import-edhrec",
        help="Import downloaded EDHREC data into SQLite",
    )

    backfill_parser = data_sub.add_parser(
        "price-backfill",
        help="One-time: fill the days the served catalogue's prices table lacks",
    )
    backfill_parser.add_argument(
        "--since", required=True, type=date.fromisoformat,
        help="First day (YYYY-MM-DD) the price series is to be complete from",
    )
    backfill_parser.add_argument(
        "--retired-db", required=True,
        help="The retired database to copy days from",
    )

    for lake_cmd, lake_help in (
        ("lake-build", "Append new price days to the Iceberg price tables"),
        ("lake-check-age", "Exit 1 if an Iceberg price table's newest day is stale"),
        ("lake-verify", "Exit 1 if the Iceberg price tables disagree with the served catalogue"),
    ):
        data_sub.add_parser(lake_cmd, help=lake_help)
    data_sub.add_parser(
        "lake-guard-selftest",
        help="Plant tenant data on each catalog-zone surface; fail unless the guard flags it",
    )

    data_sub.add_parser(
        "backfill-sets",
        help=(
            "Repair sets.set_type / released_at / digital / base_set_size / "
            "total_set_size over every cached set"
        ),
    )

    export_parser = data_sub.add_parser(
        "export-price-history",
        help="One-time: export prices and sealed_prices into the lake as Parquet and verify row for row",
    )
    export_parser.add_argument(
        "--dest", required=True,
        help="Destination URI: s3://<lake>/lake/export or a local directory",
    )

    data_sub.add_parser(
        "check-catalog",
        help="Fail if the local set list has fallen behind upstream (exit 1 = stale)",
    )

    data_sub.add_parser(
        "refresh-catalog",
        help="Refresh the whole card/set catalogue: Scryfall cache + MTGJSON, as one step",
    )

    data_sub.add_parser(
        "land",
        help="Fetch every catalogue input into the raw landing zone; writes no catalogue byte",
    )

    derive_parser = data_sub.add_parser(
        "derive",
        help=(
            "Rebuild the catalogue offline from a landed raw run -- the refresh "
            "with every fetch served from the landing zone, never the network"
        ),
    )
    derive_parser.add_argument(
        "--run", default=None,
        help="Raw run id to derive from (default: the newest run that landed every catalogue input)"
    )
    derive_parser.add_argument(
        "--raw-root", default=None, help="Landing root (default: MTGC_LAKE_RAW_DIR or $MTGC_HOME/lake/raw)"
    )

    parser.set_defaults(func=run)


def _report_peak_memory(command: str):
    import resource

    kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(f"peak memory: {command} {kib / 1024:.0f} MiB (max RSS)", flush=True)


def run(args):
    """Run the data command, logging its peak memory on the way out."""
    import atexit

    atexit.register(_report_peak_memory, args.data_command)
    _run(args)


def _run(args):
    if args.data_command == "fetch":
        fetch_allprintings(force=args.force, db_path=getattr(args, "db_path", None))
    elif args.data_command == "fetch-prices":
        _fetch_prices(force=args.force)
    elif args.data_command == "rebuild-growth":
        from mtg_collector.db.connection import get_db_path
        rebuild_growth(get_db_path(getattr(args, "db_path", None)))
    elif args.data_command == "import":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        import_mtgjson(db_path)
    elif args.data_command == "import-prices":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        import_prices(db_path)
    elif args.data_command == "check-prices":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        check_prices(db_path, sample=args.sample)
    elif args.data_command == "fetch-sealed-prices":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        fetch_sealed_prices(db_path, set_code=getattr(args, "set_code", None))
    elif args.data_command == "import-sealed-products":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        import_sealed_products(db_path, set_code=getattr(args, "set_code", None))
    elif args.data_command == "fetch-edhrec":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        fetch_edhrec(db_path, force=args.force)
    elif args.data_command == "import-edhrec":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        import_edhrec(db_path)
    elif args.data_command == "price-backfill":
        price_backfill(since=args.since, retired_db=args.retired_db)
    elif args.data_command in (
        "lake-build", "lake-check-age", "lake-verify", "lake-guard-selftest",
    ):
        sys.exit(_lake_command(args.data_command))
    elif args.data_command == "backfill-sets":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        backfill_sets(db_path)
    elif args.data_command == "export-price-history":
        from mtg_collector.db.connection import get_connection, get_db_path
        from mtg_collector.lake.price_export import export_history
        conn = get_connection(get_db_path(getattr(args, "db_path", None)))
        for name, r in export_history(conn, args.dest).items():
            print(f"{name}: {r['rows']} rows over {r['dates']} dates verified ({r['written']} dates written)")
    elif args.data_command == "check-catalog":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        sys.exit(check_catalog(db_path))
    elif args.data_command == "refresh-catalog":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        refresh_catalog(db_path)
    elif args.data_command == "land":
        print(f"landed raw run {land_catalog()}")
    elif args.data_command == "derive":
        from mtg_collector.db.connection import get_db_path
        db_path = get_db_path(getattr(args, "db_path", None))
        derive_catalog(db_path, raw_root=args.raw_root, run_id=args.run)
    else:
        print("Usage: mtg data {land|derive|fetch|fetch-prices|rebuild-growth|import|import-prices|check-prices|fetch-sealed-prices|import-sealed-products|fetch-edhrec|import-edhrec|lake-build|lake-check-age|lake-verify|lake-guard-selftest|backfill-sets|check-catalog|refresh-catalog|export-price-history|price-backfill} [options]")


def _lake_command(command: str) -> int:
    """MTGC_LAKE_CATALOG (the SQL catalog file) and MTGC_LAKE_WAREHOUSE (where
    the Parquet lives) are required; there is no default location.

    lake-build and lake-verify read the catalogue the site serves,
    MTGC_SHARED_DB, and refuse without it: an instance's own database may hold
    a catalogue that stopped being written, which verifies against itself."""
    from datetime import date

    from mtg_collector.db.connection import get_shared_db_path, open_catalog_connection
    from mtg_collector.lake import iceberg_prices as lake
    from mtg_collector.lake.zone_guard import selftest

    if command == "lake-guard-selftest":
        selftest()
        print("guard self-test: every planted violation was flagged")
        return 0

    if command != "lake-check-age":
        shared = get_shared_db_path()
        if not shared:
            print("no catalogue: MTGC_SHARED_DB is unset or missing", file=sys.stderr)
            return 1
    catalog = lake.open_catalog(os.environ["MTGC_LAKE_CATALOG"], os.environ["MTGC_LAKE_WAREHOUSE"])
    if command == "lake-build":
        conn = open_catalog_connection(shared)
        for table, n in lake.build(conn, catalog).items():
            print(f"  {table}: {n} rows landed")
        return 0
    if command == "lake-check-age":
        problems = lake.check_age(catalog, date.today())
    else:
        problems = lake.verify(open_catalog_connection(shared), catalog)
    for p in problems:
        print(f"  {p}")
    return 1 if problems else 0


def fetch_allprintings(force: bool = False, db_path: str | None = None):
    """Download AllPrintings.json from MTGJSON, then import it."""
    dest = get_allprintings_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists() and not force:
        size_mb = dest.stat().st_size / (1024 * 1024)
        print(f"AllPrintings.json already exists ({size_mb:.0f} MB): {dest}")
        print("Use --force to re-download.")
        return

    gz_path = dest.parent / "AllPrintings.json.gz"

    print(f"Downloading {MTGJSON_URL} ...")
    _download(MTGJSON_URL, gz_path, source="mtgjson", dataset="allprintings")

    print("Decompressing ...")
    with gzip.open(gz_path, "rb") as f_in:
        with open(dest, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)

    gz_path.unlink()

    size_mb = dest.stat().st_size / (1024 * 1024)
    print(f"Done! AllPrintings.json ({size_mb:.0f} MB) saved to: {dest}")

    # Import into SQLite. A download whose import failed used to print a warning
    # and exit 0 — the file on disk was current, the database was not, and no
    # timer could tell the difference. That is the exact shape of the two-month
    # gap this command is scheduled to close, so the failure propagates.
    from mtg_collector.db.connection import get_db_path
    db_path = get_db_path(db_path)
    import_mtgjson(db_path)
    # Store the MTGJSON version we just imported
    version = _fetch_mtgjson_version()
    if version:
        conn = sqlite3.connect(get_shared_write_path(db_path))
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('mtgjson_version', ?)",
            (version,),
        )
        conn.commit()
        conn.close()


def import_mtgjson(db_path: str):
    """Import AllPrintings.json into SQLite (printings, booster sheets, configs)."""
    from mtg_collector.db.schema import init_db
    from mtg_collector.db.set_backfill import apply_base_set_sizes

    t0 = time.time()

    path = get_allprintings_path()
    if not path.exists():
        print(f"AllPrintings.json not found at {path}")
        print("Run: mtg data fetch")
        return

    print(f"Loading {path} ...")
    conn = sqlite3.connect(get_shared_write_path(db_path))
    conn.execute("PRAGMA foreign_keys = OFF")  # defer FK checks for bulk import
    init_db(conn)

    # Clear existing data (idempotent re-import)
    conn.execute("DELETE FROM mtgjson_booster_configs")
    conn.execute("DELETE FROM mtgjson_booster_sheets")
    conn.execute("DELETE FROM mtgjson_printings")
    conn.execute("DELETE FROM mtgjson_uuid_map")
    conn.execute("DELETE FROM sealed_product_cards")
    conn.execute("DELETE FROM sealed_products WHERE source = 'mtgjson'")
    conn.execute("DELETE FROM mtgjson_decks")

    imported_at = now_iso()
    # One set at a time, flushed in batches: memory is bounded by a set and a
    # batch, never by the document.  Only per-set values survive a set.
    printing_rows = []
    uuid_map_rows = []
    sheet_rows = []
    config_rows = []
    sealed_rows = []
    deck_rows = []  # for mtgjson_decks
    counts = {"printings": 0, "uuid_map": 0, "sheets": 0, "configs": 0,
              "sealed": 0, "decks": 0}
    set_count = 0
    sets_with_boosters = []
    base_sizes = {}  # set code -> {"baseSetSize": ...}, for apply_base_set_sizes

    sql_printings = (
        "INSERT OR IGNORE INTO mtgjson_printings "
        "(uuid, printing_id, name, set_code, number, rarity, border_color, "
        "is_full_art, frame_effects, ck_url, ck_url_foil, side, imported_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    sql_uuid_map = "INSERT OR IGNORE INTO mtgjson_uuid_map (uuid, set_code, collector_number) VALUES (?, ?, ?)"
    sql_sheets = (
        "INSERT INTO mtgjson_booster_sheets "
        "(set_code, product, sheet_name, is_foil, uuid, weight) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )
    sql_configs = (
        "INSERT INTO mtgjson_booster_configs "
        "(set_code, product, variant_index, variant_weight, sheet_name, card_count) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )
    sql_sealed = (
        "INSERT OR IGNORE INTO sealed_products "
        "(uuid, name, set_code, category, subtype, tcgplayer_product_id, "
        "card_count, product_size, release_date, purchase_url_tcgplayer, "
        "purchase_url_cardkingdom, contents_json, imported_at, source) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
    )
    sql_decks = (
        "INSERT INTO mtgjson_decks "
        "(set_code, name, base_name, variation, type, release_date, main_count, deck_data) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    flushes = (
        ("printings", printing_rows, sql_printings),
        ("uuid_map", uuid_map_rows, sql_uuid_map),
        ("sheets", sheet_rows, sql_sheets),
        ("configs", config_rows, sql_configs),
        ("sealed", sealed_rows, sql_sealed),
        ("decks", deck_rows, sql_decks),
    )

    def flush(force=False):
        for name, rows, sql in flushes:
            if rows and (force or len(rows) >= _IMPORT_BATCH):
                conn.executemany(sql, rows)
                counts[name] += len(rows)
                rows.clear()

    with open(path) as f:
        for set_code_raw, set_data in iter_object_members(f, "data"):
            set_code = set_code_raw.lower()
            set_count += 1
            base_sizes[set_code_raw] = {"baseSetSize": set_data.get("baseSetSize")}

            # Cards → mtgjson_printings + mtgjson_uuid_map
            for card in set_data.get("cards", []):
                uuid = card.get("uuid")
                if not uuid:
                    continue
                number = card.get("number", "")
                identifiers = card.get("identifiers", {})
                purchase_urls = card.get("purchaseUrls", {})
                frame_effects = card.get("frameEffects")

                printing_rows.append((
                    uuid,
                    identifiers.get("scryfallId", ""),
                    card.get("name", "Unknown"),
                    set_code,
                    number,
                    card.get("rarity", ""),
                    card.get("borderColor", "black"),
                    1 if card.get("isFullArt", False) else 0,
                    json.dumps(frame_effects) if frame_effects else None,
                    purchase_urls.get("cardKingdom", ""),
                    purchase_urls.get("cardKingdomFoil", ""),
                    # Which face this row is.  MTGJSON emits one row per face and
                    # every face repeats the same scryfallId, so without `side`
                    # nothing downstream can ask for the front one -- see
                    # mtg_collector/db/mtgjson_faces.py.  Absent on single-faced
                    # cards, which is the NULL that means "the only face".
                    card.get("side"),
                    imported_at,
                ))
                uuid_map_rows.append((uuid, set_code, number))

            # Tokens → mtgjson_printings + mtgjson_uuid_map
            # Tokens use the parent set's tokenSetCode (matching Scryfall's token
            # set code) so lookups align with the set_code in our printings table.
            token_set_code = set_data.get("tokenSetCode", set_code_raw).lower()
            for token in set_data.get("tokens", []):
                uuid = token.get("uuid")
                if not uuid:
                    continue
                number = token.get("number", "")
                identifiers = token.get("identifiers", {})
                frame_effects = token.get("frameEffects")

                printing_rows.append((
                    uuid,
                    identifiers.get("scryfallId", ""),
                    token.get("name", "Unknown"),
                    token_set_code,
                    number,
                    token.get("rarity", ""),
                    token.get("borderColor", "black"),
                    1 if token.get("isFullArt", False) else 0,
                    json.dumps(frame_effects) if frame_effects else None,
                    "",  # no ck_url for tokens
                    "",  # no ck_url_foil for tokens
                    token.get("side"),  # double-faced tokens split by face too
                    imported_at,
                ))
                uuid_map_rows.append((uuid, token_set_code, number))

            # Sealed products
            for sealed in set_data.get("sealedProduct", []):
                sealed_uuid = sealed.get("uuid")
                if not sealed_uuid:
                    continue
                identifiers = sealed.get("identifiers", {})
                purchase_urls = sealed.get("purchaseUrls", {})
                contents = sealed.get("contents")
                sealed_rows.append((
                    sealed_uuid,
                    sealed.get("name", "Unknown"),
                    set_code,
                    sealed.get("category", "unknown"),
                    sealed.get("subtype"),
                    identifiers.get("tcgplayerProductId"),
                    sealed.get("cardCount"),
                    sealed.get("productSize"),
                    sealed.get("releaseDate"),
                    purchase_urls.get("tcgplayer"),
                    purchase_urls.get("cardKingdom"),
                    json.dumps(contents) if contents else None,
                    imported_at,
                    "mtgjson",
                ))

            # Decks → deck_lookup for resolving sealed product contents,
            # plus mtgjson_decks rows so the precon/Jumpstart picker can read them.
            set_decks = [d for d in set_data.get("decks", []) if d.get("name")]
            variant_map = _detect_deck_variants([d["name"] for d in set_decks])
            for deck in set_decks:
                deck_name = deck["name"]
                zones_for_table = {"mainBoard": [], "sideBoard": [], "commander": []}
                for zone_name in ("mainBoard", "sideBoard", "commander"):
                    zone_cards = deck.get(zone_name, [])
                    for card in zone_cards:
                        card_uuid = card.get("uuid")
                        if not card_uuid:
                            continue
                        zones_for_table[zone_name].append({
                            "uuid": card_uuid,
                            "count": card.get("count", 1),
                            "is_foil": 1 if card.get("isFoil", False) else 0,
                        })
                base_name, variation = variant_map.get(deck_name, (deck_name, None))
                main_count = sum(c["count"] for c in zones_for_table["mainBoard"])
                deck_rows.append((
                    set_code,
                    deck_name,
                    base_name,
                    variation,
                    deck.get("type"),
                    deck.get("releaseDate"),
                    main_count,
                    json.dumps(zones_for_table),
                ))

            # Booster data
            booster = set_data.get("booster")
            if not booster:
                flush()
                continue

            set_name = set_data.get("name", set_code_raw)
            sets_with_boosters.append((set_code, set_name))

            for product, product_data in booster.items():
                sheets = product_data.get("sheets", {})
                variants = product_data.get("boosters", [])

                # Sheets → mtgjson_booster_sheets
                for sheet_name, sheet in sheets.items():
                    is_foil = 1 if sheet.get("foil", False) else 0
                    for card_uuid, weight in sheet.get("cards", {}).items():
                        sheet_rows.append((
                            set_code, product, sheet_name, is_foil,
                            card_uuid, int(weight),
                        ))

                # Variants → mtgjson_booster_configs
                for variant_index, variant in enumerate(variants):
                    variant_weight = variant.get("weight", 1)
                    for sheet_name, card_count in variant.get("contents", {}).items():
                        config_rows.append((
                            set_code, product, variant_index, int(variant_weight),
                            sheet_name, int(card_count),
                        ))

            flush()
        flush(force=True)

    # Insert sets with booster data
    for sc, sn in sets_with_boosters:
        conn.execute(
            "INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)",
            (sc, sn),
        )

    # baseSetSize is on every set object we just walked and was being dropped.
    # Applied after the stream so the rows the block above just created are
    # covered too.  This is the eager backfill for base_set_size.
    base_sized = apply_base_set_sizes(conn, base_sizes)
    print(f"  Base set sizes updated: {base_sized}")

    # Resolve sealed product contents -> sealed_product_cards.  A product may
    # name a deck of another set, so this runs once every deck is written, and
    # reads them back from mtgjson_decks rather than holding them.
    # MTGJSON contents is {card: [...], deck: [...], sealed: [...], ...}
    sealed_card_rows = []
    sealed_card_count = 0
    sql_sealed_cards = (
        "INSERT INTO sealed_product_cards "
        "(sealed_product_uuid, mtgjson_uuid, quantity, is_foil, zone, source_type, source_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)"
    )
    products = conn.execute(
        "SELECT uuid, set_code, contents_json FROM sealed_products "
        "WHERE source = 'mtgjson' AND contents_json IS NOT NULL"
    )
    for product_uuid, product_set, contents_json_str in products:
        try:
            contents = json.loads(contents_json_str)
        except (json.JSONDecodeError, TypeError):
            continue

        # Direct card entries
        for card_ref in contents.get("card", []):
            card_uuid = card_ref.get("uuid")
            if not card_uuid:
                continue
            sealed_card_rows.append((
                product_uuid, card_uuid,
                card_ref.get("count", 1),
                1 if card_ref.get("foil", False) else 0,
                None, "card", None,
            ))

        # Deck references -- read the deck back from mtgjson_decks
        for deck_ref in contents.get("deck", []):
            deck_name = deck_ref.get("name", "")
            deck_set = deck_ref.get("set", product_set).lower()
            deck_row = conn.execute(
                "SELECT deck_data FROM mtgjson_decks WHERE set_code = ? AND name = ?",
                (deck_set, deck_name),
            ).fetchone()
            if not deck_row:
                continue
            zones = json.loads(deck_row[0])
            for zone_name in ("mainBoard", "sideBoard", "commander"):
                for de in zones.get(zone_name, []):
                    sealed_card_rows.append((
                        product_uuid, de["uuid"],
                        de["count"], de["is_foil"],
                        zone_name, "deck", deck_name,
                    ))

        if len(sealed_card_rows) >= _IMPORT_BATCH:
            conn.executemany(sql_sealed_cards, sealed_card_rows)
            sealed_card_count += len(sealed_card_rows)
            sealed_card_rows.clear()
    if sealed_card_rows:
        conn.executemany(sql_sealed_cards, sealed_card_rows)
        sealed_card_count += len(sealed_card_rows)
        sealed_card_rows.clear()
    print(f"  Inserted {sealed_card_count} sealed product card rows")

    conn.commit()
    conn.close()

    elapsed = time.time() - t0
    print(f"  Sets: {set_count} total, {len(sets_with_boosters)} with boosters")
    print(f"  Printings: {counts['printings']}")
    print(f"  Booster sheet rows: {counts['sheets']}")
    print(f"  Booster config rows: {counts['configs']}")
    print(f"  UUID map rows: {counts['uuid_map']}")
    print(f"  Sealed products: {counts['sealed']}")
    print(f"  Sealed product cards: {sealed_card_count}")
    print(f"  MTGJSON decks: {counts['decks']}")
    print(f"  Elapsed: {elapsed:.1f}s")



def backfill_sets(db_path: str):
    """Repair the `sets` columns on every locally cached set: descriptors + sizes.

    The entry point for an existing database whose `sets` rows were written by
    a path that did not fill them.  Every ingest path writes these columns as a
    side effect now, but none of them is a backfill: `mtg cache all`
    re-downloads ~500 MB of bulk data and reprocesses 112k printings, and
    `mtg data import` rebuilds five tables.  This reads the two catalogue
    sources and nothing else.

    Five columns, and one Scryfall request serves four of them.  The
    descriptors come first because they are what a stub row is missing
    (de-mfe): `INSERT OR IGNORE INTO sets (set_code, set_name)` in `mtg data
    import` and the TCGCSV sealed importer leaves `set_type` and `released_at`
    NULL and `digital` at its DEFAULT 0, and a NULL `released_at` is what makes
    `year:` match such a set not at all.

    Idempotent by construction -- see db/set_backfill.py.  Re-running writes
    zero rows and reports zero.
    """
    from mtg_collector.db.schema import init_db
    from mtg_collector.db.set_backfill import (
        apply_base_set_sizes,
        apply_set_metadata,
        apply_total_set_sizes,
    )
    from mtg_collector.services.scryfall import ScryfallAPI

    conn = sqlite3.connect(get_shared_write_path(db_path))
    init_db(conn)

    cached = conn.execute("SELECT COUNT(*) FROM sets").fetchone()[0]
    print(f"Backfilling set metadata over {cached} cached set(s) ...")

    print("Fetching set list from Scryfall ...")
    scryfall_sets = ScryfallAPI().get_all_sets()
    if not scryfall_sets:
        # get_all_sets() turns a request failure into an empty list.  Writing
        # zero rows and reporting success would look exactly like an already
        # current database.
        print("Scryfall returned no sets — cannot backfill.", file=sys.stderr)
        conn.close()
        sys.exit(1)

    metadata_changed = apply_set_metadata(conn, scryfall_sets)
    for column, changed in metadata_changed.items():
        print(f"  {column}: {changed} row(s) updated")

    total_changed = apply_total_set_sizes(conn, scryfall_sets)
    print(f"  total_set_size: {total_changed} row(s) updated from {len(scryfall_sets)} Scryfall sets")

    path = get_allprintings_path()
    if path.exists():
        print(f"Loading {path} ...")
        with open(path) as f:
            base_sizes = {
                code: {"baseSetSize": set_data.get("baseSetSize")}
                for code, set_data in iter_object_members(f, "data")
            }
        base_changed = apply_base_set_sizes(conn, base_sizes)
        print(f"  base_set_size: {base_changed} row(s) updated")
    else:
        # Not an error and not a fallback: base_set_size stays NULL, which is a
        # value this column is defined to carry, and the UI hides the base
        # completion bar rather than inventing one.  The Scryfall columns above
        # have already landed; this half of the run is the one that did not.
        print(f"AllPrintings.json not found at {path} — base_set_size left as-is.")
        print("Run: mtg data fetch")

    remaining = conn.execute(
        "SELECT SUM(set_type IS NULL), SUM(released_at IS NULL),"
        "       SUM(base_set_size IS NULL), SUM(total_set_size IS NULL) FROM sets"
    ).fetchone()
    conn.close()
    print(
        f"  Still NULL: set_type {remaining[0]}, released_at {remaining[1]}, "
        f"base_set_size {remaining[2]}, total_set_size {remaining[3]}"
    )


def check_catalog(db_path: str) -> int:
    """Alarm on catalog staleness by outcome: is our set list current? (de-b5q)

    Returns a process exit code, so the systemd unit's own status carries the
    verdict and its OnFailure= alert fires without this needing an alert channel
    of its own.  Three ways to come back non-zero, and they are deliberately not
    distinguished by the caller:

      * the catalogue is behind upstream by more than the threshold,
      * the local database has no released set at all,
      * upstream could not be asked.

    The last one is the point of the whole exercise.  "The download failed" and
    "the catalogue is current" were indistinguishable to every timer on the box
    for two months; they are not allowed to be indistinguishable here.  See
    mtg_collector/db/catalog_freshness.py for what is compared and why.
    """
    from mtg_collector.db.catalog_freshness import DEFAULT_MAX_LAG_DAYS, assess
    from mtg_collector.db.connection import get_connection
    from mtg_collector.services.scryfall import ScryfallAPI

    raw = os.environ.get("MTGC_CATALOG_MAX_LAG_DAYS", "")
    if raw.strip():
        # A threshold typo must not quietly become the default -- that is how a
        # tightened alarm goes back to the shipped one without anyone noticing.
        try:
            max_lag_days = int(raw)
        except ValueError:
            print(
                f"check-catalog: FAILED — MTGC_CATALOG_MAX_LAG_DAYS is {raw!r}, not an integer.",
                file=sys.stderr,
            )
            return 1
    else:
        max_lag_days = DEFAULT_MAX_LAG_DAYS

    print("Fetching set list from Scryfall ...")
    scryfall_sets = ScryfallAPI().get_all_sets()
    if not scryfall_sets:
        # get_all_sets() turns a request failure into an empty list.
        print(
            "check-catalog: FAILED — Scryfall returned no sets; the catalogue could "
            "not be checked against anything.",
            file=sys.stderr,
        )
        return 1

    # get_connection(), not sqlite3.connect(): `sets` is in SHARED_TABLES, so on
    # a deployed instance with MTGC_SHARED_DB the instance's own `sets` is empty
    # and the catalogue lives in the ATTACHed shared.sqlite behind a temp view.
    # Opening the file directly would read the empty one and report a catalogue
    # with no sets in it — a permanent red that no refresh could clear, which is
    # the one thing this alarm must never do.
    verdict = assess(
        get_connection(db_path), scryfall_sets, date.today(), max_lag_days=max_lag_days
    )

    if not verdict.stale:
        print(f"check-catalog: {verdict.summary()}")
        return 0

    print(f"check-catalog: {verdict.summary()}", file=sys.stderr)
    detail = verdict.detail()
    if detail:
        print(detail, file=sys.stderr)
    print("Fix: mtg data refresh-catalog (Scryfall cache + MTGJSON, one step)", file=sys.stderr)
    return 1


def build_catalog(db_path: str):
    """Build the entire card/set catalogue: Scryfall cache, then MTGJSON.

    Only `derive_catalog` calls this, and it refuses any other caller: the build
    reads a replay of the landing zone and never the network (lakehouse 5). The
    inline build -- fetch and import in one pass -- is gone; what follows is the
    history of why this body is one step.

    One command, one process, one exit status, because splitting the refresh is
    what produced the failure this exists to prevent: `mtg cache all` and
    `mtg data fetch` were both by-hand, both had to be remembered, and the
    catalogue sat two months behind upstream — a fresh AllPrintings.json on disk
    beside a database whose newest set was 2026-06-26 — while every timer on the
    box reported green (de-b5q, de-wdq).

    Scryfall first. `sets` is written by `cache all` and is what
    `mtg data check-catalog` measures, so on a run that only half-succeeds the
    half that landed is the half the alarm can see. It is also the order
    `mtg setup` uses and the order the check's own Fix: line prints.

    Nothing here is conditional on what is already on disk: MTGJSON rebuilds
    daily and Scryfall's bulk export is regenerated daily, so "we already have a
    file" is not a reason to skip, and a skip is indistinguishable from a run
    that had nothing to do.

    Last, the collection's copy of the card name. `cache all` repairs
    printings.card_name from cards.name, and this carries the same rename the
    last hop to collection.card_name, which the default collection sort is
    ordered by. It runs here rather than inside `cache all` because under
    split-DB that command writes to the *shared* catalogue, where `collection`
    is somebody else's empty table -- the copy that needs repairing lives in
    this instance's own database, which is what db_path names in both modes.
    """
    from mtg_collector.cli.cache_cmd import cache_all
    from mtg_collector.db.connection import get_connection
    from mtg_collector.db.schema import rebuild_collection_card_names
    from mtg_collector.landing import Replay

    if not isinstance(current_run(), Replay):
        raise RuntimeError(
            "the catalogue is built only by `mtg data derive`, from a landed run; "
            "refusing to build from the network"
        )

    print("=== Scryfall: sets, cards, printings ===")
    cache_all(db_path=db_path)

    print("\n=== MTGJSON: AllPrintings ===")
    fetch_allprintings(force=True, db_path=db_path)

    print("\n=== Collection sort key ===")
    conn = get_connection(db_path)
    renamed = rebuild_collection_card_names(conn)
    print(f"Resynced card_name on {renamed} collection row(s)")


def land_catalog() -> str:
    """Fetch every catalogue input and land it verbatim; build nothing (lakehouse 5).

    Writes no database. The URL set is exactly what the build asks the replay
    for: the Scryfall set list, bulk metadata and bulk file, the per-set
    backfill pages for sets the bulk leaves short, MTGJSON's Meta and
    AllPrintings. The backfill gaps are computed from the landed bulk and
    Scryfall's own card counts (a fresh database's view), because the lander
    has no database to count in. A page the build wants and this did not land
    is a ReplayMiss in the derive, never a quiet network fetch.

    Returns the run id the pairing derive must read.
    """
    from mtg_collector.cli.cache_cmd import (
        _BULK_DATA_URL,
        _backfill_gaps,
        _bulk_jsonl_uri,
        _iter_bulk_cards,
    )
    from mtg_collector.services.bulk_import import resolve_reversible_oracle_id
    from mtg_collector.services.scryfall import ScryfallAPI

    run = current_run()
    api = ScryfallAPI()

    print("=== Landing Scryfall ===")
    all_sets = api.get_all_sets()
    resp = api._request_with_retry("GET", _BULK_DATA_URL)
    resp.raise_for_status()
    download_uri = _bulk_jsonl_uri(resp.json())
    if not download_uri:
        raise RuntimeError("Could not find default_cards bulk data entry")

    tmp_dir = get_mtgc_home()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    bulk = tmp_dir / "bulk-default-cards.jsonl.gz"
    run.download(download_uri, bulk, source="scryfall", dataset="default_cards")

    ids: dict[str, set] = defaultdict(set)
    for card in _iter_bulk_cards(bulk):
        resolve_reversible_oracle_id(card)
        if "oracle_id" in card and card.get("lang", "en") == "en":
            ids[card["set"]].add(card["id"])
    bulk.unlink()

    for code in _backfill_gaps(all_sets, ids):
        for card in api.get_set_cards(code):
            resolve_reversible_oracle_id(card)
            if "oracle_id" in card:
                ids[code].add(card["id"])
    for code in _backfill_gaps(all_sets, ids):
        api.get_set_cards_all_langs(code)
    print(f"Scryfall sets with no English prints (empty): {len(api.empty_sets)}")

    print("=== Landing MTGJSON ===")
    gz = tmp_dir / "AllPrintings.json.gz"
    _download(MTGJSON_URL, gz, source="mtgjson", dataset="allprintings")
    gz.unlink()
    run.fetch(MTGJSON_META_URL, source="mtgjson", dataset="meta", timeout=10)
    return run.run_id


def refresh_catalog(db_path: str):
    """Land the day's upstream bytes, then derive the catalogue from them.

    The refresh only lands (lakehouse 5): it fetches, keeps every byte, and
    writes no catalogue row itself. The catalogue is written by the derive and
    by nothing else, and this command is not offered without it -- there is no
    land-only flag, and `build_catalog` refuses to run on the network -- so a
    refresh that landed but could not derive exits non-zero rather than
    reading as a green night with a stale catalogue.
    """
    run_id = land_catalog()
    from mtg_collector.landing import landing_root, reset_run

    reset_run()
    derive_catalog(db_path, raw_root=str(landing_root()), run_id=run_id)


def derive_catalog(db_path: str, *, raw_root: str | None = None, run_id: str | None = None):
    """Rebuild the catalogue from one landed raw run, offline (lakehouse 4).

    This is the one catalogue build: the fetch layer is a replay of the landing
    zone, and `refresh_catalog` lands first and then calls this. Nothing is fetched: a URL the run did not land is a ReplayMiss, and
    it propagates. Nothing is landed either.
    """
    from mtg_collector.landing import Replay, newest_catalog_run, use_replay

    if run_id is None:
        run_id = newest_catalog_run(Path(raw_root) if raw_root else None)
    replay = Replay(Path(raw_root) if raw_root else None, run_id)
    print(f"Deriving the catalogue from raw run {replay.run_id} ({replay.root})")
    use_replay(replay)
    build_catalog(db_path)


def _fetch_mtgjson_version() -> str | None:
    """Fetch the current MTGJSON build version from Meta.json."""
    try:
        meta = json.loads(current_run().fetch(
            MTGJSON_META_URL, source="mtgjson", dataset="meta", timeout=10))
        return meta.get("data", {}).get("version")
    except Exception as e:
        print(f"Warning: could not fetch MTGJSON meta: {e}", file=sys.stderr)
        return None


def _ensure_allprintings_fresh():
    """Re-download AllPrintings.json if MTGJSON has published a newer build."""
    path = get_allprintings_path()
    if not path.exists():
        print("AllPrintings.json not found — downloading ...")
        fetch_allprintings(force=True)
        return

    remote_version = _fetch_mtgjson_version()
    if not remote_version:
        return

    try:
        from mtg_collector.db.connection import get_db_path
        conn = sqlite3.connect(get_shared_write_path(get_db_path()))
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'mtgjson_version'"
        ).fetchone()
        conn.close()
    except Exception:
        return

    local_version = row[0] if row else None
    if local_version == remote_version:
        return

    print(f"MTGJSON updated: {local_version or 'unknown'} → {remote_version} — refreshing AllPrintings.json ...")
    fetch_allprintings(force=True)


def _fetch_prices(force: bool = False):
    """Download AllPricesToday.json from MTGJSON, then auto-import into SQLite."""
    _ensure_allprintings_fresh()

    dest = get_allpricestoday_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if dest.exists() and not force:
        size_mb = dest.stat().st_size / (1024 * 1024)
        print(f"AllPricesToday.json already exists ({size_mb:.0f} MB): {dest}")
        print("Use --force to re-download.")
        return

    gz_path = dest.parent / "AllPricesToday.json.gz"

    print(f"Downloading {MTGJSON_PRICES_URL} ...")
    _download(MTGJSON_PRICES_URL, gz_path, source="mtgjson", dataset="allpricestoday")

    print("Decompressing ...")
    with gzip.open(gz_path, "rb") as f_in:
        with open(dest, "wb") as f_out:
            shutil.copyfileobj(f_in, f_out)

    gz_path.unlink()

    size_mb = dest.stat().st_size / (1024 * 1024)
    print(f"Done! AllPricesToday.json ({size_mb:.0f} MB) saved to: {dest}")

    # Auto-import into SQLite
    from mtg_collector.db.connection import get_db_path
    db_path = get_db_path()
    try:
        import_prices(db_path)
    except Exception as e:
        print(f"Warning: auto-import failed: {e}", file=sys.stderr)

    # Rebuild every tenant's materialized growth series. The import above is
    # exactly what makes them stale, and this is a scheduled job, so it is the
    # right place to pay for a full-history aggregation. It runs per tenant,
    # offline, and a failing tenant is reported and skipped, not hidden.
    rebuild_growth(db_path)


def rebuild_growth(db_path: str):
    from mtg_collector.db.tenants import rebuild_growth_all

    code = rebuild_growth_all(db_path)
    if code:
        sys.exit(code)


def _ensure_uuid_map(conn: sqlite3.Connection):
    """Build mtgjson_uuid_map from AllPrintings.json if empty or stale."""
    count = conn.execute("SELECT COUNT(*) FROM mtgjson_uuid_map").fetchone()[0]

    path = get_allprintings_path()
    if not path.exists():
        if count == 0:
            print(f"AllPrintings.json not found at {path} — cannot build UUID map")
        return

    file_mtime = str(path.stat().st_mtime)
    stored_mtime = conn.execute(
        "SELECT value FROM settings WHERE key = 'uuid_map_source_mtime'"
    ).fetchone()

    if count > 0 and stored_mtime and stored_mtime[0] == file_mtime:
        return  # Map is current

    print("Building UUID map from AllPrintings.json ...")
    insert_sql = "INSERT OR IGNORE INTO mtgjson_uuid_map (uuid, set_code, collector_number) VALUES (?, ?, ?)"
    rows = []
    total = 0
    with open(path) as f:
        for set_code, set_data in iter_object_members(f, "data"):
            for card in set_data.get("cards", []):
                uuid = card.get("uuid")
                number = card.get("number")
                if uuid and number:
                    rows.append((uuid, set_code.lower(), number))
            # Tokens live under "tokens", not "cards". Use the parent set's
            # tokenSetCode (matching Scryfall's token set code) so the UUID map
            # aligns with the set_code stored in our printings table.
            token_set_code = set_data.get("tokenSetCode", set_code).lower()
            for token in set_data.get("tokens", []):
                uuid = token.get("uuid")
                number = token.get("number")
                if uuid and number:
                    rows.append((uuid, token_set_code, number))
            if len(rows) >= _IMPORT_BATCH:
                conn.executemany(insert_sql, rows)
                total += len(rows)
                rows = []
    conn.executemany(insert_sql, rows)
    total += len(rows)
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('uuid_map_source_mtime', ?)",
        (file_mtime,),
    )
    conn.commit()
    print(f"  UUID map populated: {total} entries")


def _card_price_rows(set_code: str, collector_number: str, card_prices: dict):
    """The `prices` rows one MTGJSON price entry holds, for every date in it.

    Card Kingdom: buylist (what CK pays) and retail.  TCGplayer: retail.
    """
    paper = card_prices.get("paper", {})
    for source, categories in (
        ("cardkingdom", (("buylist", "buylist_"), ("retail", ""))),
        ("tcgplayer", (("retail", ""),)),
    ):
        provider = paper.get(source, {})
        for category, type_prefix in categories:
            for price_type in ("normal", "foil"):
                for day, price in provider.get(category, {}).get(price_type, {}).items():
                    if price is not None:
                        yield (set_code, collector_number, source,
                               f"{type_prefix}{price_type}", float(price), day)


def _commit_price_day(conn: sqlite3.Connection, day: str, source_file: str, insert_sql: str, rows) -> int:
    """One day's rows and its fetch-log row, committed together.  `rows` feeds
    `insert_sql`.  The log row is also what marks the growth series stale."""
    with conn:
        n = conn.executemany(insert_sql, rows).rowcount
        conn.execute(
            "INSERT INTO price_fetch_log (fetched_at, source_file, dates_imported, rows_inserted) "
            "VALUES (?, ?, ?, ?)",
            (now_iso(), source_file, json.dumps([day]), n),
        )
    return n


_INSERT_PRICE = (
    "INSERT INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)


def import_price_history(conn: sqlite3.Connection, days: list[str]) -> dict[str, int]:
    """Import `days`, and no other day, from MTGJSON's price history.

    Returns the rows written per day; a day the history does not hold is absent
    and nothing is written for it.
    """
    _ensure_uuid_map(conn)
    uuid_map = {
        r[0]: (r[1], r[2])
        for r in conn.execute("SELECT uuid, set_code, collector_number FROM mtgjson_uuid_map")
    }
    if not uuid_map:
        # Nothing would map, and every day would read as one the history lacks.
        raise RuntimeError("mtgjson_uuid_map is empty; run `mtg data import` first")

    gz_path = get_mtgc_home() / "AllPrices.json.gz"
    print(f"Downloading {MTGJSON_PRICE_HISTORY_URL} ...")
    _download(MTGJSON_PRICE_HISTORY_URL, gz_path, source="mtgjson", dataset="allprices")

    # Staged on disk: the days asked for are millions of rows.
    conn.execute("CREATE TEMP TABLE price_history AS SELECT * FROM prices LIMIT 0")
    stage_sql = (
        "INSERT INTO temp.price_history (set_code, collector_number, source, price_type, price, observed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )
    wanted = set(days)
    buf = []
    with gzip.open(gz_path, "rt") as f:
        for uuid, card_prices in iter_object_members(f, "data"):
            if uuid not in uuid_map:
                continue
            buf.extend(r for r in _card_price_rows(*uuid_map[uuid], card_prices) if r[-1] in wanted)
            if len(buf) >= _IMPORT_BATCH:
                conn.executemany(stage_sql, buf)
                buf = []
    conn.executemany(stage_sql, buf)
    conn.execute("CREATE INDEX temp.price_history_day ON price_history(observed_at)")
    conn.commit()
    gz_path.unlink()

    written = {}
    for day in days:
        if conn.execute("SELECT 1 FROM temp.price_history WHERE observed_at = ?", (day,)).fetchone():
            # OR IGNORE, as import_prices: two uuids (faces) can share a collector number.
            written[day] = _commit_price_day(
                conn, day, MTGJSON_PRICE_HISTORY_URL,
                "INSERT OR IGNORE INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
                "SELECT set_code, collector_number, source, price_type, price, observed_at "
                "FROM temp.price_history WHERE observed_at = ?",
                [(day,)],
            )
    conn.execute("DROP TABLE temp.price_history")
    return written


def price_backfill(*, since: date, retired_db: str):
    """Fill the days from `since` that the served catalogue's `prices` lacks.

    Each day comes from the first of the retired database, the lake and MTGJSON's
    history that holds it.  A day none holds is recorded as lost and stays so.
    """
    from pyiceberg.expressions import EqualTo

    from mtg_collector.db.connection import get_shared_db_path
    from mtg_collector.db.schema import init_db, refresh_latest_prices
    from mtg_collector.lake import iceberg_prices as lake

    missing = [k for k in ("MTGC_LAKE_CATALOG", "MTGC_LAKE_WAREHOUSE") if not os.environ.get(k)]
    shared = get_shared_db_path()
    if not shared:
        missing.append("MTGC_SHARED_DB")
    if missing:
        sys.exit(f"price-backfill: unset or missing: {', '.join(missing)}")
    if not os.path.isfile(retired_db):
        sys.exit(f"price-backfill: no retired database at {retired_db}")

    retired = sqlite3.connect(f"file:{quote(os.path.abspath(retired_db))}?mode=ro", uri=True)
    table = lake.open_catalog(
        os.environ["MTGC_LAKE_CATALOG"], os.environ["MTGC_LAKE_WAREHOUSE"]
    ).load_table(lake.PRICES)
    lake_days = lake.lake_dates(table)

    conn = sqlite3.connect(shared, timeout=60)
    init_db(conn)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO price_history_floor (id, since) VALUES (1, ?)",
            (since.isoformat(),),
        )

    newest = conn.execute("SELECT MAX(observed_at) FROM prices").fetchone()[0]
    if newest is None:
        sys.exit(f"price-backfill: {shared} holds no prices at all")
    held = {r[0] for r in conn.execute("SELECT DISTINCT observed_at FROM prices")}
    lost = {r[0] for r in conn.execute("SELECT observed_date FROM price_lost_days")}
    span = (date.fromisoformat(newest) - since).days
    days = [(since + timedelta(days=i)).isoformat() for i in range(span + 1)]

    def report(day: str, source: str, rows: int):
        print(f"{day}  {source}  {rows} rows", flush=True)

    upstream = []
    for day in (d for d in days if d not in held):
        if day in lost:
            report(day, "lost", 0)
            continue
        try:
            found = retired.execute(
                "SELECT set_code, collector_number, source, price_type, price, observed_at "
                "FROM prices WHERE observed_at = ?",
                (day,),
            )
            first = found.fetchone()
            if first:
                rows = itertools.chain([first], found)
                report(day, "retired database",
                       _commit_price_day(conn, day, retired_db, _INSERT_PRICE, rows))
            elif day in lake_days:
                batches = table.scan(row_filter=EqualTo("observed_date", day)).to_arrow_batch_reader()
                rows = (
                    (r["set_code"], r["collector_number"], r["source"], r["price_type"],
                     r["price_cents"] / 100, day)
                    for batch in batches for r in batch.to_pylist()
                )
                report(day, "lake",
                       _commit_price_day(conn, day, lake.PRICES, _INSERT_PRICE, rows))
            else:
                upstream.append(day)
        except Exception:
            print(f"{day}  FAILED", file=sys.stderr)
            raise

    if upstream:
        try:
            written = import_price_history(conn, upstream)
        except Exception:
            print(f"FAILED importing the upstream history for: {', '.join(upstream)}", file=sys.stderr)
            raise
        for day in upstream:
            if day in written:
                report(day, "upstream history", written[day])
                continue
            with conn:
                conn.execute(
                    "INSERT INTO price_lost_days (observed_date, recorded_at) VALUES (?, ?)",
                    (day, now_iso()),
                )
            report(day, "lost", 0)

    with conn:
        refresh_latest_prices(conn)
    conn.close()
    retired.close()


def import_prices(db_path: str):
    """Import AllPricesToday.json into SQLite prices table."""
    from mtg_collector.db.schema import init_db

    t0 = time.time()

    conn = sqlite3.connect(get_shared_write_path(db_path))
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    _ensure_uuid_map(conn)

    prices_path = get_allpricestoday_path()
    if not prices_path.exists():
        print(f"AllPricesToday.json not found at {prices_path}")
        print("Run: mtg data fetch-prices")
        conn.close()
        return

    print(f"Streaming {prices_path} ...")

    # Build lookup from uuid_map
    uuid_rows = conn.execute("SELECT uuid, set_code, collector_number FROM mtgjson_uuid_map").fetchall()
    uuid_map = {r[0]: (r[1], r[2]) for r in uuid_rows}
    del uuid_rows

    uuid_total = 0
    uuid_mapped = 0
    uuid_unmapped = 0
    price_row_count = 0
    price_rows = []
    dates_seen = set()
    insert_sql = (
        "INSERT OR IGNORE INTO prices (set_code, collector_number, source, price_type, price, observed_at) "
        "VALUES (?, ?, ?, ?, ?, ?)"
    )

    with open(prices_path) as f:
        for uuid, card_prices in iter_object_members(f, "data"):
            uuid_total += 1
            mapping = uuid_map.get(uuid)
            if not mapping:
                uuid_unmapped += 1
                continue
            uuid_mapped += 1
            set_code, collector_number = mapping

            for row in _card_price_rows(set_code, collector_number, card_prices):
                price_rows.append(row)
                dates_seen.add(row[-1])

            if len(price_rows) >= _IMPORT_BATCH:
                conn.executemany(insert_sql, price_rows)
                price_row_count += len(price_rows)
                price_rows = []

    conn.executemany(insert_sql, price_rows)
    price_row_count += len(price_rows)
    del price_rows, uuid_map
    print(f"  Inserted {price_row_count} price rows")

    conn.commit()

    # Refresh materialized latest_prices table
    from mtg_collector.db.schema import refresh_latest_prices

    n = refresh_latest_prices(conn)
    conn.commit()

    # Log the fetch
    dates_list = sorted(dates_seen)
    conn.execute(
        "INSERT INTO price_fetch_log (fetched_at, source_file, dates_imported, uuid_total, uuid_mapped, uuid_unmapped, rows_inserted) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now_iso(), str(prices_path), json.dumps(dates_list), uuid_total, uuid_mapped, uuid_unmapped, price_row_count),
    )
    conn.commit()

    elapsed = time.time() - t0
    print(f"  Dates imported: {', '.join(dates_list) if dates_list else 'none'}")
    print(f"  UUIDs: {uuid_total} total, {uuid_mapped} mapped, {uuid_unmapped} unmapped")
    print(f"  Price rows: {price_row_count} (INSERT OR IGNORE)")
    print(f"  Latest prices: {n} rows refreshed")
    print(f"  Elapsed: {elapsed:.1f}s")

    conn.close()


def check_prices(db_path: str, sample: int = 10):
    """Spot-check SQLite prices against AllPricesToday.json source.

    The sample is of this database's collection; the printings, prices and uuid
    map are the served catalogue's, which get_connection() shadows in."""
    from mtg_collector.db.connection import get_connection

    conn = get_connection(db_path)

    # Pick N random cards from collection that have printings
    cards = conn.execute("""
        SELECT p.set_code, p.collector_number, c.finish
        FROM collection c
        JOIN printings p ON c.printing_id = p.printing_id
        ORDER BY RANDOM()
        LIMIT ?
    """, (sample,)).fetchall()

    if not cards:
        print("No cards in collection to check.")
        return

    # Load AllPricesToday.json for comparison
    prices_path = get_allpricestoday_path()
    if not prices_path.exists():
        print(f"AllPricesToday.json not found at {prices_path}")
        return

    with open(prices_path) as f:
        raw = json.load(f)
    json_data = raw.get("data", {})

    # Build reverse map: (set_code, cn) → uuid
    uuid_rows = conn.execute("SELECT uuid, set_code, collector_number FROM mtgjson_uuid_map").fetchall()
    reverse_map = {}
    for r in uuid_rows:
        key = (r["set_code"], r["collector_number"])
        reverse_map[key] = r["uuid"]

    print(f"Checking {len(cards)} cards...\n")
    for card in cards:
        sc = card["set_code"].lower()
        cn = card["collector_number"]
        finish = card["finish"]
        price_type = "foil" if finish in ("foil", "etched") else "normal"

        print(f"  {sc}/{cn} ({finish}):")

        # SQLite price
        row = conn.execute(
            "SELECT source, price FROM latest_prices WHERE set_code = ? AND collector_number = ? AND price_type = ?",
            (sc, cn, price_type),
        ).fetchall()
        sqlite_prices = {r["source"]: r["price"] for r in row}

        # JSON price
        uuid = reverse_map.get((sc, cn))
        json_prices = {}
        if uuid and uuid in json_data:
            paper = json_data[uuid].get("paper", {})
            for provider in ("cardkingdom", "tcgplayer"):
                retail = paper.get(provider, {}).get("retail", {})
                by_date = retail.get(price_type, {})
                if by_date:
                    latest = max(by_date.keys())
                    json_prices[provider] = float(by_date[latest])

        for provider in ("cardkingdom", "tcgplayer"):
            sq = sqlite_prices.get(provider)
            js = json_prices.get(provider)
            match = "MATCH" if sq == js else "MISMATCH"
            print(f"    {provider}: sqlite={sq}  json={js}  [{match}]")


TCGCSV_GROUPS_URL = "https://tcgcsv.com/tcgplayer/1/groups"
TCGCSV_PRICES_URL = "https://tcgcsv.com/tcgplayer/1/{group_id}/prices"
TCGCSV_PRODUCTS_URL = "https://tcgcsv.com/tcgplayer/1/{group_id}/products"


def fetch_sealed_prices(db_path: str, set_code: str = None, conn: sqlite3.Connection = None):
    """Fetch sealed product prices from TCGCSV and import into sealed_prices."""
    import datetime

    from mtg_collector.db.schema import init_db

    own_conn = conn is None
    if own_conn:
        conn = sqlite3.connect(get_shared_write_path(db_path))
        conn.row_factory = sqlite3.Row
        init_db(conn)

    today = datetime.date.today().isoformat()

    # Step 1: Fetch and cache TCGCSV groups
    print("Fetching TCGCSV groups...")
    groups_data = json.loads(current_run().fetch(
        TCGCSV_GROUPS_URL, source="tcgcsv", dataset="groups"))

    groups = groups_data.get("results", [])
    print(f"  {len(groups)} groups from TCGCSV")

    # Upsert groups into tcgplayer_groups
    for g in groups:
        abbr = g.get("abbreviation", "")
        mapped_set_code = abbr.lower() if abbr else None
        conn.execute(
            """INSERT OR REPLACE INTO tcgplayer_groups
               (group_id, set_code, name, abbreviation, published_on, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (g["groupId"], mapped_set_code, g["name"], abbr, g.get("publishedOn"), now_iso()),
        )
    conn.commit()

    # Step 2: Find which groups have sealed products we care about
    if set_code:
        sealed_rows = conn.execute(
            "SELECT tcgplayer_product_id, set_code FROM sealed_products WHERE tcgplayer_product_id IS NOT NULL AND set_code = ?",
            (set_code.lower(),),
        ).fetchall()
    else:
        sealed_rows = conn.execute(
            "SELECT tcgplayer_product_id, set_code FROM sealed_products WHERE tcgplayer_product_id IS NOT NULL"
        ).fetchall()

    # Map set_code -> set of tcgplayer_product_ids
    product_ids_by_set = {}
    for row in sealed_rows:
        product_ids_by_set.setdefault(row["set_code"], set()).add(row["tcgplayer_product_id"])

    # Map set_code -> group_id via tcgplayer_groups
    group_rows = conn.execute(
        "SELECT group_id, set_code FROM tcgplayer_groups WHERE set_code IS NOT NULL"
    ).fetchall()
    set_to_group = {r["set_code"]: r["group_id"] for r in group_rows}

    # Build list of (group_id, product_ids) to fetch
    groups_to_fetch = []
    for sc, pids in product_ids_by_set.items():
        gid = set_to_group.get(sc)
        if gid:
            groups_to_fetch.append((gid, pids))

    print(f"  {len(product_ids_by_set)} sets with sealed products, {len(groups_to_fetch)} mapped to TCGCSV groups")

    if not groups_to_fetch:
        print("No groups to fetch prices for.")
        if own_conn:
            conn.close()
        return {"groups_fetched": 0, "prices_for_today": 0}

    # Step 3: Fetch prices for each group
    groups_fetched = 0

    for gid, target_pids in groups_to_fetch:
        url = TCGCSV_PRICES_URL.format(group_id=gid)
        try:
            price_data = json.loads(current_run().fetch(
                url, source="tcgcsv", dataset="prices"))
        except urllib.error.HTTPError as e:
            print(f"  Group {gid}: HTTP {e.code}, skipping")
            time.sleep(0.1)
            continue

        groups_fetched += 1
        results = price_data.get("results", [])

        for entry in results:
            pid = str(entry.get("productId", ""))
            if pid not in target_pids:
                continue
            if entry.get("subTypeName") != "Normal":
                continue

            conn.execute(
                """INSERT OR IGNORE INTO sealed_prices
                   (tcgplayer_product_id, low_price, mid_price, high_price,
                    market_price, direct_low_price, observed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (pid, entry.get("lowPrice"), entry.get("midPrice"),
                 entry.get("highPrice"), entry.get("marketPrice"),
                 entry.get("directLowPrice"), today),
            )

        time.sleep(0.1)  # rate limit courtesy

    conn.commit()

    row_count = conn.execute(
        "SELECT COUNT(*) FROM sealed_prices WHERE observed_at = ?", (today,)
    ).fetchone()[0]

    print(f"  Fetched prices from {groups_fetched} groups")
    print(f"  {row_count} sealed product prices for {today}")
    if own_conn:
        conn.close()

    return {"groups_fetched": groups_fetched, "prices_for_today": row_count}


# -- TCGCSV sealed product import ------------------------------------------

# Ordered pattern list: first match wins.  (pattern, category, subtype)
SEALED_CATEGORY_PATTERNS = [
    ("collector booster display", "booster_box", "collector"),
    ("collector booster box", "booster_box", "collector"),
    ("play booster display", "booster_box", "play"),
    ("play booster box", "booster_box", "play"),
    ("draft booster display", "booster_box", "draft"),
    ("draft booster box", "booster_box", "draft"),
    ("set booster display", "booster_box", "set"),
    ("set booster box", "booster_box", "set"),
    ("booster display", "booster_box", None),
    ("booster box", "booster_box", None),
    ("display case", "booster_case", None),
    ("display master case", "booster_case", None),
    ("box case", "booster_case", None),
    ("bundle case", "booster_case", None),
    ("bundle", "bundle", None),
    ("fat pack", "bundle", None),
    ("commander deck", "deck", "commander"),
    ("starter kit", "deck", "starter"),
    ("challenger deck", "deck", "challenger"),
    ("theme deck", "deck", "theme"),
    ("prerelease pack", "limited_aid_tool", None),
    ("prerelease kit", "limited_aid_tool", None),
    ("draft night", "limited_aid_tool", None),
    ("omega pack", "booster_pack", "omega"),
    ("sleeved play booster", "booster_pack", "sleeved"),
    ("sleeved draft booster", "booster_pack", "sleeved"),
    ("sleeved set booster", "booster_pack", "sleeved"),
    ("sleeved booster", "booster_pack", "sleeved"),
    ("collector booster", "booster_pack", "collector"),
    ("play booster", "booster_pack", "play"),
    ("draft booster", "booster_pack", "draft"),
    ("set booster", "booster_pack", "set"),
    ("booster pack", "booster_pack", None),
    ("booster", "booster_pack", None),
]


def infer_sealed_category(name: str):
    """Infer (category, subtype) from a product name via ordered pattern matching."""
    lower = name.lower()
    for pattern, category, subtype in SEALED_CATEGORY_PATTERNS:
        if pattern in lower:
            return category, subtype
    return "unknown", None


def import_sealed_products(db_path: str, set_code: str = None):
    """Import sealed products from TCGCSV to supplement MTGJSON catalog."""
    import uuid as uuid_mod

    from mtg_collector.db.schema import init_db

    t0 = time.time()

    conn = sqlite3.connect(get_shared_write_path(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = OFF")
    init_db(conn)

    # Fixed namespace for deterministic UUID generation from tcgplayer product IDs
    TCGCSV_UUID_NAMESPACE = uuid_mod.UUID("a3b2c1d0-1234-5678-9abc-def012345678")

    # Step 1: Fetch and cache TCGCSV groups (reuse pattern from fetch_sealed_prices)
    print("Fetching TCGCSV groups...")
    groups_data = json.loads(current_run().fetch(
        TCGCSV_GROUPS_URL, source="tcgcsv", dataset="groups"))

    groups = groups_data.get("results", [])
    print(f"  {len(groups)} groups from TCGCSV")

    for g in groups:
        abbr = g.get("abbreviation", "")
        mapped_set_code = abbr.lower() if abbr else None
        conn.execute(
            """INSERT OR REPLACE INTO tcgplayer_groups
               (group_id, set_code, name, abbreviation, published_on, fetched_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (g["groupId"], mapped_set_code, g["name"], abbr, g.get("publishedOn"), now_iso()),
        )
    conn.commit()

    # Step 2: Determine which groups to scan
    if set_code:
        # Single set: find its group
        row = conn.execute(
            "SELECT group_id, name FROM tcgplayer_groups WHERE set_code = ?",
            (set_code.lower(),),
        ).fetchone()
        if not row:
            print(f"No TCGCSV group found for set code '{set_code}'")
            conn.close()
            return
        groups_to_scan = [(row["group_id"], set_code.lower(), row["name"])]
    else:
        # All groups that map to sets already in our DB (sets table or sealed_products)
        known_sets = set()
        for r in conn.execute("SELECT set_code FROM sets").fetchall():
            known_sets.add(r["set_code"])
        for r in conn.execute("SELECT DISTINCT set_code FROM sealed_products").fetchall():
            known_sets.add(r["set_code"])

        group_rows = conn.execute(
            "SELECT group_id, set_code, name FROM tcgplayer_groups WHERE set_code IS NOT NULL"
        ).fetchall()
        groups_to_scan = [
            (r["group_id"], r["set_code"], r["name"])
            for r in group_rows
            if r["set_code"] in known_sets
        ]

    print(f"  {len(groups_to_scan)} groups to scan for sealed products")

    if not groups_to_scan:
        print("No groups to scan.")
        conn.close()
        return

    # Step 3: Build set of existing tcgplayer_product_ids for dedup
    existing_pids = set()
    for r in conn.execute("SELECT tcgplayer_product_id FROM sealed_products WHERE tcgplayer_product_id IS NOT NULL"):
        existing_pids.add(r["tcgplayer_product_id"])

    imported_at = now_iso()
    total_inserted = 0
    total_skipped_cards = 0
    total_skipped_existing = 0

    for gid, sc, group_name in groups_to_scan:
        url = TCGCSV_PRODUCTS_URL.format(group_id=gid)
        try:
            product_data = json.loads(current_run().fetch(
                url, source="tcgcsv", dataset="products"))
        except urllib.error.HTTPError as e:
            print(f"  Group {gid} ({group_name}): HTTP {e.code}, skipping")
            time.sleep(0.1)
            continue

        results = product_data.get("results", [])
        group_inserted = 0

        for product in results:
            pid = str(product.get("productId", ""))

            # Skip products already in DB
            if pid in existing_pids:
                total_skipped_existing += 1
                continue

            # Filter out individual cards: skip if extendedData has Rarity or Number
            ext_data = product.get("extendedData", [])
            is_card = False
            for ed in ext_data:
                if ed.get("name") in ("Rarity", "Number"):
                    is_card = True
                    break
            if is_card:
                total_skipped_cards += 1
                continue

            product_name = product.get("name", "Unknown")

            # Generate deterministic UUID from tcgplayer product ID
            product_uuid = str(uuid_mod.uuid5(TCGCSV_UUID_NAMESPACE, pid))

            # Infer category and subtype from product name
            category, subtype = infer_sealed_category(product_name)

            # Ensure the set exists
            conn.execute(
                "INSERT OR IGNORE INTO sets (set_code, set_name) VALUES (?, ?)",
                (sc, group_name),
            )

            # Build TCGPlayer URL
            tcg_url = f"https://www.tcgplayer.com/product/{pid}"

            conn.execute(
                "INSERT OR IGNORE INTO sealed_products "
                "(uuid, name, set_code, category, subtype, tcgplayer_product_id, "
                "purchase_url_tcgplayer, imported_at, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'tcgcsv')",
                (product_uuid, product_name, sc, category, subtype, pid,
                 tcg_url, imported_at),
            )

            existing_pids.add(pid)
            group_inserted += 1

        total_inserted += group_inserted
        time.sleep(0.1)  # rate limit courtesy

    conn.commit()
    conn.close()

    elapsed = time.time() - t0
    print(f"  Inserted: {total_inserted} new sealed products")
    print(f"  Skipped: {total_skipped_existing} already existed, {total_skipped_cards} were individual cards")
    print(f"  Elapsed: {elapsed:.1f}s")


def _edhrec_slug(name: str) -> str:
    """Convert a card name to an EDHREC URL slug."""
    import re
    slug = name.lower()
    slug = re.sub(r"[',.]", "", slug)
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = slug.strip("-")
    return slug


def get_edhrec_dir() -> Path:
    """Get the EDHREC data directory."""
    return get_mtgc_home() / "edhrec"


def edhrec_fetch_set(conn: sqlite3.Connection) -> list:
    """Every legal commander in the catalog, ordered by name.

    Computed from ``cards`` alone. It must never read a tenant table
    (collection, decks, ...): the fetched URLs land in the shared catalog
    zone, and a fetch set chosen from holdings would reveal them (K3).
    """
    return conn.execute(
        """SELECT oracle_id, name FROM cards
           WHERE ((type_line LIKE '%Legendary%' AND type_line LIKE '%Creature%')
              OR oracle_text LIKE '%can be your commander%')
           AND json_extract(legalities, '$.commander') = 'legal'
           ORDER BY name"""
    ).fetchall()


def fetch_edhrec(db_path: str, force: bool = False):
    """Download EDHREC recommendation data for every legal commander."""
    t0 = time.time()

    from mtg_collector.db.connection import open_catalog_connection

    conn = open_catalog_connection(db_path)

    rows = edhrec_fetch_set(conn)
    conn.close()

    if not rows:
        print("No legal commanders found in the catalog.")
        return

    dest_dir = get_edhrec_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)

    print(f"Fetching EDHREC data for {len(rows)} commanders...")
    fetched = 0
    skipped = 0
    errors = 0

    for row in rows:
        slug = _edhrec_slug(row["name"])
        dest = dest_dir / f"{slug}.json"

        if dest.exists() and not force:
            skipped += 1
            continue

        url = f"https://json.edhrec.com/pages/commanders/{slug}.json"
        try:
            data = current_run().fetch(
                url, source="edhrec", dataset="commanders", timeout=15)
            with open(dest, "wb") as f:
                f.write(data)
            fetched += 1
            print(f"  {row['name']} -> {slug}.json")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                print(f"  {row['name']}: not found on EDHREC (404)")
            else:
                print(f"  {row['name']}: HTTP {e.code}")
            errors += 1
        except Exception as e:
            print(f"  {row['name']}: {e}")
            errors += 1

        time.sleep(0.2)  # rate limit

    elapsed = time.time() - t0
    print(f"\nFetched: {fetched}, Skipped (cached): {skipped}, Errors: {errors}")
    print(f"Elapsed: {elapsed:.1f}s")


def import_edhrec(db_path: str):
    """Import downloaded EDHREC data into SQLite."""
    from mtg_collector.db.schema import init_db

    t0 = time.time()

    edhrec_dir = get_edhrec_dir()
    if not edhrec_dir.exists():
        print(f"No EDHREC data directory at {edhrec_dir}")
        print("Run: mtg data fetch-edhrec")
        return

    json_files = list(edhrec_dir.glob("*.json"))
    if not json_files:
        print("No EDHREC JSON files found.")
        return

    conn = sqlite3.connect(get_shared_write_path(db_path))
    conn.row_factory = sqlite3.Row
    init_db(conn)

    # Build name -> oracle_id lookup
    card_rows = conn.execute("SELECT oracle_id, name FROM cards").fetchall()
    name_to_oracle = {r["name"].lower(): r["oracle_id"] for r in card_rows}

    commanders_processed = 0
    cards_imported = 0

    for jf in json_files:
        try:
            with open(jf) as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue

        # Extract commander name and cardlists from container.json_dict
        json_dict = (data.get("container") or {}).get("json_dict") or {}
        card_info = json_dict.get("card") or {}
        commander_name = card_info.get("name")
        if not commander_name:
            continue

        commander_oid = name_to_oracle.get(commander_name.lower())
        if not commander_oid:
            continue

        commanders_processed += 1

        # Total decks for this commander (inclusion values are raw counts)
        num_decks = data.get("num_decks_avg") or 1

        # Extract card recommendations from cardlists
        cardlists = json_dict.get("cardlists") or []
        rank = 0
        rows_to_insert = []
        fetched_at = now_iso()

        for cardlist in cardlists:
            cards = cardlist.get("cardviews") or []
            for card_entry in cards:
                card_name = card_entry.get("name")
                if not card_name:
                    continue
                card_oid = name_to_oracle.get(card_name.lower())
                if not card_oid:
                    continue

                rank += 1
                inclusion = card_entry.get("inclusion")
                synergy = card_entry.get("synergy")

                rows_to_insert.append((
                    commander_oid, card_oid,
                    inclusion / num_decks if inclusion is not None else None,
                    rank,
                    synergy if synergy is not None else None,
                    fetched_at,
                ))

        if rows_to_insert:
            conn.executemany(
                """INSERT OR REPLACE INTO edhrec_recommendations
                   (commander_oracle_id, card_oracle_id, inclusion_rate, rank, synergy_score, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                rows_to_insert,
            )
            cards_imported += len(rows_to_insert)

    conn.commit()
    conn.close()

    elapsed = time.time() - t0
    print(f"Commanders processed: {commanders_processed}")
    print(f"Cards imported: {cards_imported}")
    print(f"Elapsed: {elapsed:.1f}s")
