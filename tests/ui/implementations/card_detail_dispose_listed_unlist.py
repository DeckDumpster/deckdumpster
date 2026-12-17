"""
Hand-written implementation for card_detail_dispose_listed_unlist.

Lists and unlists a copy, then loses and finds it.
"""


def steps(harness):
    # start_page: /card/lci/113
    harness.wait_for_text("Preacher of the Schism")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Listed")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_visible('.sheet .facts .badge:has-text("Listed")')
    harness.click_by_selector('.sheet [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Unlist")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_hidden(".sheet .facts .badge")
    harness.click_by_selector('.sheet [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Lost")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_visible('.sheet .facts .badge:has-text("Lost")')
    harness.click_by_selector('.sheet [data-do="status"]')
    harness.click_by_selector('.popover button:has-text("Found")')
    harness.click_by_selector('.sheet-form button[type="submit"]')
    harness.wait_for_hidden(".sheet .facts .badge")
    harness.screenshot("final_state")
