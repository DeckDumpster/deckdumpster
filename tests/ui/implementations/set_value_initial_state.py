"""
The Set value page before any set is chosen: the title, the two switches, the
empty state and its action, and no results.
"""


def steps(harness):
    harness.navigate("/set-value")
    harness.assert_text_present("Set value")
    harness.wait_for_visible("#set-search")
    harness.assert_visible("#source [data-src='tcgplayer'][aria-pressed='true']")
    harness.assert_visible("#finish [data-fin='normal'][aria-pressed='true']")
    harness.assert_text_present("No analysis yet.")
    harness.assert_hidden("#results")
    harness.click_by_selector("#empty .empty-state-action")
    harness.assert_visible("#set-search:focus")
    harness.screenshot("final_state")
