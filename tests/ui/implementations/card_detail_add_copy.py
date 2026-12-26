"""
Hand-written implementation for card_detail_add_copy.

Adds a copy of the printing in view from the Add a copy sheet.
"""


def steps(harness):
    # start_page: /card/blb/124
    harness.wait_for_text("Artist's Talent")
    harness.click_by_selector("#add")
    harness.wait_for_visible(".sheet-form")
    # The printing has two finishes, so one has to be chosen.
    harness.select_by_label(".sheet-form [name='finish']", "Non-foil")
    harness.fill_by_selector(".sheet-form [name='price']", "3.50")
    harness.fill_by_selector(".sheet-form [name='source']", "LGS")
    harness.click_by_selector(".sheet-form button[type=submit]")
    harness.wait_for_hidden(".sheet-form")
    harness.wait_for_visible(".copyrow")
    harness.screenshot("final_state")
