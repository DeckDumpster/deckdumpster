"""
Hand-written implementation for card_detail_dfc_flip.

Flips a two-faced card to its back face.
"""


def steps(harness):
    # start_page: /card/lci/158
    harness.wait_for_text("Ojer Axonil, Deepest Might")
    harness.assert_text_present("Legendary")
    harness.click_by_selector('.hero [data-act="flip"]')
    harness.wait_for_visible('#name:has-text("Temple of Power")')
    harness.assert_visible('#type:has-text("Land")')
    harness.screenshot("final_state")
