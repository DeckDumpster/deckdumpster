"""
Hand-written implementation for decks_jumpstart_variation_picker.

Picks J25 "Angels" (which has 2 sibling variations), clicks the
non-default variation chip, verifies the highlight moves and the
preview updates, then imports that variant.
"""


def steps(harness):
    # Open the modal and switch to the Jumpstart tab.
    harness.click_by_selector('.phead button:has-text("New deck")')
    harness.wait_for_visible(".sheet #f-name", timeout=1000)
    harness.click_by_selector('.sheet [data-mode="jumpstart"]')
    harness.wait_for_visible("#mode-import", timeout=1000)
    # Set dropdown — pick Foundations Jumpstart (J25, has many multi-variant themes).
    # <option> nodes are 'hidden' until the select is opened — wait_for_attached.
    harness.wait_for_attached(
        '#f-set option[value="j25"]', timeout=3000)
    harness.select_by_label("#f-set", "Foundations Jumpstart — 121 decks")
    # Theme dropdown — pick Angels, which has 2 variations.
    harness.wait_for_attached(
        '#f-deck option[value="Angels"]', timeout=3000)
    harness.select_by_label("#f-deck", "Angels (2 variants)")
    # The variation chip row appears; the first chip (Angels (1)) is .checked.
    harness.wait_for_visible(
        '#f-variations [data-variation="Angels (1)"]', timeout=1000)
    harness.assert_visible(
        '#f-variations [data-variation="Angels (1)"][aria-pressed="true"]')
    # Click the second variation chip.
    harness.click_by_selector(
        '#f-variations [data-variation="Angels (2)"]')
    # The highlight moved.
    harness.assert_visible(
        '#f-variations [data-variation="Angels (2)"][aria-pressed="true"]')
    # Preview line now names the second variation.
    harness.wait_for_visible("#f-preview", timeout=1000)
    harness.assert_text_present("Angels (2)")
    # Import — navigates to /decks/:id with the auto-generated name.
    # NOTE: target the button by ID — the preview text also contains "Import".
    harness.click_by_selector(".sheet .foot .btn-primary")
    harness.wait_for_visible("h1#title:not(:empty)", timeout=10000)
    harness.assert_text_present("Angels (2) (Foundations Jumpstart)")
    harness.screenshot("final_state")
