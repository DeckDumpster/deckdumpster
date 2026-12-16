"""
Hand-written implementation for decks_reassemble_unassigned_cards.

Opens Bolt Tribal (standalone deck detail page at /decks/1), imports an
expected list with one unassigned card (Cathar Commando), then clicks
the reassemble button to move it into the deck. Verifies the card
moves from Missing to Present.
"""


def steps(harness):
    harness.click_by_text("Bolt Tribal")
    harness.wait_for_visible('h1:has-text("Bolt Tribal")')
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Import expected list")')
    harness.fill_by_selector("#f-expected-list", "1 Cathar Commando (FDN) 139")
    harness.click_by_selector("#btn-import-expected-confirm")
    harness.wait_for_hidden(".sheet")
    harness.click_by_selector('#tabs [data-tab="stats"]')
    harness.wait_for_visible("#p-expected")
    harness.assert_text_present("Missing")
    harness.click_by_text("Reassemble 1 unassigned card")
    harness.wait_for_text("1/1 present")
    harness.assert_text_present("Cathar Commando")
    harness.assert_hidden("#reassemble-all")
    harness.screenshot("final_state")
