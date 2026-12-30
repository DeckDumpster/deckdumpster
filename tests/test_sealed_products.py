"""
Tests for sealed product schema, import, and repositories.

To run: uv run pytest tests/test_sealed_products.py -v
"""

import json
import sqlite3
import tempfile
import uuid as uuid_mod
from pathlib import Path
from unittest.mock import patch

import pytest

from mtg_collector.cli.data_cmd import infer_sealed_category
from mtg_collector.db.connection import close_connection, get_connection
from mtg_collector.db.models import (
    SealedCollectionEntry,
    SealedCollectionRepository,
    SealedProductRepository,
)
from mtg_collector.db.schema import SCHEMA_VERSION, get_current_version, init_db

# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def test_db():
    """Create a fresh temporary database with current schema."""
    close_connection()
    with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
        db_path = f.name

    conn = get_connection(db_path)
    init_db(conn)

    yield db_path, conn

    close_connection()
    Path(db_path).unlink(missing_ok=True)


@pytest.fixture
def mock_allprintings_with_sealed(tmp_path):
    """Create a minimal AllPrintings.json with cards AND sealed products."""
    data = {
        "data": {
            "TST": {
                "name": "Test Set",
                "cards": [
                    {
                        "uuid": "uuid-c01",
                        "name": "Plains",
                        "number": "1",
                        "setCode": "tst",
                        "rarity": "common",
                        "borderColor": "black",
                        "isFullArt": False,
                        "identifiers": {"scryfallId": "scry-c01"},
                        "purchaseUrls": {},
                    },
                ],
                "sealedProduct": [
                    {
                        "uuid": "sealed-uuid-001",
                        "name": "Test Set Play Booster Box",
                        "category": "booster_box",
                        "subtype": "play",
                        "cardCount": 540,
                        "productSize": 36,
                        "releaseDate": "2025-01-01",
                        "identifiers": {
                            "tcgplayerProductId": "12345",
                        },
                        "purchaseUrls": {
                            "tcgplayer": "https://tcg.com/tst-play-box",
                            "cardKingdom": "https://ck.com/tst-play-box",
                        },
                        "contents": {
                            "pack": [
                                {"code": "tst", "count": 36, "name": "Play Booster"}
                            ]
                        },
                    },
                    {
                        "uuid": "sealed-uuid-002",
                        "name": "Test Set Collector Booster Box",
                        "category": "booster_box",
                        "subtype": "collector",
                        "identifiers": {
                            "tcgplayerProductId": "12346",
                        },
                        "purchaseUrls": {
                            "tcgplayer": "https://tcg.com/tst-collector-box",
                        },
                    },
                    {
                        "uuid": "sealed-uuid-003",
                        "name": "Test Set Bundle",
                        "category": "bundle",
                        "identifiers": {},
                        "purchaseUrls": {},
                    },
                    {
                        # Sealed product with no uuid should be skipped
                        "name": "Bad Product No UUID",
                        "category": "unknown",
                        "identifiers": {},
                        "purchaseUrls": {},
                    },
                ],
                "booster": {},
            },
            "TS2": {
                "name": "Test Set Two",
                "cards": [],
                "sealedProduct": [
                    {
                        "uuid": "sealed-uuid-004",
                        "name": "TS2 Commander Deck",
                        "category": "deck",
                        "subtype": "commander",
                        "identifiers": {
                            "tcgplayerProductId": "99999",
                        },
                        "purchaseUrls": {},
                    },
                ],
            },
        }
    }
    path = tmp_path / "AllPrintings.json"
    path.write_text(json.dumps(data))
    return path


def _run_import(db_path, mock_path):
    """Helper to run import_mtgjson with mocked AllPrintings path."""
    from mtg_collector.cli.data_cmd import import_mtgjson

    with patch(
        "mtg_collector.cli.data_cmd.get_allprintings_path", return_value=mock_path
    ):
        import_mtgjson(db_path)


# =============================================================================
# Schema Tests
# =============================================================================


class TestSealedSchema:
    def test_sealed_tables_created(self, test_db):
        """Verify sealed product tables exist after init_db."""
        _, conn = test_db
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = [r[0] for r in tables]
        assert "sealed_products" in table_names
        assert "sealed_collection" in table_names
        assert "sealed_prices" in table_names
        assert "tcgplayer_groups" in table_names

    def test_sealed_collection_view_created(self, test_db):
        """Verify sealed_collection_view exists."""
        _, conn = test_db
        views = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='view' ORDER BY name"
        ).fetchall()
        view_names = [r[0] for r in views]
        assert "sealed_collection_view" in view_names

    def test_sealed_collection_status_constraint(self, test_db):
        """Status CHECK constraint rejects invalid values."""
        _, conn = test_db
        # Insert a sealed product first
        conn.execute(
            "INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')"
        )
        conn.execute(
            "INSERT INTO sealed_products (uuid, name, set_code, category, imported_at) "
            "VALUES ('sp-1', 'Test Box', 'tst', 'booster_box', '2025-01-01')"
        )
        # Valid status should work
        conn.execute(
            "INSERT INTO sealed_collection (sealed_product_uuid, status, added_at) "
            "VALUES ('sp-1', 'opened', '2025-01-01')"
        )
        # Invalid status should fail
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO sealed_collection (sealed_product_uuid, status, added_at) "
                "VALUES ('sp-1', 'destroyed', '2025-01-01')"
            )


class TestMigrationV17ToV18:
    def test_migration(self):
        """Create a v17 DB, run init_db, verify v18 tables exist."""
        close_connection()
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
            db_path = f.name

        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON")

        # Create minimal v15 schema (needed for migration chain through v16, v17)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cards ( cmc REAL, type_line TEXT, color_identity TEXT,
                oracle_id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sets (
                set_code TEXT PRIMARY KEY,
                set_name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS printings (
                scryfall_id TEXT PRIMARY KEY,
                oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
                set_code TEXT NOT NULL REFERENCES sets(set_code),
                collector_number TEXT,
                rarity TEXT,
                promo INTEGER DEFAULT 0,
                artist TEXT
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_number TEXT,
                seller_name TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS collection (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scryfall_id TEXT NOT NULL REFERENCES printings(scryfall_id),
                finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
                condition TEXT NOT NULL DEFAULT 'Near Mint',
                language TEXT NOT NULL DEFAULT 'English',
                purchase_price REAL,
                acquired_at TEXT NOT NULL,
                source TEXT NOT NULL,
                source_image TEXT,
                notes TEXT,
                tags TEXT,
                tradelist INTEGER DEFAULT 0,
                is_alter INTEGER DEFAULT 0,
                proxy INTEGER DEFAULT 0,
                signed INTEGER DEFAULT 0,
                misprint INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'owned'
                    CHECK(status IN ('owned', 'ordered', 'listed', 'sold', 'removed', 'traded', 'gifted', 'lost')),
                sale_price REAL,
                order_id INTEGER REFERENCES orders(id)
            );
            CREATE VIEW IF NOT EXISTS collection_view AS
            SELECT c.id, card.name, s.set_name, p.set_code,
                   p.collector_number, p.rarity, p.promo,
                   c.finish, c.condition, c.language,
                   c.purchase_price, c.acquired_at, c.source,
                   c.source_image, c.notes, c.tags, c.tradelist,
                   c.status, c.sale_price, c.scryfall_id, p.oracle_id,
                   c.order_id
            FROM collection c
            JOIN printings p ON c.scryfall_id = p.scryfall_id
            JOIN cards card ON p.oracle_id = card.oracle_id
            JOIN sets s ON p.set_code = s.set_code;
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mtgjson_uuid_map (
                uuid TEXT PRIMARY KEY,
                set_code TEXT NOT NULL,
                collector_number TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                set_code TEXT NOT NULL,
                collector_number TEXT NOT NULL,
                source TEXT NOT NULL,
                price_type TEXT NOT NULL,
                price REAL NOT NULL,
                observed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS price_fetch_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fetched_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mtgjson_printings (
                uuid TEXT PRIMARY KEY,
                scryfall_id TEXT,
                name TEXT NOT NULL,
                set_code TEXT NOT NULL,
                number TEXT NOT NULL,
                rarity TEXT,
                border_color TEXT,
                is_full_art INTEGER DEFAULT 0,
                frame_effects TEXT,
                ck_url TEXT,
                ck_url_foil TEXT,
                imported_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mtgjson_booster_sheets (
                id INTEGER PRIMARY KEY,
                set_code TEXT NOT NULL,
                product TEXT NOT NULL,
                sheet_name TEXT NOT NULL,
                is_foil INTEGER DEFAULT 0,
                uuid TEXT NOT NULL,
                weight INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS mtgjson_booster_configs (
                id INTEGER PRIMARY KEY,
                set_code TEXT NOT NULL,
                product TEXT NOT NULL,
                variant_index INTEGER NOT NULL,
                variant_weight INTEGER NOT NULL,
                sheet_name TEXT NOT NULL,
                card_count INTEGER NOT NULL
            );
        """)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (17, '2025-01-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        # Now init_db should migrate v17 -> v18
        conn2 = get_connection(db_path)
        init_db(conn2)

        assert get_current_version(conn2) == SCHEMA_VERSION

        tables = conn2.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        table_names = [r[0] for r in tables]
        assert "sealed_products" in table_names
        assert "sealed_collection" in table_names
        assert "sealed_prices" in table_names
        assert "tcgplayer_groups" in table_names

        views = conn2.execute(
            "SELECT name FROM sqlite_master WHERE type='view' ORDER BY name"
        ).fetchall()
        view_names = [r[0] for r in views]
        assert "sealed_collection_view" in view_names

        close_connection()
        Path(db_path).unlink(missing_ok=True)


class TestMigrationV18ToV19:
    def test_migration(self):
        """Create a v18 DB (with sealed tables but no price view), run init_db, verify v19."""
        close_connection()
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
            db_path = f.name

        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON")

        # Build a minimal v18 schema: core tables + sealed tables (no latest_sealed_prices view)
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            -- mtgjson_printings arrived at v16, so a database at this version has
            -- it.  Present here so migrations that add a column to it -- v51 adds
            -- `side` -- have something to alter.
            CREATE TABLE IF NOT EXISTS mtgjson_printings (
                uuid            TEXT PRIMARY KEY,
                printing_id     TEXT,
                name            TEXT NOT NULL,
                set_code        TEXT NOT NULL,
                number          TEXT NOT NULL,
                rarity          TEXT,
                border_color    TEXT,
                is_full_art     INTEGER DEFAULT 0,
                frame_effects   TEXT,
                ck_url          TEXT,
                ck_url_foil     TEXT,
                imported_at     TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cards ( cmc REAL, type_line TEXT, color_identity TEXT,
                oracle_id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sets (
                set_code TEXT PRIMARY KEY,
                set_name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS printings (
                scryfall_id TEXT PRIMARY KEY,
                oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
                set_code TEXT NOT NULL REFERENCES sets(set_code),
                collector_number TEXT,
                rarity TEXT,
                promo INTEGER DEFAULT 0,
                artist TEXT
            );
            CREATE TABLE IF NOT EXISTS collection (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scryfall_id TEXT NOT NULL REFERENCES printings(scryfall_id),
                finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
                condition TEXT NOT NULL DEFAULT 'Near Mint',
                language TEXT NOT NULL DEFAULT 'English',
                purchase_price REAL,
                acquired_at TEXT NOT NULL,
                source TEXT NOT NULL,
                source_image TEXT,
                notes TEXT,
                tags TEXT,
                tradelist INTEGER DEFAULT 0,
                is_alter INTEGER DEFAULT 0,
                proxy INTEGER DEFAULT 0,
                signed INTEGER DEFAULT 0,
                misprint INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'owned',
                sale_price REAL,
                order_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                set_code TEXT NOT NULL,
                collector_number TEXT NOT NULL,
                source TEXT NOT NULL,
                price_type TEXT NOT NULL,
                price REAL NOT NULL,
                observed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sealed_products (
                uuid TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                set_code TEXT NOT NULL,
                category TEXT,
                subtype TEXT,
                tcgplayer_product_id TEXT,
                card_count INTEGER,
                product_size INTEGER,
                release_date TEXT,
                purchase_url_tcgplayer TEXT,
                purchase_url_cardkingdom TEXT,
                contents_json TEXT,
                imported_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sealed_collection (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
                quantity INTEGER NOT NULL DEFAULT 1,
                condition TEXT NOT NULL DEFAULT 'Sealed',
                purchase_price REAL,
                purchase_date TEXT,
                source TEXT,
                seller_name TEXT,
                notes TEXT,
                status TEXT NOT NULL DEFAULT 'owned',
                sale_price REAL,
                added_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sealed_prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tcgplayer_product_id TEXT NOT NULL,
                low_price REAL,
                mid_price REAL,
                high_price REAL,
                market_price REAL,
                direct_low_price REAL,
                observed_at TEXT NOT NULL,
                UNIQUE(tcgplayer_product_id, observed_at)
            );
            CREATE TABLE IF NOT EXISTS tcgplayer_groups (
                group_id INTEGER PRIMARY KEY,
                set_code TEXT,
                name TEXT NOT NULL,
                abbreviation TEXT,
                published_on TEXT,
                fetched_at TEXT NOT NULL
            );
            CREATE VIEW IF NOT EXISTS sealed_collection_view AS
            SELECT sc.id, sp.name FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid;
        """)
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (18, '2025-01-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        # Now init_db should migrate v18 -> v19
        conn2 = get_connection(db_path)
        init_db(conn2)

        assert get_current_version(conn2) == SCHEMA_VERSION

        views = conn2.execute(
            "SELECT name FROM sqlite_master WHERE type='view' ORDER BY name"
        ).fetchall()
        view_names = [r[0] for r in views]
        assert "latest_sealed_prices" in view_names

        # Verify the view is functional (should return empty result, not error)
        rows = conn2.execute("SELECT * FROM latest_sealed_prices").fetchall()
        assert rows == []

        close_connection()
        Path(db_path).unlink(missing_ok=True)


# =============================================================================
# Import Tests
# =============================================================================


class TestSealedImport:
    def test_sealed_products_imported(self, test_db, mock_allprintings_with_sealed):
        """Import populates sealed_products with correct count."""
        db_path, _ = test_db
        _run_import(db_path, mock_allprintings_with_sealed)

        conn = sqlite3.connect(db_path)
        # 3 products from TST + 1 from TS2 = 4 (the one without uuid is skipped)
        count = conn.execute("SELECT COUNT(*) FROM sealed_products").fetchone()[0]
        assert count == 4
        conn.close()

    def test_sealed_product_data(self, test_db, mock_allprintings_with_sealed):
        """Check sealed product fields are correctly stored."""
        db_path, _ = test_db
        _run_import(db_path, mock_allprintings_with_sealed)

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM sealed_products WHERE uuid = 'sealed-uuid-001'"
        ).fetchone()

        assert row["name"] == "Test Set Play Booster Box"
        assert row["set_code"] == "tst"
        assert row["category"] == "booster_box"
        assert row["subtype"] == "play"
        assert row["tcgplayer_product_id"] == "12345"
        assert row["card_count"] == 540
        assert row["product_size"] == 36
        assert row["release_date"] == "2025-01-01"
        assert row["purchase_url_tcgplayer"] == "https://tcg.com/tst-play-box"
        assert row["purchase_url_cardkingdom"] == "https://ck.com/tst-play-box"
        assert row["contents_json"] is not None
        contents = json.loads(row["contents_json"])
        assert "pack" in contents
        conn.close()

    def test_sealed_product_minimal_fields(self, test_db, mock_allprintings_with_sealed):
        """Sealed product with minimal fields (no tcgplayer ID, no URLs) imports OK."""
        db_path, _ = test_db
        _run_import(db_path, mock_allprintings_with_sealed)

        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT * FROM sealed_products WHERE uuid = 'sealed-uuid-003'"
        ).fetchone()

        assert row["name"] == "Test Set Bundle"
        assert row["category"] == "bundle"
        assert row["subtype"] is None
        assert row["tcgplayer_product_id"] is None
        assert row["purchase_url_tcgplayer"] is None
        assert row["contents_json"] is None
        conn.close()

    def test_sealed_import_idempotent(self, test_db, mock_allprintings_with_sealed):
        """Re-import produces same counts (INSERT OR IGNORE)."""
        db_path, _ = test_db
        _run_import(db_path, mock_allprintings_with_sealed)
        _run_import(db_path, mock_allprintings_with_sealed)

        conn = sqlite3.connect(db_path)
        count = conn.execute("SELECT COUNT(*) FROM sealed_products").fetchone()[0]
        assert count == 4
        conn.close()

    def test_sealed_products_across_sets(self, test_db, mock_allprintings_with_sealed):
        """Sealed products from multiple sets are all imported."""
        db_path, _ = test_db
        _run_import(db_path, mock_allprintings_with_sealed)

        conn = sqlite3.connect(db_path)
        tst_count = conn.execute(
            "SELECT COUNT(*) FROM sealed_products WHERE set_code = 'tst'"
        ).fetchone()[0]
        ts2_count = conn.execute(
            "SELECT COUNT(*) FROM sealed_products WHERE set_code = 'ts2'"
        ).fetchone()[0]
        assert tst_count == 3
        assert ts2_count == 1
        conn.close()


# =============================================================================
# SealedProductRepository Tests
# =============================================================================


class TestSealedProductRepository:
    @pytest.fixture
    def repo(self, test_db, mock_allprintings_with_sealed):
        """Set up a repo with imported sealed products."""
        db_path, conn = test_db
        _run_import(db_path, mock_allprintings_with_sealed)
        # Re-open with row_factory for repositories
        conn2 = sqlite3.connect(db_path)
        conn2.row_factory = sqlite3.Row
        return SealedProductRepository(conn2)

    def test_get(self, repo):
        product = repo.get("sealed-uuid-001")
        assert product is not None
        assert product.name == "Test Set Play Booster Box"
        assert product.category == "booster_box"
        assert product.subtype == "play"

    def test_get_not_found(self, repo):
        assert repo.get("nonexistent") is None

    def test_get_by_tcgplayer_id(self, repo):
        product = repo.get_by_tcgplayer_id("12345")
        assert product is not None
        assert product.uuid == "sealed-uuid-001"

    def test_get_by_tcgplayer_id_not_found(self, repo):
        assert repo.get_by_tcgplayer_id("00000") is None

    def test_search_by_name(self, repo):
        results = repo.search_by_name("Play Booster")
        assert len(results) == 1
        assert results[0].uuid == "sealed-uuid-001"

    def test_search_by_name_case_insensitive(self, repo):
        results = repo.search_by_name("play booster")
        assert len(results) == 1

    def test_search_by_name_partial(self, repo):
        results = repo.search_by_name("Bundle")
        assert len(results) == 1
        assert results[0].uuid == "sealed-uuid-003"

    def test_search_by_name_multiple_results(self, repo):
        results = repo.search_by_name("Booster Box")
        assert len(results) == 2

    def test_list_by_set(self, repo):
        products = repo.list_by_set("tst")
        assert len(products) == 3

    def test_list_by_set_empty(self, repo):
        products = repo.list_by_set("nonexistent")
        assert len(products) == 0

    def test_list_sets_with_products(self, repo):
        sets = repo.list_sets_with_products()
        codes = [s["set_code"] for s in sets]
        assert "tst" in codes
        assert "ts2" in codes

    def test_count(self, repo):
        assert repo.count() == 4


# =============================================================================
# SealedCollectionRepository Tests
# =============================================================================


class TestSealedCollectionRepository:
    @pytest.fixture
    def repos(self, test_db, mock_allprintings_with_sealed):
        """Set up repos with imported sealed products."""
        db_path, conn = test_db
        _run_import(db_path, mock_allprintings_with_sealed)
        conn2 = sqlite3.connect(db_path)
        conn2.row_factory = sqlite3.Row
        product_repo = SealedProductRepository(conn2)
        collection_repo = SealedCollectionRepository(conn2)
        return product_repo, collection_repo, conn2

    def test_add_and_get(self, repos):
        _, repo, conn = repos
        entry = SealedCollectionEntry(
            id=None,
            sealed_product_uuid="sealed-uuid-001",
            quantity=2,
            purchase_price=149.99,
            purchase_date="2025-01-15",
            source="tcgplayer",
            seller_name="Card Shop",
            notes="Great deal",
        )
        new_id = repo.add(entry)
        assert new_id is not None

        fetched = repo.get(new_id)
        assert fetched is not None
        assert fetched.sealed_product_uuid == "sealed-uuid-001"
        assert fetched.quantity == 2
        assert fetched.purchase_price == 149.99
        assert fetched.status == "owned"
        assert fetched.added_at is not None
        conn.commit()

    def test_update(self, repos):
        _, repo, conn = repos
        entry = SealedCollectionEntry(
            id=None,
            sealed_product_uuid="sealed-uuid-001",
        )
        new_id = repo.add(entry)
        conn.commit()

        fetched = repo.get(new_id)
        fetched.notes = "Updated note"
        fetched.quantity = 5
        assert repo.update(fetched) is True

        updated = repo.get(new_id)
        assert updated.notes == "Updated note"
        assert updated.quantity == 5
        conn.commit()

    def test_delete(self, repos):
        _, repo, conn = repos
        entry = SealedCollectionEntry(
            id=None,
            sealed_product_uuid="sealed-uuid-001",
        )
        new_id = repo.add(entry)
        conn.commit()

        assert repo.delete(new_id) is True
        assert repo.get(new_id) is None

    def test_delete_nonexistent(self, repos):
        _, repo, _ = repos
        assert repo.delete(99999) is False

    def test_list_all(self, repos):
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-002"))
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-004"))
        conn.commit()

        results = repo.list_all()
        assert len(results) == 3

    def test_list_all_filter_by_set(self, repos):
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-004"))
        conn.commit()

        tst = repo.list_all(set_code="tst")
        assert len(tst) == 1
        ts2 = repo.list_all(set_code="ts2")
        assert len(ts2) == 1

    def test_list_all_filter_by_status(self, repos):
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        entry2 = SealedCollectionEntry(
            id=None, sealed_product_uuid="sealed-uuid-002", status="opened"
        )
        repo.add(entry2)
        conn.commit()

        owned = repo.list_all(status="owned")
        assert len(owned) == 1
        opened = repo.list_all(status="opened")
        assert len(opened) == 1

    def test_dispose_owned_to_sold(self, repos):
        _, repo, conn = repos
        new_id = repo.add(
            SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001")
        )
        conn.commit()

        assert repo.dispose(new_id, "sold", sale_price=200.00) == new_id
        entry = repo.get(new_id)
        assert entry.status == "sold"
        assert entry.sale_price == 200.00

    def test_dispose_owned_to_opened(self, repos):
        _, repo, conn = repos
        new_id = repo.add(
            SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001")
        )
        conn.commit()

        assert repo.dispose(new_id, "opened") == new_id
        assert repo.get(new_id).status == "opened"

    def test_dispose_invalid_transition(self, repos):
        _, repo, conn = repos
        new_id = repo.add(
            SealedCollectionEntry(
                id=None, sealed_product_uuid="sealed-uuid-001", status="opened"
            )
        )
        conn.commit()

        with pytest.raises(ValueError, match="Cannot transition"):
            repo.dispose(new_id, "sold")

    def test_dispose_nonexistent(self, repos):
        _, repo, _ = repos
        with pytest.raises(ValueError, match="not found"):
            repo.dispose(99999, "sold")

    def test_stats_empty(self, repos):
        _, repo, _ = repos
        stats = repo.stats()
        assert stats["total_entries"] == 0
        assert stats["total_quantity"] == 0
        assert stats["total_cost"] == 0

    def test_stats_with_entries(self, repos):
        _, repo, conn = repos
        repo.add(
            SealedCollectionEntry(
                id=None,
                sealed_product_uuid="sealed-uuid-001",
                quantity=2,
                purchase_price=150.00,
            )
        )
        repo.add(
            SealedCollectionEntry(
                id=None,
                sealed_product_uuid="sealed-uuid-002",
                quantity=1,
                purchase_price=250.00,
            )
        )
        conn.commit()

        stats = repo.stats()
        assert stats["total_entries"] == 2
        assert stats["total_quantity"] == 3
        assert stats["total_cost"] == 550.00  # (150*2) + (250*1)
        assert "owned" in stats["by_status"]
        assert stats["by_status"]["owned"]["count"] == 2
        assert stats["by_status"]["owned"]["quantity"] == 3

    def test_stats_market_value_no_prices(self, repos):
        """Stats include market_value and gain_loss fields (zero when no prices)."""
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(
            id=None, sealed_product_uuid="sealed-uuid-001",
            quantity=2, purchase_price=150.00,
        ))
        conn.commit()

        stats = repo.stats()
        assert "market_value" in stats
        assert "gain_loss" in stats
        assert stats["market_value"] == 0
        assert stats["gain_loss"] == -300.00  # 0 - (150*2)

    def test_stats_market_value_with_prices(self, repos):
        """Stats compute market_value from latest_sealed_prices."""
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(
            id=None, sealed_product_uuid="sealed-uuid-001",
            quantity=2, purchase_price=100.00,
        ))
        conn.commit()

        # Insert price for tcgplayer_product_id "12345" (matches sealed-uuid-001)
        conn.execute("""
            INSERT INTO sealed_prices (tcgplayer_product_id, low_price, mid_price,
                high_price, market_price, direct_low_price, observed_at)
            VALUES ('12345', 100.0, 150.0, 200.0, 125.0, NULL, '2025-06-01')
        """)
        conn.commit()

        stats = repo.stats()
        assert stats["market_value"] == 250.0  # 125 * 2
        assert stats["gain_loss"] == 50.0  # 250 - (100*2)

    def test_list_all_includes_price_columns(self, repos):
        """list_all() includes market/low/mid/high price columns (NULL when no prices)."""
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        conn.commit()

        results = repo.list_all()
        assert len(results) == 1
        row = results[0]
        # Price columns present but NULL (no price data loaded)
        assert "market_price" in row
        assert "low_price" in row
        assert "mid_price" in row
        assert "high_price" in row
        assert row["market_price"] is None

    def test_list_all_includes_contents_json(self, repos):
        """list_all() includes contents_json from sealed_products."""
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        conn.commit()

        results = repo.list_all()
        assert len(results) == 1
        row = results[0]
        assert "contents_json" in row
        # sealed-uuid-001 has contents_json with a "pack" key (from fixture)
        if row["contents_json"]:
            contents = json.loads(row["contents_json"])
            assert "pack" in contents

    def test_list_all_with_prices(self, repos):
        """list_all() returns price data when sealed_prices has data."""
        _, repo, conn = repos
        repo.add(SealedCollectionEntry(id=None, sealed_product_uuid="sealed-uuid-001"))
        conn.commit()

        # Insert a price row for tcgplayer_product_id "12345" (matches sealed-uuid-001)
        conn.execute("""
            INSERT INTO sealed_prices (tcgplayer_product_id, low_price, mid_price,
                high_price, market_price, direct_low_price, observed_at)
            VALUES ('12345', 100.0, 150.0, 200.0, 125.0, NULL, '2025-06-01')
        """)
        conn.commit()

        results = repo.list_all()
        assert len(results) == 1
        row = results[0]
        assert row["market_price"] == 125.0
        assert row["low_price"] == 100.0
        assert row["mid_price"] == 150.0
        assert row["high_price"] == 200.0


# =============================================================================
# Category Inference Tests
# =============================================================================


class TestCategoryInference:
    """Test infer_sealed_category() pattern matching."""

    def test_collector_booster_box(self):
        assert infer_sealed_category("Duskmourn Collector Booster Box") == ("booster_box", "collector")

    def test_collector_booster_display(self):
        assert infer_sealed_category("Foundations Collector Booster Display") == ("booster_box", "collector")

    def test_play_booster_box(self):
        assert infer_sealed_category("Aetherdrift Play Booster Box") == ("booster_box", "play")

    def test_play_booster_display(self):
        assert infer_sealed_category("Aetherdrift Play Booster Display") == ("booster_box", "play")

    def test_draft_booster_box(self):
        assert infer_sealed_category("Innistrad Draft Booster Box") == ("booster_box", "draft")

    def test_set_booster_box(self):
        assert infer_sealed_category("Midnight Hunt Set Booster Box") == ("booster_box", "set")

    def test_generic_booster_box(self):
        assert infer_sealed_category("Alpha Booster Box") == ("booster_box", None)

    def test_bundle(self):
        assert infer_sealed_category("Duskmourn Bundle") == ("bundle", None)

    def test_fat_pack(self):
        assert infer_sealed_category("Magic 2015 Fat Pack") == ("bundle", None)

    def test_commander_deck(self):
        assert infer_sealed_category("Bloomburrow Commander Deck") == ("deck", "commander")

    def test_starter_kit(self):
        assert infer_sealed_category("2025 Starter Kit") == ("deck", "starter")

    def test_challenger_deck(self):
        assert infer_sealed_category("2024 Challenger Deck") == ("deck", "challenger")

    def test_omega_pack(self):
        assert infer_sealed_category("Aetherdrift Omega Pack") == ("booster_pack", "omega")

    def test_sleeved_booster(self):
        assert infer_sealed_category("Duskmourn Sleeved Booster") == ("booster_pack", "sleeved")

    def test_collector_booster_pack(self):
        assert infer_sealed_category("Foundations Collector Booster") == ("booster_pack", "collector")

    def test_play_booster_pack(self):
        assert infer_sealed_category("Foundations Play Booster") == ("booster_pack", "play")

    def test_draft_booster_pack(self):
        assert infer_sealed_category("Innistrad Draft Booster") == ("booster_pack", "draft")

    def test_set_booster_pack(self):
        assert infer_sealed_category("Midnight Hunt Set Booster") == ("booster_pack", "set")

    def test_generic_booster_pack(self):
        assert infer_sealed_category("Alpha Booster Pack") == ("booster_pack", None)

    def test_generic_booster(self):
        assert infer_sealed_category("Alpha Booster") == ("booster_pack", None)

    def test_prerelease_pack(self):
        assert infer_sealed_category("Duskmourn Prerelease Pack") == ("limited_aid_tool", None)

    def test_prerelease_kit(self):
        assert infer_sealed_category("Duskmourn Prerelease Kit") == ("limited_aid_tool", None)

    def test_display_case(self):
        assert infer_sealed_category("Foundations Display Case") == ("booster_case", None)

    def test_unknown(self):
        assert infer_sealed_category("Mystery Product XYZ") == ("unknown", None)

    def test_case_insensitive(self):
        assert infer_sealed_category("COLLECTOR BOOSTER BOX") == ("booster_box", "collector")

    def test_most_specific_wins(self):
        """'collector booster box' should match booster_box/collector, not booster_pack/collector."""
        cat, sub = infer_sealed_category("Test Set Collector Booster Box")
        assert cat == "booster_box"
        assert sub == "collector"

    def test_pattern_ordering_box_before_pack(self):
        """'collector booster display' should match booster_box, not booster_pack."""
        cat, sub = infer_sealed_category("Collector Booster Display")
        assert cat == "booster_box"
        assert sub == "collector"


# =============================================================================
# UUID Generation Tests
# =============================================================================


class TestTcgcsvUuidGeneration:
    """Test deterministic UUID generation from TCGPlayer product IDs."""

    TCGCSV_UUID_NAMESPACE = uuid_mod.UUID("a3b2c1d0-1234-5678-9abc-def012345678")

    def test_deterministic(self):
        """Same product ID always produces the same UUID."""
        uuid1 = str(uuid_mod.uuid5(self.TCGCSV_UUID_NAMESPACE, "656321"))
        uuid2 = str(uuid_mod.uuid5(self.TCGCSV_UUID_NAMESPACE, "656321"))
        assert uuid1 == uuid2

    def test_different_ids_produce_different_uuids(self):
        uuid1 = str(uuid_mod.uuid5(self.TCGCSV_UUID_NAMESPACE, "656321"))
        uuid2 = str(uuid_mod.uuid5(self.TCGCSV_UUID_NAMESPACE, "656322"))
        assert uuid1 != uuid2

    def test_is_valid_uuid(self):
        result = str(uuid_mod.uuid5(self.TCGCSV_UUID_NAMESPACE, "12345"))
        parsed = uuid_mod.UUID(result)
        assert parsed.version == 5


# =============================================================================
# Card Filtering Tests
# =============================================================================


class TestCardFiltering:
    """Test the logic for distinguishing sealed products from individual cards."""

    def test_card_has_rarity(self):
        """Products with 'Rarity' in extendedData are individual cards."""
        ext_data = [{"name": "Rarity", "value": "R"}, {"name": "CardType", "value": "Something"}]
        is_card = any(ed.get("name") in ("Rarity", "Number") for ed in ext_data)
        assert is_card is True

    def test_card_has_number(self):
        """Products with 'Number' in extendedData are individual cards."""
        ext_data = [{"name": "Number", "value": "42"}]
        is_card = any(ed.get("name") in ("Rarity", "Number") for ed in ext_data)
        assert is_card is True

    def test_sealed_product_no_rarity_or_number(self):
        """Sealed products don't have Rarity or Number in extendedData."""
        ext_data = [{"name": "SubType", "value": "Normal"}]
        is_card = any(ed.get("name") in ("Rarity", "Number") for ed in ext_data)
        assert is_card is False

    def test_empty_extended_data(self):
        """Products with empty extendedData are not cards."""
        ext_data = []
        is_card = any(ed.get("name") in ("Rarity", "Number") for ed in ext_data)
        assert is_card is False


# =============================================================================
# Migration v19 → v20 Tests
# =============================================================================


class TestMigrationV19ToV20:
    def test_migration_adds_source_column(self):
        """Create a v19 DB, run init_db, verify source column is added."""
        close_connection()
        with tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False) as f:
            db_path = f.name

        conn = sqlite3.connect(db_path)
        conn.execute("PRAGMA foreign_keys = ON")

        # Build a minimal v19 schema with sealed_products but no source column
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            );
            -- mtgjson_printings arrived at v16, so a database at this version has
            -- it.  Present here so migrations that add a column to it -- v51 adds
            -- `side` -- have something to alter.
            CREATE TABLE IF NOT EXISTS mtgjson_printings (
                uuid            TEXT PRIMARY KEY,
                printing_id     TEXT,
                name            TEXT NOT NULL,
                set_code        TEXT NOT NULL,
                number          TEXT NOT NULL,
                rarity          TEXT,
                border_color    TEXT,
                is_full_art     INTEGER DEFAULT 0,
                frame_effects   TEXT,
                ck_url          TEXT,
                ck_url_foil     TEXT,
                imported_at     TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS cards ( cmc REAL, type_line TEXT, color_identity TEXT,
                oracle_id TEXT PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sets (
                set_code TEXT PRIMARY KEY,
                set_name TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS printings (
                scryfall_id TEXT PRIMARY KEY,
                oracle_id TEXT NOT NULL REFERENCES cards(oracle_id),
                set_code TEXT NOT NULL REFERENCES sets(set_code),
                collector_number TEXT,
                rarity TEXT,
                promo INTEGER DEFAULT 0,
                artist TEXT
            );
            CREATE TABLE IF NOT EXISTS collection (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scryfall_id TEXT NOT NULL REFERENCES printings(scryfall_id),
                finish TEXT NOT NULL CHECK(finish IN ('nonfoil', 'foil', 'etched')),
                condition TEXT NOT NULL DEFAULT 'Near Mint',
                language TEXT NOT NULL DEFAULT 'English',
                purchase_price REAL,
                acquired_at TEXT NOT NULL,
                source TEXT NOT NULL,
                source_image TEXT,
                notes TEXT,
                tags TEXT,
                tradelist INTEGER DEFAULT 0,
                is_alter INTEGER DEFAULT 0,
                proxy INTEGER DEFAULT 0,
                signed INTEGER DEFAULT 0,
                misprint INTEGER DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'owned',
                sale_price REAL,
                order_id INTEGER
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                set_code TEXT NOT NULL,
                collector_number TEXT NOT NULL,
                source TEXT NOT NULL,
                price_type TEXT NOT NULL,
                price REAL NOT NULL,
                observed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sealed_products (
                uuid TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                set_code TEXT NOT NULL,
                category TEXT NOT NULL,
                subtype TEXT,
                tcgplayer_product_id TEXT,
                card_count INTEGER,
                product_size INTEGER,
                release_date TEXT,
                purchase_url_tcgplayer TEXT,
                purchase_url_cardkingdom TEXT,
                contents_json TEXT,
                imported_at TEXT NOT NULL,
                FOREIGN KEY (set_code) REFERENCES sets(set_code)
            );
            CREATE TABLE IF NOT EXISTS sealed_collection (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sealed_product_uuid TEXT NOT NULL REFERENCES sealed_products(uuid),
                quantity INTEGER NOT NULL DEFAULT 1,
                condition TEXT NOT NULL DEFAULT 'Near Mint',
                purchase_price REAL,
                purchase_date TEXT,
                source TEXT,
                seller_name TEXT,
                notes TEXT,
                status TEXT NOT NULL DEFAULT 'owned',
                sale_price REAL,
                added_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sealed_prices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tcgplayer_product_id TEXT NOT NULL,
                low_price REAL,
                mid_price REAL,
                high_price REAL,
                market_price REAL,
                direct_low_price REAL,
                observed_at TEXT NOT NULL,
                UNIQUE(tcgplayer_product_id, observed_at)
            );
            CREATE TABLE IF NOT EXISTS tcgplayer_groups (
                group_id INTEGER PRIMARY KEY,
                set_code TEXT,
                name TEXT NOT NULL,
                abbreviation TEXT,
                published_on TEXT,
                fetched_at TEXT NOT NULL
            );
            CREATE VIEW IF NOT EXISTS sealed_collection_view AS
            SELECT sc.id, sp.name FROM sealed_collection sc
            JOIN sealed_products sp ON sc.sealed_product_uuid = sp.uuid;
            CREATE VIEW IF NOT EXISTS latest_sealed_prices AS
            SELECT tcgplayer_product_id, low_price, mid_price, high_price,
                   market_price, direct_low_price, observed_at
            FROM sealed_prices
            WHERE observed_at = (SELECT MAX(observed_at) FROM sealed_prices);
        """)

        # Insert a pre-existing sealed product (should get source='mtgjson' default)
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test')")
        conn.execute(
            "INSERT INTO sealed_products (uuid, name, set_code, category, imported_at) "
            "VALUES ('old-uuid', 'Old Product', 'tst', 'booster_box', '2025-01-01')"
        )
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (19, '2025-01-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        # Now init_db should migrate v19 -> v20
        conn2 = get_connection(db_path)
        init_db(conn2)

        assert get_current_version(conn2) == SCHEMA_VERSION

        # Verify source column exists
        cursor = conn2.execute("PRAGMA table_info(sealed_products)")
        columns = [row[1] for row in cursor.fetchall()]
        assert "source" in columns

        # Verify existing row got default 'mtgjson'
        row = conn2.execute(
            "SELECT source FROM sealed_products WHERE uuid = 'old-uuid'"
        ).fetchone()
        assert row[0] == "mtgjson"

        close_connection()
        Path(db_path).unlink(missing_ok=True)


# =============================================================================
# MTGJSON Re-import Preserves TCGCSV Products
# =============================================================================


class TestMtgjsonReimportPreservesTcgcsv:
    def test_tcgcsv_products_survive_reimport(self, test_db, mock_allprintings_with_sealed):
        """MTGJSON re-import only deletes source='mtgjson', preserving TCGCSV products."""
        db_path, conn = test_db

        # First import from MTGJSON
        _run_import(db_path, mock_allprintings_with_sealed)

        # Manually insert a TCGCSV-sourced product
        conn2 = sqlite3.connect(db_path)
        conn2.execute(
            "INSERT OR IGNORE INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')"
        )
        conn2.execute(
            "INSERT INTO sealed_products "
            "(uuid, name, set_code, category, tcgplayer_product_id, imported_at, source) "
            "VALUES ('tcgcsv-uuid-001', 'Test Omega Pack', 'tst', 'booster_pack', '999999', '2025-01-01', 'tcgcsv')"
        )
        conn2.commit()

        # Verify TCGCSV product exists
        count = conn2.execute(
            "SELECT COUNT(*) FROM sealed_products WHERE source = 'tcgcsv'"
        ).fetchone()[0]
        assert count == 1

        # Re-import MTGJSON data
        _run_import(db_path, mock_allprintings_with_sealed)

        # TCGCSV product should survive
        count = conn2.execute(
            "SELECT COUNT(*) FROM sealed_products WHERE source = 'tcgcsv'"
        ).fetchone()[0]
        assert count == 1

        # MTGJSON products should still be there too (re-imported)
        mtgjson_count = conn2.execute(
            "SELECT COUNT(*) FROM sealed_products WHERE source = 'mtgjson'"
        ).fetchone()[0]
        assert mtgjson_count == 4  # from fixture

        conn2.close()


# =============================================================================
# Source Field in SealedProduct Dataclass
# =============================================================================


class TestSealedProductSource:
    def test_source_field_default(self, test_db, mock_allprintings_with_sealed):
        """MTGJSON-imported products have source='mtgjson'."""
        db_path, conn = test_db
        _run_import(db_path, mock_allprintings_with_sealed)

        conn2 = sqlite3.connect(db_path)
        conn2.row_factory = sqlite3.Row
        repo = SealedProductRepository(conn2)

        product = repo.get("sealed-uuid-001")
        assert product is not None
        assert product.source == "mtgjson"
        conn2.close()

    def test_source_field_tcgcsv(self, test_db):
        """Manually inserted TCGCSV product has source='tcgcsv'."""
        db_path, conn = test_db

        conn.execute(
            "INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')"
        )
        conn.execute(
            "INSERT INTO sealed_products "
            "(uuid, name, set_code, category, imported_at, source) "
            "VALUES ('tcgcsv-uuid', 'Omega Pack', 'tst', 'booster_pack', '2025-01-01', 'tcgcsv')"
        )
        conn.commit()

        repo = SealedProductRepository(conn)
        product = repo.get("tcgcsv-uuid")
        assert product is not None
        assert product.source == "tcgcsv"


# =============================================================================
# latest_sealed_prices: most recent row PER product (efj-mtgc-gyp)
# =============================================================================


def _seed_prices(conn, rows):
    """rows = [(product_id, observed_at, market_price), ...]"""
    conn.executemany(
        "INSERT INTO sealed_prices (tcgplayer_product_id, observed_at, market_price,"
        " low_price, mid_price, high_price, direct_low_price)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(p, d, m, m - 1, m, m + 1, m - 2) for p, d, m in rows],
    )
    conn.commit()


class TestLatestSealedPricesPerProduct:
    """The view must return the newest row per tcgplayer_product_id.

    A global MAX(observed_at) filter silently drops every product that was absent
    from the most recent fetch, even when it has usable price history.
    """

    def test_product_absent_from_latest_fetch_keeps_its_earlier_price(self, test_db):
        """Priced on day 1 but not day 2 => still visible, with the day-1 price."""
        _, conn = test_db
        _seed_prices(conn, [
            ("prod-stale", "2026-01-01", 100.0),   # only ever priced on day 1
            ("prod-fresh", "2026-01-01", 50.0),
            ("prod-fresh", "2026-01-02", 55.0),    # day 2 = global max
        ])

        rows = {
            r["tcgplayer_product_id"]: r
            for r in conn.execute("SELECT * FROM latest_sealed_prices")
        }

        assert "prod-stale" in rows, "product missing from newest fetch was dropped"
        assert rows["prod-stale"]["market_price"] == 100.0
        assert rows["prod-stale"]["observed_at"] == "2026-01-01"
        # and the freshly-priced product still resolves to its newest row
        assert rows["prod-fresh"]["market_price"] == 55.0
        assert rows["prod-fresh"]["observed_at"] == "2026-01-02"

    def test_row_count_equals_distinct_products_with_any_price(self, test_db):
        """One row per product that has any price row at all."""
        _, conn = test_db
        _seed_prices(conn, [
            ("a", "2026-01-01", 1.0), ("a", "2026-01-02", 2.0), ("a", "2026-01-03", 3.0),
            ("b", "2026-01-01", 10.0), ("b", "2026-01-02", 20.0),
            ("c", "2026-01-01", 100.0),
            ("d", "2026-01-03", 7.0),
        ])

        distinct = conn.execute(
            "SELECT COUNT(DISTINCT tcgplayer_product_id) FROM sealed_prices"
        ).fetchone()[0]
        view_rows = conn.execute(
            "SELECT COUNT(*) FROM latest_sealed_prices"
        ).fetchone()[0]

        assert distinct == 4
        assert view_rows == distinct

    def test_single_price_row_product_is_visible(self, test_db):
        """A product with exactly one price row appears with that row."""
        _, conn = test_db
        _seed_prices(conn, [
            ("only-once", "2026-01-01", 42.0),
            ("noisy", "2026-01-05", 9.0),
        ])

        row = conn.execute(
            "SELECT * FROM latest_sealed_prices WHERE tcgplayer_product_id = 'only-once'"
        ).fetchone()

        assert row is not None
        assert row["market_price"] == 42.0
        assert row["observed_at"] == "2026-01-01"

    def test_per_product_latest_differs_from_global_latest(self, test_db):
        """The view is genuinely per-product, not the global-max set."""
        _, conn = test_db
        _seed_prices(conn, [
            ("p1", "2026-01-01", 1.0),
            ("p2", "2026-01-02", 2.0),
            ("p3", "2026-01-03", 3.0),
        ])

        global_max_rows = conn.execute(
            "SELECT COUNT(*) FROM sealed_prices"
            " WHERE observed_at = (SELECT MAX(observed_at) FROM sealed_prices)"
        ).fetchone()[0]
        view_rows = conn.execute("SELECT COUNT(*) FROM latest_sealed_prices").fetchone()[0]

        assert global_max_rows == 1, "global-max filter sees only the newest day"
        assert view_rows == 3, "per-product view sees every product"
        assert view_rows != global_max_rows

    def test_no_duplicate_rows_per_product(self, test_db):
        """UNIQUE(tcgplayer_product_id, observed_at) makes ties impossible.

        Two rows for the same product can never share an observed_at, so the
        per-product MAX resolves to exactly one row. Documented by asserting the
        constraint is enforced and that the view never duplicates a product.
        """
        _, conn = test_db
        _seed_prices(conn, [
            ("dup", "2026-01-01", 5.0),
            ("dup", "2026-01-02", 6.0),
        ])

        # A tie on (product, observed_at) is rejected by the schema.
        with pytest.raises(sqlite3.IntegrityError):
            _seed_prices(conn, [("dup", "2026-01-02", 99.0)])
        conn.rollback()

        rows = conn.execute(
            "SELECT tcgplayer_product_id, COUNT(*) AS n FROM latest_sealed_prices"
            " GROUP BY tcgplayer_product_id HAVING n > 1"
        ).fetchall()
        assert rows == [], "view returned more than one row for a product"

    def test_stats_market_value_includes_stale_priced_products(self, test_db):
        """/sealed stats must value a product whose newest price is not from today."""
        _, conn = test_db
        conn.execute("INSERT INTO sets (set_code, set_name) VALUES ('tst', 'Test Set')")
        conn.executemany(
            "INSERT INTO sealed_products (uuid, name, set_code, category,"
            " tcgplayer_product_id, imported_at) VALUES (?, ?, 'tst', 'booster_box', ?, '2026-01-01')",
            [("u-stale", "Stale Box", "prod-stale"), ("u-fresh", "Fresh Box", "prod-fresh")],
        )
        conn.executemany(
            "INSERT INTO sealed_collection (sealed_product_uuid, quantity, status, added_at)"
            " VALUES (?, 1, 'owned', '2026-01-01')",
            [("u-stale",), ("u-fresh",)],
        )
        _seed_prices(conn, [
            ("prod-stale", "2026-01-01", 100.0),
            ("prod-fresh", "2026-01-02", 55.0),
        ])

        stats = SealedCollectionRepository(conn).stats()

        assert stats["market_value"] == 155.0, "stale-priced product valued at zero"


class TestMigrationV44ToV45:
    """An existing DB carrying the old global-max view gets it redefined."""

    def test_existing_db_view_is_redefined(self, test_db):
        """Simulate a pre-v45 DB, re-run init_db, verify per-product semantics."""
        db_path, conn = test_db

        # Reinstate the old (buggy) view definition and roll the version back.
        conn.execute("DROP VIEW IF EXISTS latest_sealed_prices")
        conn.execute("""
            CREATE VIEW latest_sealed_prices AS
            SELECT tcgplayer_product_id, low_price, mid_price, high_price,
                   market_price, direct_low_price, observed_at
            FROM sealed_prices
            WHERE observed_at = (SELECT MAX(observed_at) FROM sealed_prices)
        """)
        _seed_prices(conn, [
            ("keeps", "2026-01-01", 100.0),
            ("newer", "2026-01-02", 55.0),
        ])
        conn.execute("DELETE FROM schema_version")
        conn.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (44, '2026-01-01T00:00:00Z')"
        )
        conn.commit()

        # Old view drops the stale product.
        assert conn.execute("SELECT COUNT(*) FROM latest_sealed_prices").fetchone()[0] == 1

        close_connection()
        conn2 = get_connection(db_path)
        init_db(conn2)

        assert get_current_version(conn2) == SCHEMA_VERSION
        assert conn2.execute("SELECT COUNT(*) FROM latest_sealed_prices").fetchone()[0] == 2
        row = conn2.execute(
            "SELECT * FROM latest_sealed_prices WHERE tcgplayer_product_id = 'keeps'"
        ).fetchone()
        assert row["market_price"] == 100.0

        # Idempotent: a second init_db is a no-op and leaves the view correct.
        init_db(conn2)
        assert conn2.execute("SELECT COUNT(*) FROM latest_sealed_prices").fetchone()[0] == 2
        close_connection()
