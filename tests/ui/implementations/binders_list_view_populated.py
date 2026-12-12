"""
Hand-written implementation for binders_list_view_populated.

Verifies the binder list renders both binders with metadata, then opens a
binder's page and reads a row's status and price.
"""


def steps(harness):
    # Navigate to the Binders page
    harness.navigate("/binders")
    harness.wait_for_text("Trade Binder")

    # Verify both binders are present
    harness.assert_text_present("Foil Collection")

    # Verify card counts
    harness.assert_text_present("6 cards")

    # Verify metadata
    harness.assert_text_present("9-pocket")

    harness.screenshot("list_view")

    # Open the Foil Collection's own page
    harness.click_by_text("Foil Collection")
    harness.wait_for_visible('#binder-name:text-is("Foil Collection")')

    # A row shows the copy's status and price; the page bar shows the total
    row = '.binder-line[data-card-name="Artist\'s Talent"]'
    harness.assert_visible(f'{row} .copy-status:text-is("Owned")')
    harness.assert_visible(f'{row} .price:text-is("$10.46")')
    harness.assert_visible('#binder-value:text-is("$10.46")')

    harness.screenshot("final_state")
