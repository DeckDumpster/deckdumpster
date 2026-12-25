"""
Hand-written implementation for batches_detail_addressable_url.

Proves that /batches/:id is a real, bookmarkable detail page (not an
SPA modal). Direct-navigates to /batches/1, verifies the batch name,
type, deck assignment, and card grid all render from the pathname
parse alone.
"""


def steps(harness):
    # start_page: /batches/1 — auto-navigated by test runner.
    harness.wait_for_visible(".ctable .trow")

    # Heading is the batch name; the facts give its type and deck.
    harness.assert_text_present("Wednesday evening scan")
    harness.assert_text_present("Corners")
    harness.assert_text_present("Bolt Tribal")
    harness.assert_text_present("sideboard")

    # At least one of the three cards is listed.
    harness.assert_text_present("Condemn")

    # The section it belongs to.
    harness.assert_visible(".site nav a[href='/upload'][aria-current='page']")

    harness.screenshot("final_state")
