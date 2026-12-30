"""
Hand-written implementation for collection_stats_growth_chart_renders.

Seeds acquisition history and price history via harness.db_exec, then opens the
result-stats modal and verifies the "Growth over time" chart actually renders
instead of falling back to the empty-state placeholder.
"""

from tests.stored_series import container_script

# Spread acquired_at over the last 120 days and write price rows every 5th day
# (deliberate gaps, so the server-side forward-fill is exercised) for both
# sources in both price_types, plus buylist rows the endpoint must ignore.
#
# Prices go into /data/shared.sqlite, NOT /data/collection.sqlite: the test
# container sets MTGC_SHARED_DB and attach_shared() creates temp views that
# shadow the main-schema tables, so rows written to collection.sqlite's
# `prices` table are invisible to the server.
_SEED = """
import sqlite3, datetime as dt
col = sqlite3.connect('/data/collection.sqlite')
sh = sqlite3.connect('/data/shared.sqlite')
today = dt.date.today()
ids = [r[0] for r in col.execute("SELECT id FROM collection ORDER BY id")]
for n, cid in enumerate(ids):
    d = today - dt.timedelta(days=120 - (n * 120 // max(len(ids), 1)))
    col.execute("UPDATE collection SET acquired_at=? WHERE id=?",
                (d.isoformat() + "T12:00:00.000Z", cid))
col.commit()
pids = [r[0] for r in col.execute("SELECT DISTINCT printing_id FROM collection")]
q = ",".join("?" * len(pids))
pairs = [tuple(r) for r in sh.execute(
    "SELECT DISTINCT set_code, collector_number FROM printings "
    "WHERE printing_id IN (%s)" % q, pids)]
rows = []
for i, (sc, cn) in enumerate(pairs):
    base = 2.0 + (i % 20)
    for k in range(0, 121, 5):
        d = (today - dt.timedelta(days=120 - k)).isoformat()
        grow = 1.0 + k / 240.0
        for src, pt, mult in (('tcgplayer', 'normal', 1.0),
                              ('cardkingdom', 'normal', 0.92),
                              ('tcgplayer', 'foil', 2.4),
                              ('cardkingdom', 'foil', 2.2),
                              ('cardkingdom', 'buylist_normal', 0.4)):
            rows.append((sc, cn, src, pt, round(base * grow * mult, 2), d))
sh.executemany("INSERT OR REPLACE INTO prices "
               "(set_code,collector_number,source,price_type,price,observed_at) "
               "VALUES (?,?,?,?,?,?)", rows)
sh.commit()
"""


# The y coordinates of each line the chart draws.
_DRAWN = r"""(() => [...document.querySelectorAll('#growth-chart svg path')].map(
  p => [...p.getAttribute('d').matchAll(/[ML]([\d.]+),([\d.]+)/g)].map(m => Number(m[2]))))()"""


def steps(harness):
    # The --test fixture has no acquisition spread and almost no prices, so
    # the chart would otherwise be a single point at $0.
    harness.db_exec(_SEED)
    harness.db_exec(container_script())

    # Reload so the collection list is served from the seeded DB.
    harness.navigate("/collection")
    harness.wait_for_visible("#vtbody .trow", timeout=15_000)
    harness.wait_for_text("45 cards", timeout=15_000)

    # Open the result-stats modal from the inline result count.
    harness.click_by_selector("#status")
    harness.wait_for_visible("#stats-modal-content", timeout=10_000)

    # The growth section is the first section in the modal.
    harness.assert_text_present("Growth over time")

    # The chart is fetched lazily when the modal opens, so wait for the chart.
    harness.wait_for_visible("#growth-chart svg", timeout=15_000)
    harness.assert_visible("#growth-range-pills")

    # Neither the empty state nor the fetch-failure state may be showing.
    harness.assert_text_absent("No acquisition history for the current filter")
    harness.assert_text_absent("Failed to load growth history")

    # Three lines are drawn: the cards owned, then their value at each store.
    drawn = harness.page.evaluate(_DRAWN)
    assert len(drawn) == 3, f"expected the count and two value lines, got {len(drawn)}"
    counts, tcg, ck = drawn
    # The chart opens on the 3M default, so each line is the 90-day window
    # (91 inclusive days) rather than the full 121 days seeded.
    assert [len(line) for line in drawn] == [91, 91, 91]
    # An SVG's y grows downward: the collection grows, and neither value is flat zero.
    assert counts[-1] < counts[0], f"count line did not rise: {counts[0]} -> {counts[-1]}"
    baseline = max(tcg + ck)
    assert min(tcg) < baseline and min(ck) < baseline, "a value line is flat"

    harness.screenshot("final_state")
