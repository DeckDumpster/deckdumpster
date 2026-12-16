"""
Hand-written implementation for crack_pack_pick_cards.

Opens a pack in normal mode, picks a card, and verifies it appears
in the pick list sidebar.
"""


def steps(harness):
    # Navigate to the Open a pack tab
    harness.navigate("/crack")
    harness.wait_for_visible("#set-input")

    # Search for Foundations set
    harness.fill_by_selector("#set-input", "Foundations")
    harness.wait_for_visible("#set-dropdown button")

    # Select the first matching set
    harness.click_by_selector("#set-dropdown button")

    # Wait for the product buttons
    harness.wait_for_visible("#products button")

    # Uncheck surprise mode for normal (face-up) mode
    harness.click_by_selector("#surprise")

    # Open the pack
    harness.click_by_selector("#open-btn")

    # Wait for cards to appear face-up
    harness.wait_for_visible("#pack-grid .bt")

    # Click a card to pick it
    harness.click_by_selector("#pack-grid .bt")

    # Verify the card was added to the pick list
    harness.wait_for_visible(".picks .pick")
    harness.assert_element_count("#pick-count:text-is('1')", 1)

    harness.screenshot("final_state")
