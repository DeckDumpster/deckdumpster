"""
Hand-written implementation for binders_edit_binder.

Opens the Trade Binder page, edits its name and color, and verifies the
page updates in place.
"""


def steps(harness):
    # start_page: /binders — auto-navigated by test runner.
    harness.wait_for_text("Trade Binder")

    # Click into Trade Binder detail
    harness.click_by_text("Trade Binder")
    harness.wait_for_visible("#binder-name")

    # Click Edit
    harness.click_by_text("Edit")

    # Wait for modal
    harness.wait_for_visible("#edit-form")

    # Verify modal title
    harness.assert_text_present("Edit binder")

    # Clear and update name
    harness.fill_by_selector("#f-name", "Updated Trade Binder")

    # Clear and update color
    harness.fill_by_selector("#f-color", "green")

    # Save
    harness.click_by_text("Save")

    # Verify the page updates
    harness.wait_for_visible('#binder-name:text-is("Updated Trade Binder")')
    harness.assert_visible('.phead .stats:has-text("green")')

    harness.screenshot("final_state")
