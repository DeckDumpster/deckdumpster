"""
Hand-written implementation for card_detail_move_deck_to_binder.

Moves a deck's copy to a binder from its sheet.
"""


def steps(harness):
    # start_page: /card/fdn/100
    harness.wait_for_text("Beast-Kin Ranger")
    harness.click_by_selector(".copyrow .cid")
    harness.wait_for_visible(".sheet .copysheet")
    harness.assert_visible('.sheet .facts a:has-text("Bolt Tribal")')
    harness.click_by_selector('.sheet [data-do="place"]')
    harness.select_by_label('select[name="binder"]', "Foil Collection")
    harness.wait_for_visible('.sheet .facts a:has-text("Foil Collection")')
    harness.screenshot("final_state")
