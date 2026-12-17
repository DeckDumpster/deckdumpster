"""
Hand-written implementation for decks_create_modal_backdrop_close.

Opens the New Deck modal, clicks the backdrop to dismiss it, and verifies
the deck list is unchanged.
"""


def steps(harness):
    # start_page: /decks — auto-navigated by test runner.

    # Wait for deck grid to load
    harness.wait_for_text("Bolt Tribal")

    # Open the modal
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")

    # Click the backdrop to close the modal.
    # The backdrop is the scrim around the sheet.
    # Clicking the center would hit the inner .modal div, so we click at
    # position (10, 10) which is in the top-left corner of the backdrop,
    # outside the centered .modal content.
    harness.page.click(".scrim", position={"x": 10, "y": 10})

    # Verify the modal is no longer visible
    harness.wait_for_hidden(".sheet")

    # Verify the deck list is unchanged
    harness.assert_text_present("Bolt Tribal")
    harness.assert_text_present("Eldrazi Ramp")

    harness.screenshot("final_state")
