"""A photo not yet read is listed with its progress and can be deleted."""

_SEED = """
import sqlite3
col = sqlite3.connect('/data/collection.sqlite')
col.execute("INSERT INTO ingest_images (filename, stored_name, md5, status, created_at, updated_at) "
            "VALUES ('u.jpg', 'u.jpg', 'upload-list', 'READY_FOR_OCR', '2099-01-01', '2099-01-01')")
col.commit()
"""


def steps(harness):
    harness.db_exec(_SEED)
    harness.navigate("/upload")
    harness.wait_for_visible(".shot[title='u.jpg'] .badge")

    harness.click_by_selector("[aria-label='Delete u.jpg']")
    harness.wait_for_hidden(".shot[title='u.jpg']")

    harness.screenshot("final_state")
