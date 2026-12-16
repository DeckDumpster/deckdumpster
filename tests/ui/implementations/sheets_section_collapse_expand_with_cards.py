"""
Hand-written implementation for sheets_section_collapse_expand_with_cards.

Loads BLB play sheets via the deep link, verifies Variants is expanded and
sheets are folded. Opens Common, checks cards and pull rates, then folds it.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.
    # 5 s because this is the page load, not an interaction.
    harness.wait_for_visible(".sec[data-sheet='rareMythicWithShowcase']", timeout=5_000)
    harness.assert_element_count(".sec[data-sheet]", 8)

    # Variants is expanded by default
    harness.assert_visible(".sec[data-variants] > button[aria-expanded='true']")

    harness.click_by_selector(".sec[data-sheet='common'] > button")
    harness.wait_for_visible(".sec[data-sheet='common'] .bt", timeout=5_000)

    # Each card shows its pull rate
    harness.assert_visible(".sec[data-sheet='common'] .badge.rate")

    harness.screenshot("expanded_common")

    # Click the header again to fold it
    harness.click_by_selector(".sec[data-sheet='common'] > button")
    harness.assert_hidden(".sec[data-sheet='common'] .bt")

    harness.screenshot("final_state")
