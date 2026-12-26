"""
Hand-written implementation for deck_builder_add_and_remove_cards.

Creates a deck, adds an owned card from the search box, then removes it.
"""


def steps(harness):
    harness.navigate("/deck-builder")
    harness.wait_for_text("New Commander deck")
    harness.fill_by_placeholder("Search your legendary creatures (e.g. c:br t:vampire)", "Judith")
    harness.wait_for_text("Create with Judith", timeout=5_000)
    harness.click_by_selector("#create")
    harness.wait_for_text("of 100", timeout=5_000)
    harness.fill_by_placeholder("Search this deck, or add a card you own (e.g. cat:ramp is:buy)",
                                "Infernal Vessel")
    harness.wait_for_text("Add to the deck", timeout=5_000)
    harness.click_by_selector('[aria-label="Add Infernal Vessel"]')
    harness.wait_for_text("2 of 100", timeout=5_000)
    harness.click_by_selector('.trow:has-text("Infernal Vessel") .nm')
    harness.wait_for_visible(".placebar [data-act='line-cut']", timeout=5_000)
    harness.click_by_selector(".placebar [data-act='line-cut']")
    harness.wait_for_text("1 of 100", timeout=5_000)
    harness.screenshot("final_state")
