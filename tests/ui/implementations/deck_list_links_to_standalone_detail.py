"""
Hand-written implementation for deck_list_links_to_standalone_detail.

Navigates to the deck list page, clicks a deck card, and verifies
it navigates to the unified deck page.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("Bolt Tribal")
    harness.click_by_text("Bolt Tribal")
    harness.wait_for_visible('h1:has-text("Bolt Tribal")')
    harness.assert_visible('#view [data-view="list"]')
    harness.assert_visible('#view [data-view="images"]')
    harness.assert_text_present("Sideboard")
    harness.screenshot("final_state")
