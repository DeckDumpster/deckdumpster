"""
Hand-written implementation for binders_delete_returns_to_list.

Deletes the "Foil Collection" binder and verifies it disappears from
the list view.
"""


def steps(harness):
    # start_page: /binders — auto-navigated by test runner.
    harness.wait_for_text("Foil Collection")

    # Click into Foil Collection detail
    harness.click_by_text("Foil Collection")
    harness.wait_for_visible("#binder-head")

    # Click Delete Binder (confirm dialog auto-accepted)
    harness.click_by_text("Delete Binder")

    # Verify we return to the list page, with one binder left
    harness.wait_for_visible("#binder-grid")
    harness.wait_for_visible(".binder-card")
    harness.assert_element_count(".binder-card", 1)
    harness.assert_text_absent("Foil Collection")

    # Verify Trade Binder remains
    harness.assert_text_present("Trade Binder")

    harness.screenshot("final_state")
