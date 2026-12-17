"""
Hand-written implementation for decks_new_modal_mode_tabs_and_save_label.

Opens the New Deck modal, asserts Blank-mode defaults, switches to the
Preconstructed tab, asserts the field swap and the Save→Import label flip,
then switches back to Blank to confirm the original state is restored.
"""


def steps(harness):
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name", timeout=1000)
    harness.assert_visible('.sheet [data-mode="blank"][aria-pressed="true"]')
    harness.assert_visible('input[placeholder="My Commander Deck"]')
    harness.assert_visible('.sheet .foot .btn-primary:has-text("Create deck")')
    harness.click_by_selector('.sheet [data-mode="precon"]')
    harness.wait_for_visible("#mode-import", timeout=1000)
    harness.assert_visible("#f-set")
    harness.assert_hidden("#mode-blank")
    harness.assert_visible('.sheet .foot .btn-primary:has-text("Import deck")')
    harness.click_by_selector('.sheet [data-mode="blank"]')
    harness.wait_for_visible("#mode-blank", timeout=1000)
    harness.assert_visible('input[placeholder="My Commander Deck"]')
    harness.assert_hidden("#mode-import")
    harness.assert_visible('.sheet .foot .btn-primary:has-text("Create deck")')
