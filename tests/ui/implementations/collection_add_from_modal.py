"""
Hand-written implementation for collection_add_from_modal.

Opens a card modal, clicks Add, fills in purchase details, confirms.
"""


def steps(harness):
    # Wait for collection to load.
    harness.wait_for_visible("#vtbody .trow")
    # Switch to grid view for direct card click handler.
    harness.click_by_selector("#view-grid-btn")
    # Click the first card in grid view to open the modal.
    harness.click_by_selector("#vgrid .tile[data-i]")
    # Wait for modal to appear.
    harness.wait_for_visible(".cardsheet", timeout=5_000)
    # Click the "Add" button to show the add form.
    harness.click_by_selector(".sheet [data-act='add-one']")
    # Fill in purchase details.
    # The printing has two finishes, so one has to be chosen.
    harness.select_by_label(".sheet-form [name='finish']", "Non-foil")
    harness.fill_by_selector(".sheet-form [name='price']", "5.00")
    harness.fill_by_selector(".sheet-form [name='source']", "LGS")
    # Confirm the addition.
    harness.click_by_selector(".sheet-form button[type=submit]")
    harness.screenshot("final_state")
