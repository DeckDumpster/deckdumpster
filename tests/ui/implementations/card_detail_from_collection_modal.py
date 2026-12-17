"""
Hand-written implementation for card_detail_from_collection_modal.

Goes from the collection's card modal to the card page.
"""


def steps(harness):
    # start_page: /collection
    harness.wait_for_visible("#vtbody .trow")
    harness.click_by_selector("#view-grid-btn")
    harness.click_by_selector("#vgrid .tile[data-i]")
    harness.wait_for_visible(".cardsheet")
    harness.click_by_text("Card page")
    harness.wait_for_visible(".cardpage .hero .frame")
    harness.assert_visible("#name")
    harness.screenshot("final_state")
