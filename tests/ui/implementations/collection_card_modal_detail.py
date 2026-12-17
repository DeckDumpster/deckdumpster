"""
Hand-written implementation for collection_card_modal_detail.

Opens a card modal from the collection table and verifies card details
are displayed, then closes the modal.
"""


def steps(harness):
    # Navigate to Collection page (default is table view)
    harness.navigate("/collection")
    harness.wait_for_visible("#vtbody .trow", timeout=5_000)
    harness.wait_for_visible("#vtbody .trow", timeout=5_000)

    # Click the card name cell to open the modal (avoids cells with
    # data-filter-type wrappers like Cost/Set which would intercept the click)
    harness.click_by_selector("#vtbody .trow .nm")

    # Wait for modal to appear
    harness.wait_for_visible(".cardsheet", timeout=5_000)

    # Verify card modal is displayed
    harness.assert_visible(".cardsheet")
    harness.screenshot("card_modal")

    # Close the modal
    harness.press_key("Escape")

    # Verify modal is hidden
    harness.wait_for_hidden(".cardsheet")

    harness.screenshot("final_state")
