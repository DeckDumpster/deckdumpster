"""
Hand-written implementation for homepage_recent_badge_absent_when_idle.
With no photo processing no link carries a badge; with one waiting, the
Photos (upload) link shows the count and Recent photos carries none.
"""

_SEED = """
import sqlite3
col = sqlite3.connect('/data/collection.sqlite')
col.execute("INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at) "
            "VALUES ('h.jpg', 'h.jpg', 'home-badge', 'READY_FOR_OCR', '2099-01-01', '2099-01-01')")
col.commit()
"""


def steps(harness):
    harness.navigate("/")
    harness.wait_for_visible("#image-display [aria-pressed='true']")
    harness.assert_element_count(".lk .badge", 0)
    harness.assert_text_absent("reading")

    harness.db_exec(_SEED)
    harness.navigate("/")
    harness.wait_for_visible("a[href='/upload'] .badge")
    harness.assert_element_count("a[href='/upload'] .badge:text-is('1 reading')", 1)
    harness.assert_element_count("a[href='/recent'] .badge", 0)

    harness.click_by_selector("a[href='/recent']")
    harness.wait_for_text("Review")

    harness.screenshot("final_state")
