"""
Hand-written implementation for card_detail_deck_assign.

Puts a free copy into a deck from its sheet.
"""


def steps(harness):
    # start_page: /card/fdn/139
    harness.wait_for_text("Cathar Commando")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.assert_text_present("Free")
    harness.click_by_selector('.copypanel [data-do="place"]')
    harness.select_by_label('select[name="deck"]', "Bolt Tribal")
    harness.wait_for_visible('.copypanel .pfacts a:has-text("Bolt Tribal")')
    harness.screenshot("final_state")
