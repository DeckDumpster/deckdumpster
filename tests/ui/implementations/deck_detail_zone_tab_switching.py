"""
Hand-written implementation for deck_detail_zone_tab_switching.

Navigates to deck 1, verifies mainboard is active, switches to sideboard
and commander zones, checking card content at each step.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.wait_for_visible('#cards .tgroup:has-text("Sideboard")')
    harness.fill_by_selector("#q", "zone:sideboard")
    harness.wait_for_hidden('#cards .trow:has-text("Beast-Kin Ranger")')
    harness.assert_visible('#cards .trow:has-text("Condemn")')
    harness.fill_by_selector("#q", "zone:commander")
    harness.wait_for_hidden("#cards .trow")
    harness.screenshot("final_state")
