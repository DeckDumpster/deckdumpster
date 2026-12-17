"""
Hand-written implementation for deck_detail_card_links_to_card_page.

Navigates to a deck detail page, clicks a grid card to open the modal,
then clicks the "Full page" link to navigate to the card detail page.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.click_by_selector('#cards .trow:has-text("Beast-Kin Ranger") .nm')
    harness.wait_for_visible(".sheet .cardsheet")
    harness.click_by_text("Card page")
    harness.wait_for_visible(".cardpage .hero .frame")
    harness.assert_text_present("Beast-Kin Ranger")
    harness.screenshot("final_state")
