"""
Hand-written implementation for decks_create_modal_opens.

Opens the New Deck modal and verifies the three-tab picker (Blank /
Preconstructed / Jumpstart) is wired up: Blank mode shows the core
form fields, switching to Preconstructed swaps in the set picker.
"""


def steps(harness):
    harness.navigate("/decks")
    harness.wait_for_text("New deck")
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name")
    harness.assert_visible('.sheet [data-mode="blank"][aria-pressed="true"]')
    harness.assert_visible('.sheet [data-mode="precon"]')
    harness.assert_visible('.sheet [data-mode="jumpstart"]')
    harness.assert_visible("#f-format")
    harness.assert_visible("#f-description")
    harness.assert_visible('.sheet [data-state="idea"][aria-pressed="true"]')
    harness.click_by_selector(".sheet summary")
    harness.assert_visible("#f-sleeve")
    harness.assert_visible("#f-deckbox")
    harness.assert_visible("#f-location")
    harness.assert_visible('.sheet .foot .btn-primary:has-text("Create deck")')
    harness.assert_visible('.sheet .foot [data-close]')
    harness.click_by_selector('.sheet [data-mode="precon"]')
    harness.wait_for_visible("#mode-import")
    harness.assert_visible("#f-set")
    harness.assert_visible("#f-deck")
    harness.assert_hidden("#mode-blank")
    harness.assert_visible('.sheet .foot .btn-primary:has-text("Import deck")')
