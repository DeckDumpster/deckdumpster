"""
Hand-written implementation for deck_share_button_copies_url.

Clicks the Share button on a deck page and verifies the button feedback.
"""


def steps(harness):
    harness.wait_for_text("Eldrazi Ramp")
    harness.page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Copy a link")')
    harness.wait_for_text("Copied!", timeout=5_000)
    harness.screenshot("final_state")
