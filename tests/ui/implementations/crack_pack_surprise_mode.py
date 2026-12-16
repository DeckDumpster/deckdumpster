"""
Hand-written implementation for crack_pack_surprise_mode.

Opens a surprise mode pack, verifies cards are face-down, reveals one card,
then reveals all remaining cards with the Reveal All button.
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

    # Surprise mode is checked by default — open the pack
    harness.click_by_selector("#open-btn")

    # Wait for face-down cards to appear
    harness.wait_for_visible("#pack-grid .bt.down")
    harness.screenshot("face_down_pack")

    # Click one card to reveal it
    harness.click_by_selector("#pack-grid .bt.down .art")

    # Click Reveal All to show remaining cards
    harness.click_by_selector("#reveal-all-btn")

    # All cards should now be face-up
    harness.wait_for_hidden("#pack-grid .bt.down")
    harness.screenshot("final_state")
