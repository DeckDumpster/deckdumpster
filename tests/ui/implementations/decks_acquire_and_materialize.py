"""
Hand-written implementation for decks_acquire_and_materialize.

Creates a Foundations Jumpstart "Angels (1)" deck via the picker, clicks
"Add to Collection" (no dialog — fires directly), then Materializes. Verifies
that the completeness panel reports zero missing cards.
"""

from tests.ui.budget import INTERACTION_BUDGET_MS, ROUND_TRIP_BUDGET_MS


def steps(harness):
    # Open the modal and switch to the Jumpstart tab.
    harness.navigate("/decks")
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name", timeout=ROUND_TRIP_BUDGET_MS)
    harness.click_by_selector('.sheet [data-mode="jumpstart"]')
    harness.wait_for_visible("#mode-import", timeout=INTERACTION_BUDGET_MS)

    # Select Foundations Jumpstart and Angels theme; import with default variation.
    harness.wait_for_attached('#f-set option[value="j25"]', timeout=ROUND_TRIP_BUDGET_MS)
    harness.select_by_label("#f-set", "Foundations Jumpstart — 121 decks")
    harness.wait_for_attached('#f-deck option[value="Angels"]', timeout=ROUND_TRIP_BUDGET_MS)
    harness.select_by_label("#f-deck", "Angels (2 variants)")
    harness.wait_for_visible(
        '#f-variations [data-variation="Angels (1)"]', timeout=INTERACTION_BUDGET_MS
    )
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible('h1:has-text("Angels (1)")', timeout=ROUND_TRIP_BUDGET_MS)
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Add expected cards")')
    harness.wait_for_text("to your collection", timeout=ROUND_TRIP_BUDGET_MS)
    harness.click_by_selector("#more")
    harness.click_by_selector('[role^=menuitem]:has-text("Build from my collection")')
    harness.wait_for_text("Matched", timeout=ROUND_TRIP_BUDGET_MS)
    harness.wait_for_text("Constructed", timeout=ROUND_TRIP_BUDGET_MS)
    harness.click_by_selector('#tabs [data-tab="stats"]')
    harness.wait_for_text("0 missing", timeout=ROUND_TRIP_BUDGET_MS)
    harness.screenshot("final_state")
