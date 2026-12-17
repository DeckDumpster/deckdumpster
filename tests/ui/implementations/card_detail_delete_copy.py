"""
Hand-written implementation for card_detail_delete_copy.

Deletes a copy from its sheet.
"""


def steps(harness):
    # start_page: /card/lci/113 — the confirm() is auto-accepted.
    harness.wait_for_text("Preacher of the Schism")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.click_by_selector('.sheet [data-do="more"]')
    harness.click_by_selector('.popover button:has-text("Delete copy")')
    harness.wait_for_hidden(".sheet")
    harness.wait_for_hidden(".copyrow")
    harness.screenshot("final_state")
