"""
Hand-written implementation for corners_batch_retroactive_deck_assign.

Opens an unassigned corner batch and assigns it to an existing deck.
Verifies the assignment succeeds.
"""


def steps(harness):
    # start_page: /batches — auto-navigated by test runner.
    harness.wait_for_visible(".batch-card", timeout=5_000)
    # Click the unassigned "New cards from LGS" batch.
    harness.click_by_text("New cards from LGS")
    harness.wait_for_visible(".phead button:has-text('Put in a deck')", timeout=5_000)
    harness.click_by_selector(".phead button:has-text('Put in a deck')")
    # Mainboard is the zone already chosen.
    harness.select_by_label(".sheet select[name=deck]", "Bolt Tribal (modern)")
    harness.click_by_selector(".sheet button:has-text('Put them in')")
    harness.wait_for_visible(".deckline", timeout=5_000)
    harness.assert_text_present("Bolt Tribal")
    harness.screenshot("final_state")
