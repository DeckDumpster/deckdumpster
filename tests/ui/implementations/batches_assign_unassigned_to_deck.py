"""
Hand-written implementation for batches_assign_unassigned_to_deck.

Assigns the unassigned batch "New cards from LGS" to the "Eldrazi Ramp" deck.
"""


def steps(harness):
    # start_page: /batches — auto-navigated by test runner.
    harness.wait_for_text("New cards from LGS")

    # Click on the unassigned batch
    harness.click_by_text("New cards from LGS")

    harness.wait_for_visible(".phead button:has-text('Put in a deck')")
    harness.click_by_selector(".phead button:has-text('Put in a deck')")
    harness.select_by_label(".sheet select[name=deck]", "Eldrazi Ramp (commander)")
    harness.click_by_selector(".sheet button:has-text('Put them in')")

    # The page then names the deck in the facts.
    harness.wait_for_visible(".deckline")
    harness.assert_text_present("Eldrazi Ramp")

    harness.screenshot("final_state")
