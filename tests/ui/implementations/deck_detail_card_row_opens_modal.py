"""
Hand-written implementation for deck_detail_card_row_opens_modal.

Clicks a grid card in the deck detail to open the card modal,
verifies modal content, then closes it.
"""


def steps(harness):
    harness.navigate("/decks/1")
    harness.click_by_selector('#cards .trow:has-text("Beast-Kin Ranger") .nm')
    harness.wait_for_visible(".sheet .cardsheet")
    harness.assert_text_present("In Bolt Tribal")
    harness.assert_text_present("Creature")
    harness.assert_text_present("Card page")
    harness.screenshot("modal_open")
    harness.page.keyboard.press("Escape")
    harness.wait_for_hidden(".sheet")
    harness.screenshot("final_state")
