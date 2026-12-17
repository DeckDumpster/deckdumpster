"""
Hand-written implementation for binders_detail_view_empty_card_list.

Creates a new binder and verifies the empty card list message and
controls on its page.
"""


def steps(harness):
    # Navigate to the Binders page
    harness.navigate("/binders")
    harness.wait_for_text("Trade Binder")

    # Click New Binder
    harness.click_by_selector('.phead button:has-text("New binder")')
    harness.wait_for_visible(".sheet #f-name")

    # Fill in just the name
    harness.fill_by_selector("#f-name", "Empty Test Binder")

    # Save
    harness.click_by_selector(".sheet .foot .btn-primary")

    # Wait for the binder's page
    harness.wait_for_visible('#binder-name:text-is("Empty Test Binder")')

    # Verify empty card list message
    harness.assert_text_present("No cards in this binder yet.")

    # Verify the controls are visible
    harness.assert_visible('.empty button:has-text("Add cards")')
    harness.assert_visible("#selbtn")

    harness.screenshot("final_state")
