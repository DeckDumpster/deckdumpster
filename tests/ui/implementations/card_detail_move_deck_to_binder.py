"""
Hand-written implementation for card_detail_move_deck_to_binder.

Moves a deck's copy to a binder from its sheet.
"""


def steps(harness):
    # start_page: /card/fdn/100
    harness.wait_for_text("Beast-Kin Ranger")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.assert_visible('.copypanel .pfacts a:has-text("Bolt Tribal")')
    harness.click_by_selector('.copypanel [data-do="place"]')
    harness.select_by_label('select[name="binder"]', "Foil Collection")
    harness.wait_for_visible('.copypanel .pfacts a:has-text("Foil Collection")')
    harness.screenshot("final_state")
