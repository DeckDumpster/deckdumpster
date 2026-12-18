"""
Hand-written implementation for card_detail_binder_assign.

Puts a free copy into a binder from its sheet.
"""


def steps(harness):
    # start_page: /card/mkm/210
    harness.wait_for_text("Judith, Carnage Connoisseur")
    harness.click_by_selector(".copyrow .cond")
    harness.wait_for_visible(".copypanel")
    harness.assert_text_present("Free")
    harness.click_by_selector('.copypanel [data-do="place"]')
    harness.select_by_label('select[name="binder"]', "Trade Binder")
    harness.wait_for_visible('.copypanel .pfacts a:has-text("Trade Binder")')
    harness.screenshot("final_state")
