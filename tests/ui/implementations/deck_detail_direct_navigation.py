"""
Hand-written implementation for deck_detail_direct_navigation.

Navigates directly to /decks/1 and verifies the standalone deck detail
page renders with deck name, metadata, zone tabs, and card table.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.wait_for_visible('h1:has-text("Bolt Tribal")')
    harness.assert_text_present("Modern")
    harness.assert_text_present("Constructed")
    harness.assert_text_present("Sideboard")
    harness.assert_visible('#cards .trow:has-text("Beast-Kin Ranger")')
    harness.assert_visible('#tabs [data-tab="stats"]')
    harness.assert_visible("#addbtn")
    harness.assert_visible("#edit")
    harness.assert_visible("#more")
    harness.screenshot("final_state")
