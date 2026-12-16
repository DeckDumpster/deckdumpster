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

    # A List row shows the copy's price; the header shows the total
    harness.click_by_selector("#view-list-btn")
    row = '.ctable .trow:has-text("Artist\'s Talent")'
    harness.assert_visible(f'{row} .c-price:has-text("$10.46")')
    harness.assert_visible('#binder-value:text-is("$10.46")')

    harness.screenshot("final_state")
