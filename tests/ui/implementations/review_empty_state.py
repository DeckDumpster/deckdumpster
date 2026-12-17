"""
An empty queue. The photos are removed from the instance's database first.
"""


def steps(harness):
    harness.db_exec(
        "import sqlite3\n"
        "conn = sqlite3.connect('/data/collection.sqlite', timeout=30)\n"
        "conn.execute('DELETE FROM ingest_images')\n"
        "conn.commit()\n"
    )
    harness.navigate("/recent")
    harness.wait_for_text("Nothing to review.")
    harness.assert_visible("#item a[href='/upload']")
    harness.assert_visible("#file:disabled")

    harness.screenshot("final_state")
