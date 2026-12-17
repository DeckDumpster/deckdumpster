"""
Hand-written implementation for card_detail_from_collection_modal.

Goes from the collection's card modal to the card page.
"""


def steps(harness):
    # start_page: /collection
    harness.wait_for_visible("tr[data-idx]")
    harness.click_by_selector("#view-grid-btn")
    harness.click_by_selector(".sheet-card[data-idx]")
    harness.wait_for_visible(".card-modal-overlay.active")
    harness.click_by_text("Full page")
    harness.wait_for_visible(".cardpage .hero .frame")
    harness.assert_visible("#name")
    harness.screenshot("final_state")
