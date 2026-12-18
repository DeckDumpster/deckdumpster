"""
Hand-written implementation for card_detail_dispose_listed_unlist.

Lists and unlists a copy, then loses and finds it.
"""


def steps(harness):
    # start_page: /card/lci/113
    harness.wait_for_text("Preacher of the Schism")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.click_by_selector('.copypanel [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Listed")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_visible('.copyrow .badge:has-text("Listed")')
    harness.click_by_selector('.copypanel [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Unlist")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_hidden(".copyrow .badge")
    harness.click_by_selector('.copypanel [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Lost")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_visible('.copyrow .badge:has-text("Lost")')
    harness.click_by_selector('.copypanel [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Found")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_hidden(".copyrow .badge")
    harness.screenshot("final_state")
