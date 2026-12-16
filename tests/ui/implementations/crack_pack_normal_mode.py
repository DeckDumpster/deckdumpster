"""
Hand-written implementation for crack_pack_normal_mode.

Opens a pack in normal mode with surprise disabled, verifies all cards
appear face-up immediately with set info in the header.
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

    # Uncheck surprise mode
    harness.click_by_selector("#surprise")

    # Open the pack
    harness.click_by_selector("#open-btn")

    # Wait for cards to appear
    harness.wait_for_visible("#pack-grid .bt")

    # Verify pack header shows set info
    harness.assert_text_present("fdn")

    # No cards should be face-down in normal mode
    harness.assert_hidden("#pack-grid .bt.down")

    harness.screenshot("final_state")
