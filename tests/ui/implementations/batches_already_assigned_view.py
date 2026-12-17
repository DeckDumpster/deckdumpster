"""
Hand-written implementation for batches_already_assigned_view.

Verifies that an already-assigned batch shows status text instead of assignment controls.
"""


def steps(harness):
    # Navigate to the Batches page
    harness.navigate("/batches")
    harness.wait_for_text("Wednesday evening scan")

    # Click on the assigned batch
    harness.click_by_text("Wednesday evening scan")

    # Wait for the deck it went to
    harness.wait_for_visible(".deckline")
    harness.assert_text_present("Bolt Tribal")
    harness.assert_text_present("sideboard")

    # No way to put it in another deck
    harness.assert_element_count("button:has-text('Put in a deck')", 0)

    harness.screenshot("final_state")
