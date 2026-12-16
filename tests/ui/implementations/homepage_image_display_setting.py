"""
Hand-written implementation for homepage_image_display_setting.
Verifies the Card images control reflects the saved state, toggles between Crop
and Whole card, acknowledges the save, and persists across a reload.
"""


def steps(harness):
    harness.navigate("/")

    # Crop is the default
    harness.wait_for_visible("#image-display [data-v='crop'][aria-pressed='true']")

    harness.click_by_selector("#image-display [data-v='contain']")
    harness.assert_visible("#image-display [data-v='contain'][aria-pressed='true']")
    harness.assert_visible("#image-display [data-v='crop'][aria-pressed='false']")
    harness.wait_for_visible(".toast")

    harness.navigate("/")
    harness.wait_for_visible("#image-display [data-v='contain'][aria-pressed='true']")

    # Restore default
    harness.click_by_selector("#image-display [data-v='crop']")
    harness.wait_for_visible(".toast")

    harness.screenshot("final_state")
