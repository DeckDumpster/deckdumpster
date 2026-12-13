"""
Hand-written implementation for sheets_card_zoom_overlay.

Loads BLB play sheets via the deep link, expands a section, clicks a card
to open the shared card modal (the large image and the add steppers), then
closes it.
"""


def steps(harness):
    # start_page: /sheets#set=blb&product=play — auto-navigated by test runner.

    # Wait for the play sheets to finish rendering. "8 sheets" rather than
    # .section-header because the deep link loads two products: loadProducts()
    # auto-checks the first one (collector, 6 sheets) and fires a sheet load
    # for it, then setSelectedProduct() switches to play and fires a second.
    # Both paint .section-header, so only the count tells them apart.
    # 5 s (as in sheets_deep_link_url_hash) because this is the page load, not
    # an interaction — every wait below keeps the harness's 500 ms budget.
    harness.wait_for_text("8 sheets", timeout=5_000)

    # Expand the "Common" section to reveal cards (exact match)
    harness.click_by_text("Common", exact=True)
    # Use .section.open selector to target cards in expanded section only.
    harness.wait_for_visible(".section.open .sheet-card", timeout=5_000)

    # Click the first visible card's art to open the card modal
    harness.click_by_selector(".section.open .sheet-card")

    harness.wait_for_visible(".card-modal-overlay.active")
    harness.wait_for_visible(".card-modal .binder-step")

    harness.screenshot("zoom_open")

    harness.click_by_selector(".card-modal-close")
    harness.wait_for_hidden(".card-modal-overlay.active")

    harness.screenshot("final_state")
