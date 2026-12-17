"""
Hand-written implementation for card_detail_direct_navigation.

Opens a card page by its address.
"""


def steps(harness):
    # start_page: /card/blb/124
    harness.wait_for_text("Artist's Talent")
    harness.assert_text_present("Enchantment")
    harness.assert_text_present("Bloomburrow")
    harness.assert_text_present("Rare")
    harness.assert_text_present("Lars Grant-West")
    harness.assert_visible('.hero [data-act="buy"]')
    harness.assert_visible(".site nav")
    harness.assert_visible('.prow[aria-selected="true"]')
    harness.screenshot("final_state")
