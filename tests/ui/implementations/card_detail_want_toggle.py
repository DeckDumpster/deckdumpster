"""
Hand-written implementation for card_detail_want_toggle.

Adds the printing in view to the wishlist from Buy, and takes it off.
"""


def steps(harness):
    # start_page: /card/blb/124
    harness.wait_for_text("Artist's Talent")
    harness.click_by_selector('.hero [data-act="buy"]')
    # The menu says what the page last read, so each change is read back before it is opened again.
    with harness.page.expect_response(lambda r: "/api/wishlist?" in r.url):
        harness.click_by_selector('.popover button:has-text("Add to wishlist")')
    harness.click_by_selector('.hero [data-act="buy"]')
    harness.wait_for_visible('.popover button:has-text("Remove from wishlist")')
    with harness.page.expect_response(lambda r: "/api/wishlist?" in r.url):
        harness.click_by_selector('.popover button:has-text("Remove from wishlist")')
    harness.click_by_selector('.hero [data-act="buy"]')
    harness.wait_for_visible('.popover button:has-text("Add to wishlist")')
    harness.screenshot("final_state")
