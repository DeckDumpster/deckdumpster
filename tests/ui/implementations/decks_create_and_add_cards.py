"""
Generated from intent: decks_create_and_add_cards
Generated at: 2026-03-01T00:14:07Z
System version: d11cf4c
Intent hash: 4f24d502aca65742
"""


def steps(harness):
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")
    harness.fill_by_placeholder("My Commander Deck", "Test Deck")
    harness.select_by_label("#f-format", "Commander / EDH")
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('h1:has-text("Test Deck")')
    harness.click_by_selector("#cards .empty [data-add]")
    harness.fill_by_placeholder("Search by name, or set and number", "Cathar")
    harness.click_by_selector('.picker-card:has-text("Cathar Commando")')
    harness.click_by_selector("#btn-add-picker")
    harness.wait_for_hidden(".sheet")
    harness.wait_for_visible('#cards .trow:has-text("Cathar Commando")')
    harness.screenshot("final_state")
